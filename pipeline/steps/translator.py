"""翻译模块：非中文标题/摘要 → 中文（腾讯云 TMT / 百度翻译）。

只翻 settings.translate.fields 指定字段；译文落盘缓存，额度/鉴权错误立即停手。
"""

import hashlib
import json
import os
import random
import time
from datetime import datetime as dt

from ..utils import (DATA_DIR, SETTINGS_PATH, STATE_DIR, TRANSLATE_CACHE_PATH,
                     atomic_write, load_secrets)

ENHANCED_ITEMS_PATH = DATA_DIR / "enhanced_items.json"
TRANSLATED_ITEMS_PATH = DATA_DIR / "translated_items.json"
TRANSLATION_STATUS_PATH = DATA_DIR / "translation_status.json"

PROVIDERS = {
    "tencent": {"label": "腾讯云 TMT", "max_chars": 1500, "interval": 0.22,
                "price_per_million": 58.0, "quota_note": "免费额度 500 万字符/月"},
    "baidu": {"label": "百度翻译", "max_chars": 1000, "interval": 1.5,
              "price_per_million": 49.0,
              "quota_note": "标准版 5 万字符/月，实名升级后 100 万字符/月"},
}
DEFAULT_PROVIDER = "tencent"
BAIDU_API_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"
RETRY_BACKOFF = (1.0, 3.0, 7.0)
FATAL_MARKERS = ("NoFreeAmount", "UserNotRegistered", "ServiceIsolate",
                 "AuthFailure", "UnauthorizedOperation", "InvalidCredential",
                 "InsufficientBalance", "No module named", "has no attribute",
                 "52003", "54001", "54004", "58000", "58001", "58002", "90107")
SUPPORTED_FIELDS = ("title", "summary", "ai_summary")
DEFAULT_TRANSLATE_FIELDS = ("title", "ai_summary")

_cache: dict[str, dict] = {}
_cache_loaded = False
_cache_dirty = False
_fatal_reason: str | None = None
_fatal_code: str | None = None
_stats = {"calls": 0, "cache_hits": 0, "failures": 0, "chars": 0,
          "retries": 0, "skipped_not_displayed": 0}


def _is_chinese(text: str) -> bool:
    if not text:
        return False
    chinese = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
    compact = sum(1 for c in text if not c.isspace())
    if not compact:
        return False
    if chinese >= 6 and chinese / compact >= 0.15:
        return True
    return chinese > len(text) * 0.3


def needs_translation(text: str) -> bool:
    return bool(text and text.strip()) and not _is_chinese(text)


def _load_translate_config() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f).get("translate", {})
    except Exception:
        return {}


def fields_to_translate() -> tuple[str, ...]:
    raw = _load_translate_config().get("fields")
    if isinstance(raw, list):
        selected = tuple(f for f in raw if f in SUPPORTED_FIELDS)
        if selected:
            return selected
    return DEFAULT_TRANSLATE_FIELDS


_translate_cfg = _load_translate_config()
try:
    TRANSLATE_TIMEOUT = int(_translate_cfg.get("timeout", 8))
except (TypeError, ValueError):
    TRANSLATE_TIMEOUT = 8


def _cfg_int(key: str, default: int) -> int:
    try:
        return int(_translate_cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def _cfg_bool(key: str, default: bool) -> bool:
    value = _translate_cfg.get(key, default)
    return value if isinstance(value, bool) else default


def active_provider() -> str:
    name = str(_translate_cfg.get("provider") or DEFAULT_PROVIDER).strip().lower()
    return name if name in PROVIDERS else DEFAULT_PROVIDER


def _provider_meta() -> dict:
    return PROVIDERS[active_provider()]


def _get_tencent_creds() -> tuple[str, str]:
    secrets = load_secrets()
    sid = (secrets.get("tmt_secret_id") or os.environ.get("TMT_SECRET_ID")
           or os.environ.get("TENCENT_SECRET_ID"))
    key = (secrets.get("tmt_secret_key") or os.environ.get("TMT_SECRET_KEY")
           or os.environ.get("TENCENT_SECRET_KEY"))
    return sid or "", key or ""


def _get_baidu_creds() -> tuple[str, str]:
    secrets = load_secrets()
    appid = (secrets.get("baidu_appid") or os.environ.get("BAIDU_APPID")
             or os.environ.get("BAIDU_APP_ID"))
    key = (secrets.get("baidu_key") or os.environ.get("BAIDU_KEY")
           or os.environ.get("BAIDU_SECRET_KEY"))
    return str(appid or ""), str(key or "")


def translation_available() -> bool:
    if active_provider() == "baidu":
        appid, key = _get_baidu_creds()
        return bool(appid and key)
    sid, key = _get_tencent_creds()
    return bool(sid and key)


def _load_cache():
    global _cache, _cache_loaded
    if _cache_loaded:
        return
    _cache_loaded = True
    if not _cfg_bool("cache_enabled", True):
        print("[TRANSLATOR] 译文缓存已关闭（translate.cache_enabled=false）")
        return
    if not TRANSLATE_CACHE_PATH.exists():
        return
    try:
        with open(TRANSLATE_CACHE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            _cache = {k: v for k, v in raw.items()
                      if isinstance(v, dict) and isinstance(v.get("t"), str)}
        print(f"[TRANSLATOR] 译文缓存已载入: {len(_cache)} 条")
    except Exception as e:
        print(f"[TRANSLATOR] 译文缓存读取失败（按空缓存继续）: "
              f"{type(e).__name__}: {e}")


def _save_cache():
    global _cache, _cache_dirty
    if not _cfg_bool("cache_enabled", True) or not _cache_dirty:
        return
    limit = max(_cfg_int("cache_max_entries", 20000), 100)
    if len(_cache) > limit:
        kept = sorted(_cache.items(),
                      key=lambda kv: str(kv[1].get("ts") or ""),
                      reverse=True)[:limit]
        _cache = dict(kept)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write(TRANSLATE_CACHE_PATH, _cache, separators=(",", ":"))
        _cache_dirty = False
    except Exception as e:
        print(f"[TRANSLATOR] 译文缓存写入失败: {type(e).__name__}: {e}")


def _cache_key(payload: str) -> str:
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"{active_provider()}:{digest}"


def _mark_fatal(err: str) -> bool:
    global _fatal_reason, _fatal_code
    for marker in FATAL_MARKERS:
        if marker in err:
            if _fatal_reason is None:
                _fatal_code = marker
                _fatal_reason = f"{_provider_meta()['label']} 返回 {marker}"
                print(f"[TRANSLATOR] 翻译通道不可用（{marker}），"
                      f"已停止后续调用：{err[:200]}")
            return True
    return False


def _call_tencent_translate(text: str) -> str | None:
    secret_id, secret_key = _get_tencent_creds()
    if not secret_id or not secret_key:
        return None
    try:
        from tencentcloud.common import credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.tmt.v20180321 import tmt_client, models

        cred = credential.Credential(secret_id, secret_key)
        http_profile = HttpProfile()
        http_profile.reqTimeout = TRANSLATE_TIMEOUT
        client_profile = ClientProfile()
        client_profile.httpProfile = http_profile
        client = tmt_client.TmtClient(cred, "ap-guangzhou", client_profile)
        req = models.TextTranslateRequest()
        req.SourceText = text
        req.Source = "auto"
        req.Target = "zh"
        req.ProjectId = 0
        return client.TextTranslate(req).TargetText
    except Exception as e:
        _stats["failures"] += 1
        err = f"{type(e).__name__}: {e}"
        if not _mark_fatal(err):
            print(f"[TRANSLATOR] 腾讯云翻译失败: {err[:200]}")
        return None


def _call_baidu_translate(text: str) -> str | None:
    appid, secret = _get_baidu_creds()
    if not appid or not secret:
        return None
    try:
        import httpx

        salt = str(random.randint(32768, 65536))
        sign = hashlib.md5(
            (appid + text + salt + secret).encode("utf-8")).hexdigest()
        payload = {"q": text, "from": "auto", "to": "zh", "appid": appid,
                   "salt": salt, "sign": sign}
        resp = httpx.post(BAIDU_API_URL, data=payload, timeout=TRANSLATE_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        _stats["failures"] += 1
        err = f"{type(e).__name__}: {e}"
        if not _mark_fatal(err):
            print(f"[TRANSLATOR] 百度翻译请求失败: {err[:200]}")
        return None
    if data.get("error_code"):
        _stats["failures"] += 1
        err = f"{data.get('error_code')}: {data.get('error_msg', '')}"
        if not _mark_fatal(err):
            print(f"[TRANSLATOR] 百度翻译失败: {err[:200]}")
        return None
    parts = [r.get("dst", "") for r in (data.get("trans_result") or [])
             if r.get("dst")]
    return "\n".join(parts) if parts else None


def _call_provider(text: str) -> str | None:
    if active_provider() == "baidu":
        return _call_baidu_translate(text)
    return _call_tencent_translate(text)


def _translate_with_retry(payload: str) -> str | None:
    retries = max(_cfg_int("retry_times", len(RETRY_BACKOFF)), 0)
    attempt = 0
    while True:
        if _fatal_reason:
            return None
        _stats["calls"] += 1
        try:
            result = _call_provider(payload)
        except Exception as e:
            _stats["failures"] += 1
            err = f"{type(e).__name__}: {e}"
            if not _mark_fatal(err):
                print(f"[TRANSLATOR] 翻译调用异常: {err[:200]}")
            result = None
        if result is not None and result.strip():
            if result != payload:
                return result
            if sum(1 for c in payload if '\u4e00' <= c <= '\u9fff') >= 2:
                return result
        if result is not None:
            _stats["failures"] += 1
            print(f"[TRANSLATOR] 译文不可用"
                  f"（{'原样返回' if result == payload else '空'}），"
                  f"按失败重试：{payload[:40]!r}")
        if _fatal_reason or attempt >= retries:
            return None
        wait = RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)]
        _stats["retries"] += 1
        attempt += 1
        print(f"[TRANSLATOR] 第 {attempt}/{retries} 次重试（等待 {wait:.0f}s）")
        time.sleep(wait)


def _translate_one(text: str) -> tuple[str, bool]:
    global _cache_dirty
    if not text or not text.strip():
        return text, False
    payload = text[:_provider_meta()["max_chars"]]
    key = _cache_key(payload)
    cached = _cache.get(key)
    if isinstance(cached, dict) and cached.get("t"):
        _stats["cache_hits"] += 1
        cached["hits"] = int(cached.get("hits") or 0) + 1
        cached["ts"] = dt.now().isoformat(timespec="seconds")
        _cache_dirty = True
        return cached["t"], True
    if _fatal_reason:
        return text, False
    _stats["chars"] += len(payload)
    result = _translate_with_retry(payload)
    if _stats["calls"]:
        time.sleep(_provider_meta()["interval"])
    if (result is not None and result.strip() and result == payload
            and sum(1 for c in payload if '\u4e00' <= c <= '\u9fff') >= 2):
        _cache[key] = {"t": payload,
                       "ts": dt.now().isoformat(timespec="seconds"), "hits": 0}
        _cache_dirty = True
        return payload, True
    if result is not None and result.strip() and result != payload:
        _cache[key] = {"t": result,
                       "ts": dt.now().isoformat(timespec="seconds"), "hits": 0}
        _cache_dirty = True
        return result, True
    return text, False


def translate_text_ex(text: str) -> tuple[str, bool]:
    return _translate_one(text)


def _display_object_ids(items: list[dict]) -> set[int]:
    from .report_generator import select_display_items
    accepted, review = select_display_items(items)
    return {id(x) for x in accepted} | {id(x) for x in review}


def translate_all() -> tuple[list[dict], dict]:
    if not ENHANCED_ITEMS_PATH.exists():
        raise FileNotFoundError(
            f"缺少上一步产物 {ENHANCED_ITEMS_PATH}，无法翻译（请检查摘要步骤）")
    with open(ENHANCED_ITEMS_PATH, "r", encoding="utf-8") as f:
        items = json.load(f)
    start = dt.now()
    _load_cache()
    fields = fields_to_translate()
    only_displayed = _cfg_bool("only_displayed", True)
    visible_ids: set[int] | None = None
    if only_displayed:
        try:
            visible_ids = _display_object_ids(items)
        except Exception as e:
            print(f"[TRANSLATOR] 无法确定上屏条目，本次全量翻译: "
                  f"{type(e).__name__}: {e}")

    def displayed(item: dict) -> bool:
        return visible_ids is None or id(item) in visible_ids

    scope = "仅上屏条目" if visible_ids is not None else "全部条目"
    print(f"[TRANSLATOR] 渠道: {_provider_meta()['label']}；"
          f"翻译范围: {', '.join(fields)}（{scope}，正文不翻译；"
          f"范围可在 settings.json 的 translate.fields 调整）")

    title_total = title_ok = summary_total = summary_ok = 0
    ai_total = ai_ok = 0
    for idx, item in enumerate(items):
        if not displayed(item):
            _stats["skipped_not_displayed"] += 1
            item["translate_skipped"] = True
            continue
        item.pop("translate_skipped", None)
        title = item.get("title", "") or ""
        if "title" in fields and needs_translation(title):
            title_total += 1
            translated, ok = translate_text_ex(title)
            item["title_zh"] = translated
            item["title_translated"] = ok
            if ok:
                title_ok += 1
        else:
            item["title_zh"] = title
            item["title_translated"] = True
        if "summary" in fields:
            summary = item.get("original_summary") or item.get("summary", "") or ""
            if needs_translation(summary):
                summary_total += 1
                translated, ok = translate_text_ex(summary)
                item["summary_zh"] = translated
                item["summary_translated"] = ok
                if ok:
                    summary_ok += 1
            else:
                item["summary_zh"] = summary
                item["summary_translated"] = True
        else:
            item.pop("summary_zh", None)
            item["summary_translated"] = False
        if (idx + 1) % 10 == 0:
            elapsed = (dt.now() - start).total_seconds()
            print(f"  [TRANSLATOR] 进度: {idx+1}/{len(items)} ({elapsed:.0f}s)")

    for item in items:
        if not displayed(item):
            continue
        ai_summary = item.get("ai_summary", "") or ""
        if "ai_summary" in fields and needs_translation(ai_summary):
            ai_total += 1
            translated, ok = translate_text_ex(ai_summary)
            item["ai_summary_zh"] = translated
            item["ai_summary_translated"] = ok
            if ok:
                ai_ok += 1
        else:
            item["ai_summary_zh"] = ai_summary
            item["ai_summary_translated"] = True

    _save_cache()
    elapsed = (dt.now() - start).total_seconds()
    price = _provider_meta()["price_per_million"]
    untranslated = ((title_total - title_ok) + (summary_total - summary_ok)
                    + (ai_total - ai_ok))
    print(f"[TRANSLATOR] 翻译完成: 标题 {title_ok}/{title_total}, "
          f"AI 摘要 {ai_ok}/{ai_total}"
          + (f", 短摘要 {summary_ok}/{summary_total}" if "summary" in fields
             else "（短摘要/正文未翻译）")
          + f", 失败 {untranslated} 处, 耗时 {elapsed:.0f}s"
          f"（API 调用 {_stats['calls']} 次，缓存命中 {_stats['cache_hits']} 次，"
          f"跳过未上屏 {_stats['skipped_not_displayed']} 条，"
          f"消耗 {_stats['chars']:,} 字符 ≈ "
          f"{_stats['chars'] / 1_000_000 * price:.3f} 元）")
    atomic_write(TRANSLATED_ITEMS_PATH, items, indent=2)
    return items, {
        "title_total": title_total, "title_ok": title_ok,
        "summary_total": summary_total, "summary_ok": summary_ok,
        "ai_total": ai_total, "ai_ok": ai_ok,
        "untranslated": untranslated,
        "api_calls": _stats["calls"], "cache_hits": _stats["cache_hits"],
        "retries": _stats["retries"], "failures": _stats["failures"],
        "skipped_not_displayed": _stats["skipped_not_displayed"],
        "chars_used": _stats["chars"],
        "estimated_cost_yuan": round(_stats["chars"] / 1_000_000 * price, 4),
        "cached_entries": len(_cache),
    }


def _fatal_status_message() -> str:
    label = _provider_meta()["label"]
    messages = {
        "NoFreeAmount": (f"{label}免费额度已用完（NoFreeAmount）。未翻译内容在报告中"
                         "保持原文；充值或购买资源包后重跑即可，已翻译过的内容命中"
                         "本地缓存、不会重复计费。"),
        "54004": (f"{label}账户额度/余额不足（54004）。未翻译内容在报告中保持原文；"
                  "充值后重跑即可，已翻译内容命中本地缓存、不会重复计费。"),
        "52003": ("百度翻译未授权（52003）：APP ID 或密钥不正确，或该应用未开通"
                  "通用翻译服务。请核对 config/secrets.json 里的 "
                  "baidu_appid / baidu_key。"),
        "54001": ("百度翻译签名错误（54001）：通常是密钥填错（APP ID 与密钥不匹配）。"
                  "请核对 config/secrets.json 里的 baidu_appid / baidu_key。"),
        "UserNotRegistered": ("腾讯云账号未开通机器翻译服务，请在控制台开通后重跑。"
                              "未翻译内容在报告中保持原文。"),
        "No module named": ("未装腾讯云 SDK（tencentcloud-sdk-python），无法调用翻译"
                            "接口。请执行 pip install -r requirements.txt 后重跑；"
                            "未翻译内容在报告中保持原文。"),
        "has no attribute": ("腾讯云 SDK 版本与代码不匹配（缺少 TextTranslateRequest "
                             "接口）。请按 requirements.txt 的锁定版本重装 "
                             "tencentcloud-sdk-python 后重跑。"),
    }
    if _fatal_code in messages:
        return messages[_fatal_code]
    if _fatal_code in ("AuthFailure", "UnauthorizedOperation", "InvalidCredential"):
        return ("翻译鉴权失败，请检查 config/secrets.json 或 .env 中的密钥是否有效。"
                "未翻译内容在报告中保持原文。")
    return (f"翻译通道不可用（{_fatal_reason or '未知原因'}），"
            "未翻译内容在报告中保持原文。")


def run():
    if not ENHANCED_ITEMS_PATH.exists():
        raise FileNotFoundError(
            f"缺少上一步产物 {ENHANCED_ITEMS_PATH}，无法翻译（请检查摘要步骤）")
    provider = active_provider()
    label = _provider_meta()["label"]
    if not translation_available():
        print(f"[TRANSLATOR] {label}未配置（腾讯云需 TMT_SECRET_ID/TMT_SECRET_KEY，"
              "百度需 baidu_appid/baidu_key；可从 .env 或 config/secrets.json 读取）")
        print("[TRANSLATOR] 跳过翻译阶段，非中文内容将保持原文")
        with open(ENHANCED_ITEMS_PATH, "r", encoding="utf-8") as f:
            items = json.load(f)
        atomic_write(TRANSLATED_ITEMS_PATH, items, indent=2)
        atomic_write(TRANSLATION_STATUS_PATH, {
            "status": "unavailable", "provider": provider,
            "message": f"{label}密钥未配置，非中文内容将显示原文",
            "untranslated": len(items),
        })
        return items

    items, stats = translate_all()
    if _fatal_reason:
        if _fatal_code in ("54004", "NoFreeAmount"):
            status = "quota_exhausted"
        elif _fatal_code in ("No module named", "has no attribute"):
            status = "sdk_missing"
        else:
            status = "auth_failed"
        message = _fatal_status_message()
    elif stats["untranslated"]:
        status = "partial"
        message = f"有 {stats['untranslated']} 处内容翻译失败，已保留原文"
    else:
        status, message = "ok", ""
    atomic_write(TRANSLATION_STATUS_PATH, {
        "status": status, "message": message, "provider": provider,
        "provider_label": label, "fatal_error": _fatal_reason, **stats,
    })
    if _fatal_reason:
        print(f"[TRANSLATOR] 警告：{message}")
    elif stats["untranslated"]:
        print(f"[TRANSLATOR] 警告：{stats['untranslated']} 处内容未能翻译，"
              "报告中将显示原文")
    return items


if __name__ == "__main__":
    run()
