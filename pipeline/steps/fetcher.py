"""信源抓取 — 并发抓取 RSS / API 信源

2026-09-29 修复：
  1. **自动禁用变成永久禁用**：信源连续失败达到上限后被移出待抓取列表，
     而“失败计数归零”只发生在抓取成功时——于是它永远不再被尝试，失败计数
     还每轮 +1（报出的“连续 N 次失败”是虚高的）。现在改为**指数退避重试**：
     连续失败后按 1→2→4→8→16 轮（上限）的间隔重试，成功即恢复；
     退避跳过不再计入失败次数。
  2. **API 密钥从未生效**：SCHOLAR_API_KEY / GITHUB_TOKEN 已加载，但
     `api_platform` 只在 9 个信源上配置过，语义学者、GitHub Trending 等
     信源走的是“无平台→基本 GET”分支，密钥根本没带上。现在按信源名回补
     平台映射，使密钥与专用请求头真正生效。
  3. **信源地址未校验协议**：配置可经管理后台修改，现在只接受 http/https。
  4. 相对路径全部改为项目绝对路径；单信源响应体积设上限。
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
# 304 时复用上一次成功抓取的 XML，避免“同周重跑时未变更信源全部消失”
FEED_CACHE_DIR = DATA_DIR / "state" / "feed_cache"

# 连续失败达到此值后进入退避重试（不再永久禁用）
MAX_CONSECUTIVE_FAILURES = 5
# 观察名单：配置 schedule: weekly 的源，距上次成功满 7 天才再抓
OBSERVATION_INTERVAL_DAYS = 7
# 退避间隔上限（轮）
MAX_COOLDOWN_ROUNDS = 16
# 健康记录里存放运行轮次的保留键
HEALTH_META_KEY = "__meta__"
# 单信源响应体积上限（防止单个超大信源把内存与 raw_items.json 撑爆）
MAX_SOURCE_BYTES = 8 * 1024 * 1024

# 按主机限速默认值：同一主机最多 2 个并发，请求间隔至少 0.6 秒。
# 放在 settings.json 的 fetch 段，便于后台调整；改动后需重启进程生效。
DEFAULT_MIN_HOST_INTERVAL = 0.6
DEFAULT_MAX_PER_HOST = 2

# 单请求超时默认值。部分中文信源（尤其微信公众号全文 RSS）单个体积
# 可达 3MB，30 秒内下不完；允许在 source_config.yaml 里按源覆盖。
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 300.0


def _load_fetch_config() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f).get("fetch", {}) or {}
    except Exception:
        return {}


_FETCH_CFG = _load_fetch_config()
try:
    MIN_HOST_INTERVAL = float(_FETCH_CFG.get("min_host_interval_seconds",
                                             DEFAULT_MIN_HOST_INTERVAL))
except (TypeError, ValueError):
    MIN_HOST_INTERVAL = DEFAULT_MIN_HOST_INTERVAL
try:
    MAX_PER_HOST = int(_FETCH_CFG.get("max_per_host_concurrency",
                                      DEFAULT_MAX_PER_HOST))
except (TypeError, ValueError):
    MAX_PER_HOST = DEFAULT_MAX_PER_HOST
MIN_HOST_INTERVAL = max(0.0, min(10.0, MIN_HOST_INTERVAL))
MAX_PER_HOST = max(1, min(8, MAX_PER_HOST))

try:
    DEFAULT_TIMEOUT = float(_FETCH_CFG.get("timeout_seconds", DEFAULT_TIMEOUT))
except (TypeError, ValueError):
    DEFAULT_TIMEOUT = 30.0
DEFAULT_TIMEOUT = max(5.0, min(MAX_TIMEOUT, DEFAULT_TIMEOUT))

# 按主机覆盖并发上限。公众号转码站（wechat2rss）带宽有限，并发 2 时
# 多个 1~3MB 的全文 RSS 会互相挤占并集体超时，实测串行可在各自
# 20~112 秒内完成；其他主机仍用全局 max_per_host_concurrency。
HOST_CONCURRENCY = _FETCH_CFG.get("host_concurrency", {}) or {}
# feed cache 可选 gzip：默认开启，旧 .xml 缓存仍可读；关闭后新写入 .xml。
FEED_CACHE_GZIP = bool(_FETCH_CFG.get("feed_cache_gzip", True))


def _host_limit(host: str) -> int:
    try:
        value = int(HOST_CONCURRENCY.get(host, MAX_PER_HOST))
    except (TypeError, ValueError):
        value = MAX_PER_HOST
    return max(1, min(8, value))


def _source_timeout(source: dict) -> float:
    """单源请求超时：优先用 source_config.yaml 的 timeout，否则用全局默认。"""
    try:
        value = float(source.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT
    return max(5.0, min(MAX_TIMEOUT, value))

_HOST_SEMAPHORES: dict[str, asyncio.Semaphore] = {}
_HOST_LOCKS: dict[str, asyncio.Lock] = {}
_HOST_LAST_REQUEST: dict[str, float] = {}


@asynccontextmanager
async def _host_slot(url: str):
    """同一主机限并发 + 最小请求间隔；不同主机之间仍可并行。"""
    host = (urlsplit(url).hostname or "").lower()
    if host not in _HOST_SEMAPHORES:
        _HOST_SEMAPHORES[host] = asyncio.Semaphore(_host_limit(host))
        _HOST_LOCKS[host] = asyncio.Lock()
    async with _HOST_SEMAPHORES[host]:
        async with _HOST_LOCKS[host]:
            wait = MIN_HOST_INTERVAL - (time.monotonic()
                                        - _HOST_LAST_REQUEST.get(host, 0.0))
            if wait > 0:
                await asyncio.sleep(wait)
            _HOST_LAST_REQUEST[host] = time.monotonic()
        yield


async def _get(client: httpx.AsyncClient, url: str,
               total_timeout: float | None = None, **kwargs):
    """所有抓取请求的统一入口：先过主机限速，再发请求。

    httpx 的 timeout 是分阶段（connect/read/write/pool）超时，服务端持续
    缓慢回传字节时永远不会触发。公众号全文 RSS 正是这种情况：读超时
    120s 仍可因每隔几十秒回几个字节而挂住。`total_timeout` 用
    asyncio.wait_for 给整个请求一个硬截止时间。
    """
    async with _host_slot(url):
        coro = client.get(url, **kwargs)
        if total_timeout:
            return await asyncio.wait_for(coro, total_timeout)
        return await coro


def _retry_after_seconds(value: str) -> float | None:
    """解析 Retry-After：秒数或 HTTP 日期；无法解析返回 None。"""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    dt = parse_datetime_utc(value)
    if dt is None:
        return None
    return max(0.0, (dt - utc_now_naive()).total_seconds())

# User-Agents to rotate between for bypassing RSS blocks
USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
]


# 失败重试用的 UA：**只放真正的 RSS 阅读器**。
# 踩过的坑（2026-10-09 实测）：这里原先第 0 个写的是浏览器 UA（与 USER_AGENTS[0] 重复），
# 而部分站点恰恰"封浏览器 UA、放行阅读器 UA"（Aqua / Cynet / Jack Clark /
# Microsoft AI Blog / OWASP LLM Top 10 / Qualys 实测：浏览器 UA 403、阅读器 UA 200）。
# 旧代码只有一个浏览器 UA，恰好等于列表第 0 个，重试时能落到真正的阅读器；
# 一旦给浏览器 UA 加了第二个（随机轮换），约一半概率重试又会取回浏览器 UA → 信源丢失。
# 因此这里只允许出现阅读器 UA，重试按顺序逐个尝试。
RSS_READER_UAS = [
    "NetNewsWire/6.1 (Mac; Intel Mac OS X 14.4)",
    "FeedFetcher-Google; (+http://www.google.com/feedfetcher.html)",
]
# 重试时统一带上的 Accept（有些站点按 Accept 判断是不是订阅客户端）
_RSS_ACCEPT = "application/rss+xml, application/atom+xml, application/xml, text/xml"

# 信源名 → API 平台（配置里未写 api_platform 时回补，使专用请求头/密钥生效）
SOURCE_NAME_PLATFORMS = {
    "安全内参": "secrss",
    "arXiv cs.CR": "arxiv",
    "Semantic Scholar": "semantic_scholar",
    "IETF Datatracker": "ietf",
    "MITRE ATT&CK": "mitre_attack",
    "GitHub Security Trending": "github",
}

# API Keys（从 secrets.json 读取，回退到环境变量）
_secrets = load_secrets()
SCHOLAR_API_KEY = _secrets.get("scholar_api_key") or os.environ.get("SCHOLAR_API_KEY", "")
GITHUB_TOKEN = _secrets.get("github_token") or os.environ.get("GITHUB_TOKEN", "")


# ── 信源健康追踪 ──

def _load_health() -> dict:
    """读取信源健康记录"""
    if SOURCE_HEALTH_PATH.exists():
        try:
            with open(SOURCE_HEALTH_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_health(health: dict):
    """写入信源健康记录"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write(SOURCE_HEALTH_PATH, health, indent=2)


def _current_round(health: dict) -> int:
    meta = health.get(HEALTH_META_KEY) or {}
    try:
        return int(meta.get("round", 0))
    except (TypeError, ValueError):
        return 0


def _next_round(health: dict) -> int:
    round_no = _current_round(health) + 1
    health.setdefault(HEALTH_META_KEY, {})["round"] = round_no
    health[HEALTH_META_KEY]["updated_at"] = datetime.now().isoformat()
    return round_no


def _backoff_rounds(fails: int) -> int:
    """连续失败次数 → 退避轮数（1,2,4,8,...,MAX_COOLDOWN_ROUNDS）"""
    over = max(0, fails - MAX_CONSECUTIVE_FAILURES)
    return min(2 ** over, MAX_COOLDOWN_ROUNDS)


def _source_interval_days(source: dict) -> int:
    """返回抓取间隔天数；0 表示每天抓。"""
    schedule = str(source.get("schedule") or "daily").strip().lower()
    if schedule in ("weekly", "week", "7d"):
        return OBSERVATION_INTERVAL_DAYS
    return 0


def _source_due(health: dict, source: dict,
                now: datetime | None = None) -> tuple[bool, str]:
    """判断观察名单信源本轮是否到期。

    以 ``last_success`` 而不是“星期几”为准：某轮管道失败或站点当天不可达时，
    下一个成功日会自动补抓，不会白等一周；失败重试仍受原有指数退避约束。
    """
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
        now = now or datetime.now()
        if (now - last_dt).total_seconds() >= interval * 86400:
            return True, ""
    except (TypeError, ValueError):
        return True, ""
    return False, f"观察名单：每 {interval} 天抓取，上次成功 {last[:10]}"


def _should_backoff(health: dict, name: str, round_no: int) -> tuple[bool, str]:
    """判断信源本轮是否应跳过（退避中 / Retry-After 冷却中）"""
    h = health.get(name) or {}
    # 429/503 的 Retry-After 优先级最高：即使失败次数还没到退避阈值，
    # 也要等站点要求的时间过去再试。
    next_allowed = parse_datetime_utc(h.get("next_allowed_at", ""))
    if next_allowed is not None and utc_now_naive() < next_allowed:
        return True, f"Retry-After 冷却至 {next_allowed.isoformat()}Z"
    fails = h.get("consecutive_failures", 0)
    if fails < MAX_CONSECUTIVE_FAILURES:
        return False, ""
    until = h.get("skip_until_round", 0)
    try:
        until = int(until)
    except (TypeError, ValueError):
        until = 0
    if round_no < until:
        wait = _backoff_rounds(fails)
        return True, (f"退避中（连续 {fails} 次失败，每 {wait} 轮重试一次，"
                      f"本轮为第 {round_no} 轮，下次尝试第 {until} 轮）")
    return False, ""


def _update_health(health: dict, name: str, success: bool, round_no: int,
                   error: str | None = None) -> None:
    """更新单个信源的健康状态。

    error 用于记录可排障的错误原文（2026-12-12 前误记为时间戳，后台与告警
    里只能看到一个 ISO 时间，等于没有信息）。
    """
    now = datetime.now().isoformat()
    if name not in health:
        health[name] = {
            "consecutive_failures": 0,
            "total_fetches": 0,
            "total_errors": 0,
            "last_success": "",
            "last_error": "",
            "skip_until_round": 0,
        }
    h = health[name]
    h["total_fetches"] = h.get("total_fetches", 0) + 1
    if success:
        had_failures = h.get("consecutive_failures", 0) > 0
        h["consecutive_failures"] = 0
        h["last_success"] = now
        h["skip_until_round"] = 0
        if had_failures:
            h["recovered_at"] = now
    else:
        fails = h.get("consecutive_failures", 0) + 1
        h["consecutive_failures"] = fails
        h["total_errors"] = h.get("total_errors", 0) + 1
        h["last_error"] = str(error or "").strip()[:300]
        h["last_error_at"] = now
        if fails >= MAX_CONSECUTIVE_FAILURES:
            h["skip_until_round"] = round_no + _backoff_rounds(fails)


def _check_url_scheme(name: str, url: str):
    """信源地址必须是 http/https（配置可经管理后台修改）"""
    if not url or not url.startswith(("http://", "https://")):
        raise ValueError(f"信源「{name}」的 url 必须为 http/https: {url!r}")


def _truncate(text: str, name: str) -> str:
    """按体积上限截断单个信源的响应体"""
    if len(text) <= MAX_SOURCE_BYTES:
        return text
    print(f"  [FETCH] {name}: 响应过大（{len(text):,} 字符），已截断到 "
          f"{MAX_SOURCE_BYTES:,} 字符")
    return text[:MAX_SOURCE_BYTES]


def _result(source: dict, url: str, text: str, error, rtype: str = None,
            platform: str = None, **extra) -> dict:
    item = {
        "source_name": source["name"],
        "language": source.get("language", "en"),
        "url": url,
        "type": rtype or source.get("type", "rss"),
        "xml_text": text,
        "fetch_time": datetime.now().isoformat(),
        "error": error,
    }
    if platform:
        item["api_platform"] = platform
    cfg = source.get("scraper_config")
    if cfg:
        item["scraper_config"] = cfg
    # 逐源行为开关要随原始数据一路传到评分/抓取步骤：
    # fulltext=false 表示正文不可得（如 Cloudflare 拦截）；
    # pass_through 表示关注源直采规则（见 AGENTS.md §5）。
    for key in ("fulltext", "pass_through"):
        if key in source:
            item[key] = source[key]
    item.update(extra)
    return item


def _conditional_headers(health: dict | None, name: str) -> dict:
    """构造 If-None-Match / If-Modified-Since，用于 304 免下载。

    只有本地已有该源的 XML 缓存时才发条件请求。否则一旦收到 304，
    就没有内容可复用（例如 data/state 被清理但 source_health 还在），
    该源会在后续每轮都“成功但零内容”。
    """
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
    suffix = ".xml.gz" if use_gzip else ".xml"
    return FEED_CACHE_DIR / f"{digest}{suffix}"


def _legacy_feed_cache_path(name: str):
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    return FEED_CACHE_DIR / f"{digest}.xml"


def _feed_cache_candidates(name: str) -> list:
    """当前配置优先，另一个后缀作为兼容回退（切换开关后仍可读旧缓存）。"""
    compressed = _feed_cache_path(name, compressed=True)
    plain = _feed_cache_path(name, compressed=False)
    return [compressed, plain] if FEED_CACHE_GZIP else [plain, compressed]


def _has_feed_cache(name: str) -> bool:
    for path in _feed_cache_candidates(name):
        try:
            if path.exists() and path.stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


def _write_feed_cache(name: str, text: str) -> None:
    if not text:
        return
    try:
        if FEED_CACHE_GZIP:
            path = _feed_cache_path(name, compressed=True)
            atomic_write_bytes(path, gzip.compress(text.encode("utf-8"), compresslevel=6))
            # 迁移后清掉旧明文缓存，避免同一信源长期占两份
            legacy = _legacy_feed_cache_path(name)
            if legacy != path:
                try:
                    legacy.unlink(missing_ok=True)
                except OSError:
                    pass
        else:
            atomic_write_text(_feed_cache_path(name, compressed=False), text)
    except Exception as e:
        print(f"  [FETCH] 缓存写入失败（不影响本轮）: {name}: {e}")


def _read_feed_cache(name: str) -> str:
    for path in _feed_cache_candidates(name):
        try:
            if not path.exists():
                continue
            raw = path.read_bytes()
            if path.suffix == ".gz":
                return gzip.decompress(raw).decode("utf-8")
            return raw.decode("utf-8")
        except Exception as e:
            print(f"  [FETCH] 缓存读取失败（按未变更处理）: {name}: {e}")
            return ""
    return ""


def _migrate_feed_cache_to_gzip() -> int:
    """把已有明文 .xml 缓存批量转成 .xml.gz，返回迁移数量。

    缓存文件名是源名哈希，不需要反查源名；新旧文件同时存在时按 mtime
    保留更新的那份，避免用旧明文覆盖新 gzip。
    """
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
    return _result(
        source, url, text, None,
        etag=resp.headers.get("etag", ""),
        last_modified=resp.headers.get("last-modified", ""),
    )


def _not_modified_result(source: dict, url: str, resp) -> dict:
    name = source.get("name", "")
    cached = _read_feed_cache(name)
    if not cached:
        print(f"  [FETCH] 警告: {name} 返回 304 但本地无缓存，本轮该源无内容")
    return _result(
        source, url, cached, None, not_modified=True,
        from_cache=bool(cached),
        etag=resp.headers.get("etag", ""),
        last_modified=resp.headers.get("last-modified", ""),
    )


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


async def fetch_feed(client: httpx.AsyncClient, source: dict,
                     health: dict | None = None) -> dict:
    """抓取单个 RSS 信源，返回 {source_name, url, xml_text, error}"""
    name = source["name"]
    feed_url = source["url"]
    ssl_verify = source.get("ssl_verify", True)
    timeout = _source_timeout(source)

    try:
        _check_url_scheme(name, feed_url)
    except ValueError as e:
        print(f"  [FETCH ERROR] {name}: {e}")
        return _result(source, feed_url, "", str(e))

    print(f"  [FETCH] {name} <- {feed_url}")
    cond_headers = _conditional_headers(health, name)
    # 逐源 UA 覆盖：少数站点只放行特定阅读器 UA（如 Sophos / Fortinet），
    # 且浏览器 UA 会直接超时——超时不会触发换 UA 重试，因此必须在首轮就用对。
    source_ua = str(source.get("user_agent") or "").strip()
    first_headers = dict(cond_headers or {})
    if source_ua:
        first_headers["User-Agent"] = source_ua
        first_headers.setdefault("Accept", _RSS_ACCEPT)

    # 对需要跳过 SSL 验证的信源使用独立客户端（存在中间人风险，配置需谨慎）
    if not ssl_verify:
        print(f"  [FETCH] 注意: {name} 已按配置跳过 TLS 证书校验，"
              "该信源内容存在被篡改的可能")
        try:
            async with httpx.AsyncClient(verify=False, headers=client.headers) as insecure_client:
                resp = await _get(insecure_client, feed_url, timeout=timeout,
                                  total_timeout=timeout,
                                  follow_redirects=True, headers=first_headers or None)
                if resp.status_code == 304:
                    return _not_modified_result(source, feed_url, resp)
                if resp.status_code in (429, 503):
                    return _http_error_result(source, feed_url, resp, name)
                resp.raise_for_status()
                if resp.text.strip():
                    return _success_result(source, feed_url, resp, name)
        except httpx.HTTPStatusError as e:
            return _http_error_result(source, feed_url, e.response, name)
        except (httpx.TimeoutException, asyncio.TimeoutError) as e:
            msg = f"超时（{timeout:.0f}s）: {e}"
            print(f"  [FETCH ERROR] {name}: {msg}")
            return _result(source, feed_url, "", msg)
        except Exception as e:
            return _result(source, feed_url, "", str(e))

    first_ua = source_ua or client.headers.get("User-Agent", "")
    first_error = None
    try:
        resp = await _get(client, feed_url, timeout=timeout, total_timeout=timeout,
                          follow_redirects=True, headers=first_headers or None)
        if resp.status_code == 304:
            return _not_modified_result(source, feed_url, resp)
        if resp.status_code in (429, 503):
            return _http_error_result(source, feed_url, resp, name)
        resp.raise_for_status()
        # 检查空响应 (某些信源对特定UA返回200但空body)
        if resp.text.strip():
            return _success_result(source, feed_url, resp, name)
        first_error = "空响应"
    except httpx.HTTPStatusError as e:
        first_error = f"HTTP {e.response.status_code}"
    except (httpx.TimeoutException, asyncio.TimeoutError) as e:
        # 超时与 UA 无关，换 UA 重试只会把等待时间成倍放大（3MB 的公众号
        # 全文 RSS 一旦超时，3 个 UA 就是 3 倍时长），直接记为失败。
        msg = f"超时（{timeout:.0f}s）: {e}"
        print(f"  [FETCH ERROR] {name}: {msg}")
        return _result(source, feed_url, "", msg)
    except httpx.RequestError as e:
        first_error = str(e)

    # 重试：依次换用 RSS 阅读器 UA（跳过与首次相同的 UA）
    last_error = None
    for retry_ua in RSS_READER_UAS:
        if retry_ua == first_ua:
            continue
        try:
            resp2 = await _get(
                client, feed_url, timeout=timeout, total_timeout=timeout,
                follow_redirects=True,
                headers={**cond_headers, "User-Agent": retry_ua,
                         "Accept": _RSS_ACCEPT})
            if resp2.status_code == 304:
                return _not_modified_result(source, feed_url, resp2)
            if resp2.status_code in (429, 503):
                return _http_error_result(source, feed_url, resp2, name)
            resp2.raise_for_status()
            if resp2.text.strip():
                return _success_result(source, feed_url, resp2, name)
            last_error = "空响应"
        except httpx.HTTPStatusError as e:
            last_error = f"HTTP {e.response.status_code}"
        except (httpx.TimeoutException, asyncio.TimeoutError) as e:
            msg = f"超时（{timeout:.0f}s）: {e}"
            print(f"  [FETCH ERROR] {name}: {msg}")
            return _result(source, feed_url, "", msg)
        except Exception as e:
            last_error = str(e)

    msg = last_error or first_error or "请求失败"
    print(f"  [FETCH ERROR] {name}: {msg}")
    return _result(source, feed_url, "", msg)


async def fetch_api(client: httpx.AsyncClient, source: dict,
                     health: dict | None = None) -> dict:
    """抓取单个 API 信源，返回 {source_name, url, xml_text, error}"""
    name = source["name"]
    feed_url = source["url"]
    # 未显式配置 api_platform 时，按信源名回补，使密钥/专用请求头生效
    platform = source.get("api_platform") or SOURCE_NAME_PLATFORMS.get(name, "")
    print(f"  [FETCH API] {name} <- {feed_url}")

    try:
        _check_url_scheme(name, feed_url)
    except ValueError as e:
        print(f"  [FETCH API ERROR] {name}: {e}")
        return _result(source, feed_url, "", str(e), rtype="api", platform=platform)

    platform_handlers = {
        "arxiv": _fetch_arxiv,
        "semantic_scholar": _fetch_semantic_scholar,
        "ietf": _fetch_ietf,
        "mitre_attack": _fetch_mitre_attack,
        "github": _fetch_github,
        "github_repo": _fetch_github_repo,
        "secrss": _fetch_secrss,
        "wordpress": _fetch_wordpress,
    }

    handler = platform_handlers.get(platform)
    if not handler:
        # 无平台信息时回退：基本 GET
        print(f"  [FETCH API] {name} 无可用 api_platform，回退至基本 GET")
        cond_headers = _conditional_headers(health, name)
        try:
            resp = await _get(client, feed_url, timeout=_source_timeout(source),
                              total_timeout=_source_timeout(source),
                              follow_redirects=True, headers=cond_headers or None)
            if resp.status_code == 304:
                item = _not_modified_result(source, feed_url, resp)
                item.update({"type": "api", "api_platform": platform})
                return item
            if resp.status_code in (429, 503):
                return _http_error_result(source, feed_url, resp, name)
            resp.raise_for_status()
            text = _truncate(resp.text, name)
            _write_feed_cache(name, text)
            return _result(source, feed_url, text, None,
                           rtype="api", platform=platform,
                           etag=resp.headers.get("etag", ""),
                           last_modified=resp.headers.get("last-modified", ""))
        except Exception as e2:
            return _result(source, feed_url, "", str(e2), rtype="api", platform=platform)

    try:
        return await handler(client, source, platform)
    except Exception as e:
        print(f"  [FETCH API ERROR] {name}: {e}")
        return _result(source, feed_url, "", str(e), rtype="api", platform=platform)


async def _fetch_arxiv(client, source, platform):
    url = source["url"]
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_semantic_scholar(client, source, platform):
    """Semantic Scholar API：带 x-api-key 可显著提高频率上限"""
    url = source["url"]
    headers = {}
    if SCHOLAR_API_KEY:
        headers["x-api-key"] = SCHOLAR_API_KEY
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True, headers=headers)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_ietf(client, source, platform):
    url = source["url"]
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_mitre_attack(client, source, platform):
    """MITRE ATT&CK STIX：数据量大，单独放宽超时"""
    url = source["url"]
    resp = await _get(client, url, timeout=max(120.0, _source_timeout(source)),
                      total_timeout=max(120.0, _source_timeout(source)),
                      follow_redirects=True)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_github(client, source, platform):
    """GitHub API：带 token 可显著提高频率上限"""
    url = source["url"]
    headers = {"Accept": "application/vnd.github.v3+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True, headers=headers)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_github_repo(client, source, platform):
    """GitHub API：获取特定仓库的 Releases 或 repo 信息"""
    url = source["url"]
    headers = {"Accept": "application/vnd.github.v3+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True, headers=headers)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_secrss(client, source, platform):
    """安全内参 API：基本 GET"""
    url = source["url"]
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True)
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def _fetch_wordpress(client, source, platform):
    """WordPress REST API：基本 GET，显式要求 JSON。

    部分站点（2026-12-11 实测：绿盟科技博客）的 RSS 被 WAF 拦截，
    但 /wp-json/wp/v2/posts 仍可访问；单独给一个 handler 避免落到
    “无可用 api_platform”的通用分支。
    """
    url = source["url"]
    resp = await _get(client, url, timeout=_source_timeout(source),
                      total_timeout=_source_timeout(source),
                      follow_redirects=True,
                      headers={"Accept": "application/json"})
    resp.raise_for_status()
    return _result(source, url, _truncate(resp.text, source["name"]), None,
                   rtype="api", platform=platform)


async def fetch_all() -> list[dict]:
    """抓取所有启用的信源（处于退避期的信源本轮跳过）"""
    if not SOURCES_PATH.exists():
        raise FileNotFoundError(f"信源配置不存在: {SOURCES_PATH}")
    with open(SOURCES_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    if not isinstance(config, dict) or not isinstance(config.get("sources"), list):
        raise ValueError(f"信源配置结构不正确（缺少 sources 列表）: {SOURCES_PATH}")

    all_sources = [s for s in config["sources"] if s.get("enabled", True)]

    _migrate_feed_cache_to_gzip()
    health = _load_health()
    round_no = _next_round(health)

    sources, backoff, waiting = [], [], []
    for s in all_sources:
        due, due_reason = _source_due(health, s)
        if not due:
            waiting.append((s, due_reason))
            continue
        skip, reason = _should_backoff(health, s["name"], round_no)
        (backoff if skip else sources).append((s, reason))

    if backoff:
        print(f"[FETCHER] 退避跳过 {len(backoff)} 个信源（连续失败后按指数间隔重试）:")
        for s, reason in backoff:
            print(f"  ⏳ {s['name']}: {reason}")
    if waiting:
        print(f"[FETCHER] 观察名单跳过 {len(waiting)} 个信源（距上次成功未满 7 天）:")
        for s, reason in waiting:
            print(f"  🕒 {s['name']}: {reason}")

    print(f"[FETCHER] 开始抓取 {len(sources)} 个信源（退避跳过 {len(backoff)} 个，"
          f"观察名单 {len(waiting)} 个，第 {round_no} 轮）...")

    headers = {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
    }
    async with httpx.AsyncClient(headers=headers) as client:
        tasks = []
        for src, _ in sources:
            if src.get("type") == "api":
                tasks.append(fetch_api(client, src, health))
            else:
                tasks.append(fetch_feed(client, src, health))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        results = [r if isinstance(r, dict) else {
            "source_name": "",
            "language": "",
            "url": "",
            "type": "",
            "xml_text": "",
            "fetch_time": datetime.now().isoformat(),
            "error": str(r),
        } for r in results]

    # 退避跳过的信源：只记录状态，**不计入失败次数**（旧实现每轮都 +1，
    # 导致“连续 N 次失败”虚高且永远无法恢复）
    for s, reason in backoff:
        results.append({
            "source_name": s["name"],
            "language": s.get("language", "en"),
            "url": s["url"],
            "type": s.get("type", "rss"),
            "xml_text": "",
            "fetch_time": datetime.now().isoformat(),
            "error": f"backoff ({reason})",
        })

    # 更新健康记录（仅真实抓取的信源）
    for r in results:
        name = r.get("source_name", "")
        if not name or (isinstance(r.get("error"), str)
                        and r["error"].startswith("backoff")):
            continue
        _update_health(health, name, r["error"] is None, round_no, r.get("error"))
        h = health.setdefault(name, {})
        if r.get("etag"):
            h["etag"] = r["etag"]
        if r.get("last_modified"):
            h["last_modified"] = r["last_modified"]
        if r.get("not_modified"):
            h["last_not_modified"] = datetime.now().isoformat()
        if r.get("retry_after") is not None:
            try:
                h["next_allowed_at"] = (utc_now_naive() + timedelta(
                    seconds=float(r["retry_after"]))).isoformat()
            except (TypeError, ValueError):
                pass

    recovered = [n for n, h in health.items()
                 if n != HEALTH_META_KEY and isinstance(h, dict)
                 and h.get("recovered_at", "").startswith(datetime.now().strftime("%Y-%m-%d"))]
    if recovered:
        print(f"[FETCHER] 已恢复正常抓取的信源: {', '.join(recovered)}")

    _save_health(health)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # raw_items 不再重复保存整份 XML：成功响应先确保写入 feed_cache，
    # 再清空 xml_text。解析步骤（含 --skip-fetch）从缓存按源名读取。
    # 缓存写失败时保留 xml_text，宁可多占空间也不能丢内容。
    for r in results:
        name = r.get("source_name", "")
        text = r.get("xml_text") or ""
        if not name or not text:
            continue
        if not _has_feed_cache(name):
            _write_feed_cache(name, text)
        if _has_feed_cache(name):
            r["xml_text"] = ""
    atomic_write(RAW_ITEMS_PATH, results, indent=2)

    # 每个信源的抓取状态（供管理后台展示）
    fetch_status = {}
    for r in results:
        name = r.get("source_name", "")
        if not name:
            continue
        error = r.get("error")
        if error is None and r.get("not_modified"):
            status = "not_modified"
        elif error is None:
            status = "success"
        elif isinstance(error, str) and error.startswith("backoff"):
            status = "backoff"
        else:
            status = "error"
        fetch_status[name] = {
            "status": status,
            "error": error,
            "fetch_time": r.get("fetch_time", ""),
        }
    atomic_write(DATA_DIR / "fetch_status.json", fetch_status, indent=2)

    success = sum(1 for r in results if r.get("error") is None)
    not_modified_count = sum(1 for r in results if r.get("not_modified"))
    backoff_count = sum(1 for r in results
                        if isinstance(r.get("error"), str) and r["error"].startswith("backoff"))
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
                  "其中含各信源原始响应全文，可考虑精简信源")
    except OSError:
        pass

    return results


if __name__ == "__main__":
    asyncio.run(fetch_all())
