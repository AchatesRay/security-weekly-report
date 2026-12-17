"""AI 输出解析与结构校验。

原则：模型输出只当作候选，必须通过结构、枚举和事实一致性校验才写回。
任何一项不通过都按失败处理，由调用方回退到规则结果。
"""

from __future__ import annotations

import json
import re

_CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}", re.I)
_NUM_RE = re.compile(r"\d+(?:\.\d+)*%?")
_URL_RE = re.compile(r"https?://|www\.", re.I)
_MD_RE = re.compile(r"[*_#`>]+")
_ISSUE_TYPES = {"sidebar", "breadcrumb", "template",
                "duplicate", "truncated", "encoding"}


def parse_json_object(text: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("空响应")
    value = text.strip().lstrip("\ufeff")
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    start, end = value.find("{"), value.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("响应中没有 JSON 对象")
    payload = json.loads(value[start:end + 1])
    if not isinstance(payload, dict):
        raise ValueError("JSON 顶层必须是对象")
    return payload


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _clean(text: str, limit: int = 0) -> str:
    value = str(text or "").strip()
    value = _MD_RE.sub("", value)
    value = re.sub(r"\s+", " ", value).strip()
    if limit and len(value) > limit:
        value = value[:limit].rstrip()
    return value


def _quote_ok(quote: str, source: str) -> bool:
    q = _norm(quote)
    if len(q) < 8:
        return False
    return q in _norm(source)


def _numbers(text: str) -> list[str]:
    return [m.group(0) for m in _NUM_RE.finditer(str(text or ""))]


def _numbers_supported(text: str, source: str) -> bool:
    src = _norm(source)
    for token in _numbers(text):
        token = token.rstrip("%")
        if len(token) < 2 and token not in src:
            continue
        if token not in src:
            return False
    return True


def _confidence(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def validate_summary(payload: dict, source: str,
                     min_chars: int = 120, max_chars: int = 280) -> dict:
    summary = _clean(payload.get("summary"))
    if not summary:
        raise ValueError("摘要为空")
    if _URL_RE.search(summary):
        raise ValueError("摘要含有 URL")
    if any(x in summary for x in ("本文", "小编", "点击", "关注我们")):
        raise ValueError("摘要含有套话")
    if not (min_chars <= len(summary) <= max_chars):
        raise ValueError(f"摘要长度 {len(summary)} 不在 {min_chars}–{max_chars}")
    if summary[-1] not in "。！？；":
        raise ValueError("摘要不是完整句")
    if not _numbers_supported(summary, source):
        raise ValueError("摘要中的数字/CVE 未在原文出现")
    for cve in _CVE_RE.findall(summary):
        if cve.lower() not in source.lower():
            raise ValueError(f"CVE 未在原文出现: {cve}")
    evidence = payload.get("evidence") if isinstance(payload.get("evidence"), list) else []
    quotes = []
    for row in evidence:
        quote = _clean(row.get("quote") if isinstance(row, dict) else row)
        if quote and _quote_ok(quote, source):
            quotes.append(quote)
    if not quotes:
        raise ValueError("没有可命中的证据句")
    return {"summary": summary, "evidence": [{"quote": q} for q in quotes[:3]],
            "confidence": _confidence(payload.get("confidence"))}


def validate_digest(payload: dict, items: list[dict]) -> dict:
    known = {str(x.get("item_id")): x for x in items if x.get("item_id")}
    headline = _clean(payload.get("headline"), 40)
    trend = _clean(payload.get("trend"), 200)
    if not headline:
        raise ValueError("缺少 headline")
    bullets = payload.get("bullets")
    if not isinstance(bullets, list) or not (3 <= len(bullets) <= 5):
        raise ValueError("要点数量必须是 3–5")
    clean_bullets = []
    for row in bullets:
        if not isinstance(row, dict):
            continue
        text = _clean(row.get("text"), 160)
        ids = [str(x) for x in (row.get("item_ids") or []) if str(x) in known]
        if not text or not ids:
            continue
        source = " ".join(
            (known[i].get("title") or "") + " " + (known[i].get("ai_summary")
             or known[i].get("summary") or "") for i in ids)
        if not _numbers_supported(text, source):
            raise ValueError("要点中的数字未在被引用条目中出现")
        clean_bullets.append({"text": text, "item_ids": ids[:3]})
    if len(clean_bullets) < 3:
        raise ValueError("有效要点少于 3 条")
    watchlist = payload.get("watchlist")
    watchlist = [_clean(x, 80) for x in watchlist if _clean(x, 80)] \
        if isinstance(watchlist, list) else []
    return {"headline": headline, "bullets": clean_bullets,
            "trend": trend, "watchlist": watchlist[:5]}


def validate_review(payload: dict, source: str) -> dict:
    verdict = str(payload.get("verdict") or "").lower()
    if verdict not in ("include", "exclude", "uncertain"):
        raise ValueError("verdict 非法")
    reason = _clean(payload.get("reason"), 160)
    if not reason:
        raise ValueError("缺少 reason")
    quotes = []
    evidence = payload.get("evidence") if isinstance(payload.get("evidence"), list) else []
    for row in evidence:
        quote = _clean(row.get("quote") if isinstance(row, dict) else row)
        if quote and _quote_ok(quote, source):
            quotes.append(quote)
    return {"verdict": verdict, "confidence": _confidence(
        payload.get("confidence")), "reason": reason,
        "evidence": [{"quote": q} for q in quotes[:2]],
        "risk": _clean(payload.get("risk"), 120)}


def validate_categories(payload: dict, allowed: set[str],
                        valid_ids: set[str]) -> list[dict]:
    rows = payload.get("items")
    if not isinstance(rows, list):
        raise ValueError("缺少 items 数组")
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("id") or "")
        category = str(row.get("category") or "").strip()
        if iid not in valid_ids or category not in allowed:
            continue
        out.append({"id": iid, "category": category,
                    "confidence": _confidence(row.get("confidence")),
                    "reason": _clean(row.get("reason"), 100)})
    if not out:
        raise ValueError("没有合法分类结果")
    return out


def validate_quality(payload: dict) -> dict:
    try:
        score = int(round(float(payload.get("score"))))
    except (TypeError, ValueError):
        raise ValueError("score 非法")
    score = max(0, min(100, score))
    issues = []
    rows = payload.get("issues") if isinstance(payload.get("issues"), list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("type") or "").lower()
        if kind in _ISSUE_TYPES:
            issues.append({"type": kind, "quote": _clean(row.get("quote"), 120)})
    selector = _clean(payload.get("suggested_selector"), 120)
    if selector and not re.match(r"^[#.\w\s>:\-\[\]=\"']+$", selector):
        selector = ""
    return {"score": score, "issues": issues[:8],
            "suggested_selector": selector}


def validate_dedup(payload: dict) -> dict:
    same = bool(payload.get("same_event"))
    confidence = _confidence(payload.get("confidence"))
    representative = str(payload.get("representative") or "").upper()
    if representative not in ("A", "B", ""):
        representative = ""
    return {"same_event": same, "confidence": confidence,
            "reason": _clean(payload.get("reason"), 160),
            "representative": representative}
