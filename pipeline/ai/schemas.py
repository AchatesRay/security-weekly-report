"""AI 输出解析与结构校验。

原则：模型输出只当作候选，必须通过结构、枚举和事实一致性校验才写回。
任何一项不通过都按失败处理，由调用方回退到规则结果。
"""

from __future__ import annotations

import json
import re

_CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}", re.I)
_NUM_RE = re.compile(r"\d+(?:\.\d+)*%?")
_UNIT_RE = re.compile(r"\s*(万|亿|千|百|thousand|million|billion)", re.I)
_URL_RE = re.compile(r"https?://|www\.", re.I)
_MD_RE = re.compile(r"[*_#`>]+")
_ISSUE_TYPES = {"sidebar", "breadcrumb", "template",
                "duplicate", "truncated", "encoding"}

# 数字事实校验用的归一表：英文原文常被模型改写成中文日期/金额/百分比，
# 只做字面比对会把正确摘要判成编造（2026-12-18 实测 4/5 条失败属此）。
_UNIT_SCALES = {"百": 100.0, "千": 1000.0, "万": 10000.0,
                "亿": 100000000.0, "thousand": 1000.0,
                "million": 1000000.0, "billion": 1000000000.0}
_MONTHS = {"jan": 1, "january": 1, "feb": 2, "february": 2,
           "mar": 3, "march": 3, "apr": 4, "april": 4,
           "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
           "aug": 8, "august": 8, "sep": 9, "sept": 9,
           "september": 9, "oct": 10, "october": 10,
           "nov": 11, "november": 11, "dec": 12, "december": 12}
_SMALL_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
                "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
                "fourteen": 14, "fifteen": 15, "sixteen": 16,
                "seventeen": 17, "eighteen": 18, "nineteen": 19,
                "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
                "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_SCALE_WORDS = {"hundred": 100, "thousand": 1000,
                "million": 1000000, "billion": 1000000000}
_WORD_RE = re.compile(r"[a-z]+", re.I)
_MONTH_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)\b\.?")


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
    return [token for token, _ in _collect_numbers(text)]


def _word_run_value(words: list[str]) -> float | None:
    """把一段英文数词（twenty-six / fifty-eight million）换算成数值。"""
    total = 0.0
    current = 0.0
    seen = False
    for word in words:
        if word == "and":
            continue
        if word in _SMALL_WORDS:
            current += _SMALL_WORDS[word]
            seen = True
        elif word in _SCALE_WORDS:
            if not seen:
                continue
            scale = _SCALE_WORDS[word]
            if scale == 100:
                current = max(1.0, current) * scale
            else:
                total += max(1.0, current) * scale
                current = 0.0
    return total + current if seen else None


def _collect_numbers(text: str) -> list[tuple[str, float | None]]:
    """收集文本里的数字 token 与可换算数值。

    ``token`` 用于字面比对（已去千分位逗号），``value`` 用于金额/百分比/
    中英文单位换算后的等价比对（如 ``$58 million`` ↔ ``5800万``）。
    """
    raw = str(text or "")
    normalized = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", raw)
    entries: list[tuple[str, float | None]] = []
    for match in _NUM_RE.finditer(normalized):
        token = match.group(0).rstrip("%％")
        value = None
        if token.count(".") <= 1:
            try:
                value = float(token)
            except ValueError:
                value = None
        unit = _UNIT_RE.match(normalized, match.end())
        if unit and value is not None:
            scale = _UNIT_SCALES.get(unit.group(1).lower())
            if scale:
                value = round(value * scale, 6)
        entries.append((token, value))

    words = _WORD_RE.findall(normalized.lower())
    run: list[str] = []

    def _flush(run_words: list[str]) -> None:
        value = _word_run_value(run_words)
        if value is None:
            return
        entries.append((str(int(value)) if value.is_integer()
                        else str(value), value))
        if value >= 10000 and value % 10000 == 0:
            entries.append((str(int(value // 10000)), None))
        if value >= 100000000 and value % 100000000 == 0:
            entries.append((str(int(value // 100000000)), None))

    for word in words:
        if word in _SMALL_WORDS or word in _SCALE_WORDS or (
                word == "and" and run):
            run.append(word)
            # million/billion 之后紧跟的数字通常已是下一句话，先结算
            if word in ("thousand", "million", "billion"):
                _flush(run)
                run = []
        else:
            _flush(run)
            run = []
    _flush(run)

    # 月份名 → 月份数字：December 16 可对上中文“12月16日”。
    for month in _MONTH_RE.finditer(normalized):
        number = _MONTHS.get(month.group(1).lower())
        if number:
            entries.append((str(number), None))
    return entries


def _numbers_supported(text: str, source: str) -> bool:
    """数字/日期/金额/百分比在原文中有等价写法即通过。

    保留原有“单个数字不强制命中”的宽松规则，避免“5 个”这类量词误杀。
    """
    source_entries = _collect_numbers(source)
    source_tokens = {token for token, _ in source_entries}
    source_values = {value for _, value in source_entries if value is not None}
    for token, value in _collect_numbers(text):
        if token in source_tokens:
            continue
        if value is not None and value in source_values:
            continue
        if len(token) < 2:
            continue
        return False
    return True


def _confidence(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def validate_summary(payload: dict, source: str) -> dict:
    summary = _clean(payload.get("summary"))
    if not summary:
        raise ValueError("摘要为空")
    if _URL_RE.search(summary):
        raise ValueError("摘要含有 URL")
    if any(x in summary for x in ("本文", "小编", "点击", "关注我们")):
        raise ValueError("摘要含有套话")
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


def _digest_item_text(item: dict) -> str:
    # 来源名也属于模型可见事实：如“Unit 42”中的 42 不应被当成编造数字。
    return ((item.get("title") or "") + " " +
            (item.get("source_name") or "") + " " +
            (item.get("ai_summary") or item.get("summary") or ""))


def _digest_item_view(item: dict) -> dict:
    return {
        "item_id": str(item.get("item_id") or ""),
        "title": _clean(item.get("title"), 200),
        "source": _clean(item.get("source_name"), 80),
        "category": _clean(item.get("category"), 80),
    }


def _validate_legacy_digest(payload: dict, known: dict, headline: str,
                            trend: str, watchlist: list) -> dict:
    """兼容旧版 bullets（3–5 条）结构，仅用于旧缓存/旧调用方。"""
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
        source = " ".join(_digest_item_text(known[i]) for i in ids)
        if not _numbers_supported(text, source):
            raise ValueError("要点中的数字未在被引用条目中出现")
        clean_bullets.append({"text": text, "item_ids": ids[:3]})
    if len(clean_bullets) < 3:
        raise ValueError("有效要点少于 3 条")
    return {"version": 1, "headline": headline, "picks": [], "events": [],
            "bullets": clean_bullets, "trend": trend, "watchlist": watchlist[:5]}


def validate_digest(payload: dict, items: list[dict]) -> dict:
    """校验“3 篇精选 + 10 条事件”杂志式 digest v2；兼容旧 bullets 结构。

    服务端补全 picks 的 title/source/category/alternates，以及 events 的 refs，
    模型只需给出 item_id / 理由 / 事件文案，避免它复述标题与来源时出错。
    """
    known = {str(x.get("item_id")): x for x in items if x.get("item_id")}
    headline = _clean(payload.get("headline"), 40)
    trend = _clean(payload.get("trend"), 200)
    if not headline:
        raise ValueError("缺少 headline")
    watchlist = payload.get("watchlist")
    watchlist = [_clean(x, 80) for x in watchlist if _clean(x, 80)] \
        if isinstance(watchlist, list) else []

    raw_picks = payload.get("picks")
    raw_events = payload.get("events")
    if not isinstance(raw_picks, list) and not isinstance(raw_events, list):
        if "bullets" in payload:
            return _validate_legacy_digest(payload, known, headline, trend, watchlist)
        raise ValueError("缺少 picks/events")
    if not isinstance(raw_picks, list):
        raw_picks = []
    if not isinstance(raw_events, list):
        raw_events = []
    if not known:
        raise ValueError("没有可用条目")

    # ── picks：恰好 3 篇（候选不足时取实际数量），不同信源/主题（候选允许时）──
    target_picks = min(3, len(known))
    clean_picks = []
    picked_ids = set()
    for row in raw_picks:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or row.get("id") or "")
        if iid not in known or iid in picked_ids:
            continue
        reason = _clean(row.get("reason"), 120)
        if not reason:
            continue
        if not _numbers_supported(reason, _digest_item_text(known[iid])):
            raise ValueError("精选理由中的数字未在被引用条目中出现")
        picked_ids.add(iid)
        clean_picks.append({"item_id": iid, "reason": reason})
        if len(clean_picks) >= target_picks:
            break
    if len(clean_picks) < target_picks:
        raise ValueError(f"有效精选不足 {target_picks} 篇")
    sources = {_clean(known[p["item_id"]].get("source_name"), 80) for p in clean_picks}
    cats = {_clean(known[p["item_id"]].get("category"), 80) for p in clean_picks}
    all_sources = {_clean(x.get("source_name"), 80) for x in known.values()} - {""}
    all_cats = {_clean(x.get("category"), 80) for x in known.values()} - {""}
    if len(all_sources) >= len(clean_picks) and len(sources) < len(clean_picks):
        raise ValueError("精选解读必须来自不同信源")
    if len(all_cats) >= len(clean_picks) and len(cats) < len(clean_picks):
        raise ValueError("精选解读必须覆盖不同主题")

    # 服务端补全精选视图与备选（同主题、不同信源优先；用于“换一篇”原地轮换）。
    primary_ids = {p["item_id"] for p in clean_picks}
    used_alts = set()
    enriched_picks = []
    for pick in clean_picks:
        primary = known[pick["item_id"]]
        p_view = _digest_item_view(primary)
        p_view["reason"] = pick["reason"]
        p_source = p_view["source"]
        p_cat = p_view["category"]
        same_cat, other_cat = [], []
        for item in items:
            iid = str(item.get("item_id") or "")
            if not iid or iid in primary_ids or iid in used_alts:
                continue
            source = _clean(item.get("source_name"), 80)
            if source and p_source and source == p_source:
                continue
            view = _digest_item_view(item)
            if view["category"] == p_cat:
                same_cat.append(view)
            else:
                other_cat.append(view)
        alternates = []
        for view in same_cat + other_cat:
            iid = view["item_id"]
            if iid in used_alts or iid in primary_ids:
                continue
            alternates.append(view)
            used_alts.add(iid)
            if len(alternates) >= 3:
                break
        p_view["alternates"] = alternates
        enriched_picks.append(p_view)

    # ── events：10 条（候选不足时取实际数量），可多条 item_ids 合并同事件 ──
    target_events = min(10, len(known))
    clean_events = []
    seen_event_sets = set()
    for row in raw_events:
        if not isinstance(row, dict):
            continue
        title = _clean(row.get("title"), 48)
        text = _clean(row.get("text"), 160)
        raw_ids = row.get("item_ids") or row.get("ids") or []
        if not isinstance(raw_ids, list):
            raw_ids = [raw_ids]
        ids = []
        for value in raw_ids:
            iid = str(value)
            if iid in known and iid not in ids:
                ids.append(iid)
        ids = ids[:4]
        if not title or not text or not ids:
            continue
        key = frozenset(ids)
        if key in seen_event_sets:
            continue
        source = " ".join(_digest_item_text(known[i]) for i in ids)
        if not _numbers_supported(title + " " + text, source):
            raise ValueError("事件速览中的数字未在被引用条目中出现")
        seen_event_sets.add(key)
        clean_events.append({
            "title": title, "text": text, "item_ids": ids,
            "refs": [_digest_item_view(known[i]) for i in ids[:3]],
        })
        if len(clean_events) >= target_events:
            break
    if len(clean_events) < target_events:
        raise ValueError(f"有效事件不足 {target_events} 条")

    bullets = [{"text": e["text"], "item_ids": e["item_ids"][:3]}
               for e in clean_events]
    return {"version": 2, "headline": headline, "picks": enriched_picks,
            "events": clean_events, "bullets": bullets,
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
