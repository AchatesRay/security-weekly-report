"""RSS/API 信源并发抓取。

保留四条硬约束：按主机限速、失败指数退避、304 复用 feed_cache、成功响应只落缓存。
"""

import asyncio
import gzip
import hashlib
import json
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import httpx
import yaml

from ..utils import (DATA_DIR, SETTINGS_PATH, SOURCES_PATH, atomic_write,
                     atomic_write_bytes, atomic_write_text, load_secrets,
                     parse_datetime_utc, utc_now_naive)

RAW_ITEMS_PATH = DATA_DIR / "raw_items.json"
SOURCE_HEALTH_PATH = DATA_DIR / "source_health.json"
FEED_CACHE_DIR = DATA_DIR / "state" / "feed_cache"

MAX_CONSECUTIVE_FAILURES = 5
OBSERVATION_INTERVAL_DAYS = 7
MAX_COOLDOWN_ROUNDS = 16
HEALTH_META_KEY = "__meta__"
MAX_SOURCE_BYTES = 8 * 1024 * 1024
DEFAULT_MIN_HOST_INTERVAL = 0.6
DEFAULT_MAX_PER_HOST = 2
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 300.0


def _load_fetch_config() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f).get("fetch", {}) or {}
    except Exception:
        return {}


def _number(value, default, cast=float, low=None, high=None):
    try:
        value = cast(value)
    except (TypeError, ValueError):
        value = default
    if low is not None:
        value = max(low, value)
    if high is not None:
        value = min(high, value)
    return value


_FETCH_CFG = _load_fetch_config()
MIN_HOST_INTERVAL = _number(
    _FETCH_CFG.get("min_host_interval_seconds"), DEFAULT_MIN_HOST_INTERVAL,
    float, 0.0, 10.0)
MAX_PER_HOST = _number(
    _FETCH_CFG.get("max_per_host_concurrency"), DEFAULT_MAX_PER_HOST, int, 1, 8)
DEFAULT_TIMEOUT = _number(
    _FETCH_CFG.get("timeout_seconds"), DEFAULT_TIMEOUT, float, 5.0, MAX_TIMEOUT)
HOST_CONCURRENCY = _FETCH_CFG.get("host_concurrency", {}) or {}
FEED_CACHE_GZIP = bool(_FETCH_CFG.get("feed_cache_gzip", True))


def _host_limit(host: str) -> int:
    return _number(HOST_CONCURRENCY.get(host), MAX_PER_HOST, int, 1, 8)


def _source_timeout(source: dict) -> float:
    return _number(source.get("timeout"), DEFAULT_TIMEOUT, float, 5.0, MAX_TIMEOUT)


_HOST_SEMAPHORES: dict[str, asyncio.Semaphore] = {}
_HOST_LOCKS: dict[str, asyncio.Lock] = {}
_HOST_LAST_REQUEST: dict[str, float] = {}


@asynccontextmanager
async def _host_slot(url: str):
    """同主机限并发并保持最小请求间隔；不同主机仍并行。"""
    host = (urlsplit(url).hostname or "").lower()
    if host not in _HOST_SEMAPHORES:
        _HOST_SEMAPHORES[host] = asyncio.Semaphore(_host_limit(host))
        _HOST_LOCKS[host] = asyncio.Lock()
    async with _HOST_SEMAPHORES[host]:
        async with _HOST_LOCKS[host]:
            wait = MIN_HOST_INTERVAL - (
                time.monotonic() - _HOST_LAST_REQUEST.get(host, 0.0))
            if wait > 0:
                await asyncio.sleep(wait)
            _HOST_LAST_REQUEST[host] = time.monotonic()
        yield


async def _get(client: httpx.AsyncClient, url: str,
               total_timeout: float | None = None, **kwargs):
    """统一请求入口；total_timeout 防慢速滴流绕过 httpx 分阶段超时。"""
    async with _host_slot(url):
        request = client.get(url, **kwargs)
        if total_timeout:
            return await asyncio.wait_for(request, total_timeout)
        return await request


def _retry_after_seconds(value: str) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        pass
    dt = parse_datetime_utc(value)
    return max(0.0, (dt - utc_now_naive()).total_seconds()) if dt else None


USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
]
# 只放真正的阅读器 UA：部分站点封浏览器 UA、放行阅读器 UA，混入浏览器 UA 会随机重试失败。
RSS_READER_UAS = [
    "NetNewsWire/6.1 (Mac; Intel Mac OS X 14.4)",
    "FeedFetcher-Google; (+http://www.google.com/feedfetcher.html)",
]
_RSS_ACCEPT = "application/rss+xml, application/atom+xml, application/xml, text/xml"
SOURCE_NAME_PLATFORMS = {
    "安全内参": "secrss",
    "arXiv cs.CR": "arxiv",
    "Semantic Scholar": "semantic_scholar",
    "IETF Datatracker": "ietf",
    "MITRE ATT&CK": "mitre_attack",
    "GitHub Security Trending": "github",
}
_secrets = load_secrets()
SCHOLAR_API_KEY = _secrets.get("scholar_api_key") or os.environ.get("SCHOLAR_API_KEY", "")
GITHUB_TOKEN = _secrets.get("github_token") or os.environ.get("GITHUB_TOKEN", "")


def _load_health() -> dict:
    try:
        with open(SOURCE_HEALTH_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_health(health: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write(SOURCE_HEALTH_PATH, health, indent=2)


def _current_round(health: dict) -> int:
    return _number((health.get(HEALTH_META_KEY) or {}).get("round"), 0, int, 0)


def _next_round(health: dict) -> int:
    round_no = _current_round(health) + 1
    meta = health.setdefault(HEALTH_META_KEY, {})
    meta.update(round=round_no, updated_at=datetime.now().isoformat())
    return round_no


def _backoff_rounds(fails: int) -> int:
    return min(2 ** max(0, fails - MAX_CONSECUTIVE_FAILURES), MAX_COOLDOWN_ROUNDS)


def _source_interval_days(source: dict) -> int:
    schedule = str(source.get("schedule") or "daily").strip().lower()
    return OBSERVATION_INTERVAL_DAYS if schedule in ("weekly", "week", "7d") else 0


def _source_due(health: dict, source: dict,
                now: datetime | None = None) -> tuple[bool, str]:
    """观察名单以 last_success 为起点，满 7 天才再抓。"""
    interval = _source_interval_days(source)
    if interval <= 0:
        return True, ""
    last = (health.get(source.get("name", "")) or {}).get("last_success") or ""
    if not last:
        return True, ""
    try:
        last_dt = datetime.fromisoformat(last)
        if last_dt.tzinfo is not None:
            last_dt = last_dt.astimezone().replace(tzinfo=None)
        if ((now or datetime.now()) - last_dt).total_seconds() >= interval * 86400:
            return True, ""
    except (TypeError, ValueError):
        return True, ""
    return False, f"观察名单：每 {interval} 天抓取，上次成功 {last[:10]}"


def _should_backoff(health: dict, name: str, round_no: int) -> tuple[bool, str]:
    h = health.get(name) or {}
    next_allowed = parse_datetime_utc(h.get("next_allowed_at", ""))
    if next_allowed is not None and utc_now_naive() < next_allowed:
        return True, f"Retry-After 冷却至 {next_allowed.isoformat()}Z"
    fails = _number(h.get("consecutive_failures"), 0, int, 0)
    if fails < MAX_CONSECUTIVE_FAILURES:
        return False, ""
    until = _number(h.get("skip_until_round"), 0, int, 0)
    if round_no < until:
        wait = _backoff_rounds(fails)
        return True, (f"退避中（连续 {fails} 次失败，每 {wait} 轮重试一次，"
                      f"本轮为第 {round_no} 轮，下次尝试第 {until} 轮）")
    return False, ""


def _update_health(health: dict, name: str, success: bool, round_no: int,
                   error: str | None = None) -> None:
    now = datetime.now().isoformat()
    h = health.setdefault(name, {
        "consecutive_failures": 0, "total_fetches": 0, "total_errors": 0,
        "last_success": "", "last_error": "", "skip_until_round": 0,
    })
    h["total_fetches"] = h.get("total_fetches", 0) + 1
    if success:
        if h.get("consecutive_failures", 0) > 0:
            h["recovered_at"] = now
        h.update(consecutive_failures=0, last_success=now, skip_until_round=0)
        return
    fails = h.get("consecutive_failures", 0) + 1
    h.update(consecutive_failures=fails,
             total_errors=h.get("total_errors", 0) + 1,
             last_error=str(error or "").strip()[:300], last_error_at=now)
    if fails >= MAX_CONSECUTIVE_FAILURES:
        h["skip_until_round"] = round_no + _backoff_rounds(fails)


def _check_url_scheme(name: str, url: str) -> None:
    if not url or not url.startswith(("http://", "https://")):
        raise ValueError(f"信源「{name}」的 url 必须为 http/https: {url!r}")


def _truncate(text: str, name: str) -> str:
    if len(text) <= MAX_SOURCE_BYTES:
        return text
    print(f"  [FETCH] {name}: 响应过大（{len(text):,} 字符），已截断到 "
          f"{MAX_SOURCE_BYTES:,} 字符")
    return text[:MAX_SOURCE_BYTES]


def _result(source: dict, url: str, text: str, error, rtype: str | None = None,
            platform: str | None = None, **extra) -> dict:
    item = {
        "source_name": source["name"], "language": source.get("language", "en"),
        "url": url, "type": rtype or source.get("type", "rss"),
        "xml_text": text, "fetch_time": datetime.now().isoformat(),
        "error": error,
    }
    if platform:
        item["api_platform"] = platform
    if source.get("scraper_config"):
        item["scraper_config"] = source["scraper_config"]
    for key in ("fulltext", "pass_through"):
        if key in source:
            item[key] = source[key]
    item.update(extra)
    return item


def _conditional_headers(health: dict | None, name: str) -> dict:
    """只有本地已有缓存时才发条件请求，否则 304 会让该源长期零内容。"""
    try:
        if not _has_feed_cache(name):
            return {}
    except OSError:
        return {}
    h = (health or {}).get(name) or {}
    headers = {}
    if h.get("etag"):
        headers["If-None-Match"] = h["etag"]
    if h.get("last_modified"):
        headers["If-Modified-Since"] = h["last_modified"]
    return headers


def _feed_cache_path(name: str, compressed: bool | None = None):
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    use_gzip = FEED_CACHE_GZIP if compressed is None else compressed
    return FEED_CACHE_DIR / f"{digest}{'.xml.gz' if use_gzip else '.xml'}"


def _legacy_feed_cache_path(name: str):
    return FEED_CACHE_DIR / f"{hashlib.sha256(name.encode('utf-8')).hexdigest()[:16]}.xml"


def _feed_cache_candidates(name: str) -> list:
    gz, plain = _feed_cache_path(name, True), _feed_cache_path(name, False)
    return [gz, plain] if FEED_CACHE_GZIP else [plain, gz]


def _has_feed_cache(name: str) -> bool:
    for path in _feed_cache_candidates(name):
        try:
            if path.exists() and path.stat().st_size > 0:
                return True
        except OSError:
            pass
    return False


def _should_write_feed_cache(name: str, result: dict) -> bool:
    """API 结果不会在抓取时自行落盘，必须由收尾统一刷新最新响应。

    RSS/抓取分支由 _success_result 在拿到响应时立即写入；API 分支只把
    响应交给本轮，若沿用到“缓存已存在就不再写”，API 源会永远停在首次
    缓存的内容（2026-12-13 实测：安全内参等 8 个源冻结在 12-11）。
    """
    return result.get("type") == "api" or not _has_feed_cache(name)


def _write_feed_cache(name: str, text: str) -> None:
    if not text:
        return
    try:
        if FEED_CACHE_GZIP:
            path = _feed_cache_path(name, True)
            atomic_write_bytes(path, gzip.compress(text.encode("utf-8"), compresslevel=6))
            legacy = _legacy_feed_cache_path(name)
            if legacy != path:
                legacy.unlink(missing_ok=True)
        else:
            atomic_write_text(_feed_cache_path(name, False), text)
    except Exception as e:
        print(f"  [FETCH] 缓存写入失败（不影响本轮）: {name}: {e}")


def _read_feed_cache(name: str) -> str:
    for path in _feed_cache_candidates(name):
        try:
            if not path.exists():
                continue
            raw = path.read_bytes()
            return (gzip.decompress(raw) if path.suffix == ".gz" else raw).decode("utf-8")
        except Exception as e:
            print(f"  [FETCH] 缓存读取失败（按未变更处理）: {name}: {e}")
            return ""
    return ""


def _migrate_feed_cache_to_gzip() -> int:
    if not FEED_CACHE_GZIP or not FEED_CACHE_DIR.is_dir():
        return 0
    migrated = 0
    for plain in FEED_CACHE_DIR.glob("*.xml"):
        target = plain.with_suffix(".xml.gz")
        try:
            if target.exists() and target.stat().st_mtime >= plain.stat().st_mtime:
                plain.unlink(missing_ok=True)
                continue
            text = plain.read_text(encoding="utf-8")
            atomic_write_bytes(target, gzip.compress(text.encode("utf-8"), compresslevel=6))
            plain.unlink(missing_ok=True)
            migrated += 1
        except Exception as e:
            print(f"  [FETCH] 缓存迁移失败（保留明文）: {plain.name}: {e}")
    if migrated:
        print(f"[FETCHER] feed cache 已迁移 {migrated} 个明文缓存为 gzip")
    return migrated


def _success_result(source: dict, url: str, resp, name: str) -> dict:
    text = _truncate(resp.text, name)
    _write_feed_cache(name, text)
    return _result(source, url, text, None,
                   etag=resp.headers.get("etag", ""),
                   last_modified=resp.headers.get("last-modified", ""))


def _not_modified_result(source: dict, url: str, resp) -> dict:
    name = source.get("name", "")
    cached = _read_feed_cache(name)
    if not cached:
        print(f"  [FETCH] 警告: {name} 返回 304 但本地无缓存，本轮该源无内容")
    return _result(source, url, cached, None, not_modified=True,
                   from_cache=bool(cached), etag=resp.headers.get("etag", ""),
                   last_modified=resp.headers.get("last-modified", ""))


def _http_error_result(source: dict, url: str, resp, name: str) -> dict:
    code = resp.status_code
    retry_after = _retry_after_seconds(resp.headers.get("retry-after", ""))
    extra = {"http_status": code}
    if retry_after is not None:
        extra["retry_after"] = retry_after
    msg = f"HTTP {code}"
    if retry_after is not None:
        msg += f"（Retry-After {retry_after:.0f}s）"
    print(f"  [FETCH ERROR] {name}: {msg}")
    return _result(source, url, "", msg, **extra)


def _response_result(source: dict, url: str, resp, name: str) -> dict | None:
    """把 HTTP 响应变成结果；空响应返回 None 以便换 UA 重试。"""
    if resp.status_code == 304:
        return _not_modified_result(source, url, resp)
    if resp.status_code in (429, 503):
        return _http_error_result(source, url, resp, name)
    resp.raise_for_status()
    return _success_result(source, url, resp, name) if resp.text.strip() else None


def _timeout_result(source: dict, url: str, timeout: float, err) -> dict:
    msg = f"超时（{timeout:.0f}s）: {err}"
    print(f"  [FETCH ERROR] {source['name']}: {msg}")
    return _result(source, url, "", msg)


async def fetch_feed(client: httpx.AsyncClient, source: dict,
                     health: dict | None = None) -> dict:
    name, feed_url = source["name"], source["url"]
    timeout = _source_timeout(source)
    try:
        _check_url_scheme(name, feed_url)
    except ValueError as e:
        print(f"  [FETCH ERROR] {name}: {e}")
        return _result(source, feed_url, "", str(e))

    print(f"  [FETCH] {name} <- {feed_url}")
    cond_headers = _conditional_headers(health, name)
    source_ua = str(source.get("user_agent") or "").strip()
    first_headers = dict(cond_headers)
    if source_ua:
        first_headers.update({"User-Agent": source_ua, "Accept": _RSS_ACCEPT})

    async def attempt(c: httpx.AsyncClient, headers: dict) -> dict | None:
        resp = await _get(c, feed_url, timeout=timeout, total_timeout=timeout,
                          follow_redirects=True, headers=headers or None)
        return _response_result(source, feed_url, resp, name)

    if not source.get("ssl_verify", True):
        print(f"  [FETCH] 注意: {name} 已按配置跳过 TLS 证书校验，"
              "该信源内容存在被篡改的可能")
        try:
            async with httpx.AsyncClient(
                    verify=False, headers=client.headers) as insecure:
                return await attempt(insecure, first_headers) or _result(
                    source, feed_url, "", "空响应")
        except httpx.HTTPStatusError as e:
            return _http_error_result(source, feed_url, e.response, name)
        except (httpx.TimeoutException, asyncio.TimeoutError) as e:
            return _timeout_result(source, feed_url, timeout, e)
        except Exception as e:
            return _result(source, feed_url, "", str(e))

    first_ua = source_ua or client.headers.get("User-Agent", "")
    first_error = None
    try:
        result = await attempt(client, first_headers)
        if result:
            return result
        first_error = "空响应"
    except httpx.HTTPStatusError as e:
        first_error = f"HTTP {e.response.status_code}"
    except (httpx.TimeoutException, asyncio.TimeoutError) as e:
        return _timeout_result(source, feed_url, timeout, e)
    except httpx.RequestError as e:
        first_error = str(e)

    last_error = None
    for retry_ua in RSS_READER_UAS:
        if retry_ua == first_ua:
            continue
        try:
            result = await attempt(client, {
                **cond_headers, "User-Agent": retry_ua, "Accept": _RSS_ACCEPT})
            if result:
                return result
            last_error = "空响应"
        except httpx.HTTPStatusError as e:
            last_error = f"HTTP {e.response.status_code}"
        except (httpx.TimeoutException, asyncio.TimeoutError) as e:
            return _timeout_result(source, feed_url, timeout, e)
        except Exception as e:
            last_error = str(e)

    msg = last_error or first_error or "请求失败"
    print(f"  [FETCH ERROR] {name}: {msg}")
    return _result(source, feed_url, "", msg)


async def _api_get(client, source, platform, *, headers=None,
                   min_timeout: float = 0.0) -> dict:
    url = source["url"]
    timeout = max(min_timeout, _source_timeout(source))
    resp = await _get(client, url, timeout=timeout, total_timeout=timeout,
                      follow_redirects=True, headers=headers)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


def _api_handler(platform: str):
    if platform == "semantic_scholar":
        headers = {"x-api-key": SCHOLAR_API_KEY} if SCHOLAR_API_KEY else None
        return lambda c, s: _api_get(c, s, platform, headers=headers)
    if platform in ("github", "github_repo"):
        headers = {"Accept": "application/vnd.github.v3+json"}
        if GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
        return lambda c, s: _api_get(c, s, platform, headers=headers)
    if platform == "wordpress":
        return lambda c, s: _api_get(
            c, s, platform, headers={"Accept": "application/json"})
    if platform == "mitre_attack":
        return lambda c, s: _api_get(c, s, platform, min_timeout=120.0)
    if platform in ("arxiv", "ietf", "secrss"):
        return lambda c, s: _api_get(c, s, platform)
    return None


async def fetch_api(client: httpx.AsyncClient, source: dict,
                    health: dict | None = None) -> dict:
    name, feed_url = source["name"], source["url"]
    platform = source.get("api_platform") or SOURCE_NAME_PLATFORMS.get(name, "")
    print(f"  [FETCH API] {name} <- {feed_url}")
    try:
        _check_url_scheme(name, feed_url)
    except ValueError as e:
        print(f"  [FETCH API ERROR] {name}: {e}")
        return _result(source, feed_url, "", str(e), rtype="api", platform=platform)

    handler = _api_handler(platform)
    if handler:
        try:
            return await handler(client, source)
        except Exception as e:
            print(f"  [FETCH API ERROR] {name}: {e}")
            return _result(source, feed_url, "", str(e), rtype="api",
                           platform=platform)

    print(f"  [FETCH API] {name} 无可用 api_platform，回退至基本 GET")
    try:
        timeout = _source_timeout(source)
        resp = await _get(client, feed_url, timeout=timeout, total_timeout=timeout,
                          follow_redirects=True,
                          headers=_conditional_headers(health, name) or None)
        result = _response_result(source, feed_url, resp, name)
        if result:
            result.update(type="api", api_platform=platform)
            return result
        return _result(source, feed_url, "", "空响应", rtype="api",
                       platform=platform)
    except Exception as e:
        return _result(source, feed_url, "", str(e), rtype="api", platform=platform)


async def fetch_all() -> list[dict]:
    if not SOURCES_PATH.exists():
        raise FileNotFoundError(f"信源配置不存在: {SOURCES_PATH}")
    with open(SOURCES_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    if not isinstance(config, dict) or not isinstance(config.get("sources"), list):
        raise ValueError(f"信源配置结构不正确（缺少 sources 列表）: {SOURCES_PATH}")

    _migrate_feed_cache_to_gzip()
    health = _load_health()
    round_no = _next_round(health)
    selected, backoff, waiting = [], [], []
    for source in (s for s in config["sources"] if s.get("enabled", True)):
        due, due_reason = _source_due(health, source)
        if not due:
            waiting.append((source, due_reason))
            continue
        skip, reason = _should_backoff(health, source["name"], round_no)
        (backoff if skip else selected).append((source, reason))

    if backoff:
        print(f"[FETCHER] 退避跳过 {len(backoff)} 个信源（连续失败后按指数间隔重试）:")
        for source, reason in backoff:
            print(f"  ⏳ {source['name']}: {reason}")
    if waiting:
        print(f"[FETCHER] 观察名单跳过 {len(waiting)} 个信源（距上次成功未满 7 天）:")
        for source, reason in waiting:
            print(f"  🕒 {source['name']}: {reason}")
    print(f"[FETCHER] 开始抓取 {len(selected)} 个信源（退避跳过 {len(backoff)} 个，"
          f"观察名单 {len(waiting)} 个，第 {round_no} 轮）...")

    headers = {"User-Agent": random.choice(USER_AGENTS), "Accept": _RSS_ACCEPT}
    async with httpx.AsyncClient(headers=headers) as client:
        tasks = [
            (fetch_api if source.get("type") == "api" else fetch_feed)(
                client, source, health)
            for source, _ in selected
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    results = [r if isinstance(r, dict) else {
        "source_name": "", "language": "", "url": "", "type": "",
        "xml_text": "", "fetch_time": datetime.now().isoformat(), "error": str(r),
    } for r in results]
    now_iso = datetime.now().isoformat()
    for source, reason in backoff:
        results.append({
            "source_name": source["name"], "language": source.get("language", "en"),
            "url": source["url"], "type": source.get("type", "rss"),
            "xml_text": "", "fetch_time": now_iso,
            "error": f"backoff ({reason})",
        })

    for result in results:
        name = result.get("source_name", "")
        error = result.get("error")
        if not name or (isinstance(error, str) and error.startswith("backoff")):
            continue
        _update_health(health, name, error is None, round_no, error)
        h = health.setdefault(name, {})
        if result.get("etag"):
            h["etag"] = result["etag"]
        if result.get("last_modified"):
            h["last_modified"] = result["last_modified"]
        if result.get("not_modified"):
            h["last_not_modified"] = now_iso
        if result.get("retry_after") is not None:
            try:
                h["next_allowed_at"] = (utc_now_naive() + timedelta(
                    seconds=float(result["retry_after"]))).isoformat()
            except (TypeError, ValueError):
                pass

    today = datetime.now().strftime("%Y-%m-%d")
    recovered = [name for name, h in health.items()
                 if name != HEALTH_META_KEY and isinstance(h, dict)
                 and h.get("recovered_at", "").startswith(today)]
    if recovered:
        print(f"[FETCHER] 已恢复正常抓取的信源: {', '.join(recovered)}")
    _save_health(health)

    for result in results:
        name = result.get("source_name", "")
        text = result.get("xml_text") or ""
        if not name or not text:
            continue
        if _should_write_feed_cache(name, result):
            _write_feed_cache(name, text)
        if _has_feed_cache(name):
            result["xml_text"] = ""
    atomic_write(RAW_ITEMS_PATH, results, indent=2)

    fetch_status = {}
    for result in results:
        name = result.get("source_name", "")
        if not name:
            continue
        error = result.get("error")
        if error is None:
            status = "not_modified" if result.get("not_modified") else "success"
        elif isinstance(error, str) and error.startswith("backoff"):
            status = "backoff"
        else:
            status = "error"
        fetch_status[name] = {
            "status": status, "error": error,
            "fetch_time": result.get("fetch_time", ""),
        }
    atomic_write(DATA_DIR / "fetch_status.json", fetch_status, indent=2)

    success = sum(1 for r in results if r.get("error") is None)
    not_modified_count = sum(1 for r in results if r.get("not_modified"))
    backoff_count = sum(1 for r in results if isinstance(r.get("error"), str)
                        and r["error"].startswith("backoff"))
    msg = f"[FETCHER] 完成: {success}/{len(results)} 成功"
    if not_modified_count:
        msg += f"（其中 {not_modified_count} 个 304 未变更）"
    if backoff_count:
        msg += f"（{backoff_count} 个退避中）"
    print(msg)

    try:
        size = RAW_ITEMS_PATH.stat().st_size
        if size > 50 * 1024 * 1024:
            print(f"[FETCHER] 注意: raw_items.json 已达 {size / 1048576:.1f} MB，"
                  "可考虑精简信源")
    except OSError:
        pass
    return results


if __name__ == "__main__":
    asyncio.run(fetch_all())
