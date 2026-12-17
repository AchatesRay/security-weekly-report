"""六项 AI 任务：摘要重写、日报综述、二审、分类复核、正文质检、同事件去重。

设计约束：
- 任何一项失败都只记录错误，不向管道抛异常；
- 任务只有 on/off 两态；影子模式已取消，on 即按分级规则生效或给建议；
- 二审、分类、质检、去重意见只写后台字段，不直接改收录结论/分类；
- 去重是唯一例外：``on`` 且置信度 ≥ 阈值时才合并，且保留合并记录。
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

from ..utils import (AI_DIR, CONFIG_DIR, DATA_DIR, SETTINGS_PATH,
                     STATE_DIR, atomic_write, parse_datetime_utc)
from ..utils.fingerprint import fingerprint_text, hamming64, simhash64
from . import audit
from .budget import BudgetLedger
from .client import AIError, chat_json
from .config import TASK_LABELS, effective_mode, load_ai_config
from .prompts import get_prompt_version
from .schemas import (validate_categories, validate_dedup, validate_digest,
                      validate_quality, validate_review, validate_summary)
from .status import write_status

CLASSIFIED_ITEMS_PATH = DATA_DIR / "classified_items.json"
ROLLING_ITEMS_PATH = STATE_DIR / "rolling_items.json"
CATEGORIES_PATH = CONFIG_DIR / "categories.json"
DEDUP_HOURS = 72
MIN_BODY_CHARS = 200


def _load_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return fallback


def _categories() -> list[str]:
    data = _load_json(CATEGORIES_PATH, {})
    rows = data.get("categories") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    return [str(x.get("name")) for x in rows if isinstance(x, dict) and x.get("name")]


def _hidden_categories() -> set[str]:
    """报告页不展示的分类（如 ⑦ 产业与商业动态）。

    AI 把条目改到隐藏分类等于让它从报告消失，风险高于“改版面分组”，
    因此分类复核不许把条目移入这些分类。
    """
    data = _load_json(CATEGORIES_PATH, {})
    rows = data.get("categories") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return set()
    return {str(x.get("name")) for x in rows
            if isinstance(x, dict) and x.get("name")
            and x.get("report_visible") is False}


def _rolling_first_seen() -> dict[str, str]:
    data = _load_json(ROLLING_ITEMS_PATH, {})
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return {}
    return {str(x.get("item_id")): str(x.get("first_seen") or "")
            for x in rows if isinstance(x, dict) and x.get("item_id")}


def _rolling_ids() -> set[str]:
    return set(_rolling_first_seen())


def _is_new_today(item: dict, rolling: dict[str, str]) -> bool:
    iid = str(item.get("item_id") or "")
    seen = rolling.get(iid)
    if seen is None:
        return True
    return seen[:10] == datetime.now().strftime("%Y-%m-%d")


def _truncate(text: str, limit: int) -> str:
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    head = int(limit * 0.65)
    tail = limit - head - 8
    return text[:head].rstrip() + "\n……\n" + text[-max(0, tail):].lstrip()


def _body_text(item: dict) -> str:
    """与 llm_processor 的源文本选择保持一致。"""
    summary = item.get("summary") or ""
    if item.get("original_summary"):
        return summary
    body = item.get("full_body") or ""
    if body and len(body) > len(summary) * 2:
        return body
    return summary


def _html_text(value: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", str(value or ""))
    text = re.sub(r"(?s)<[^>]+>", "\n", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _summary_limits(category: str) -> tuple[int, int]:
    cfg = _load_json(SETTINGS_PATH, {}).get("summary", {})
    if not isinstance(cfg, dict):
        cfg = {}
    base_max = int(cfg.get("max_chars") or 500)
    short_max = int(cfg.get("short_max_chars") or 300)
    short_cats = cfg.get("short_categories") or []
    max_chars = short_max if category in short_cats else base_max
    return int(cfg.get("min_chars") or 80), max_chars


def _summary_target(item: dict, cfg: dict | None = None) -> tuple[int, int]:
    """AI 摘要目标长度：比抽取式短一些，政策/产业类更短。

    上限与抽取式摘要对齐：120–500 字（政策/产业类 100–400）。
    2026-12-17 实测 DeepSeek 输出普遍比提示词目标长 20–35%，280 字上限
    把 43/53 条合法摘要判成失败；放宽后仍有 348/360/383/465 字被误杀，
    故普通类直接对齐 500 字上限，政策/产业类保留 400 字上限。
    """
    thresholds = (cfg or {}).get("thresholds") or {}
    min_chars = int(thresholds.get("summary_min_chars") or 120)
    max_chars = int(thresholds.get("summary_max_chars") or 500)
    _, configured = _summary_limits(item.get("category", ""))
    if configured <= 300:
        return 100, min(max_chars, 400)
    return min_chars, max_chars


def _error_row(item: dict, task: str, exc: Exception) -> dict:
    return {"id": item.get("item_id", ""), "task": task,
            "error": f"{type(exc).__name__}: {exc}"[:240]}


def _parallel(items: list[dict], fn, workers: int) -> tuple[list[dict], list[dict]]:
    results, errors = [], []
    if not items:
        return results, errors
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        futures = {pool.submit(fn, item): item for item in items}
        for future in as_completed(futures):
            item = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 — 单条失败不影响其他条
                errors.append(_error_row(item, "unknown", exc))
    return results, errors


# ────────────────────────────── 摘要重写 ──────────────────────────────

def _summary_one(item: dict, cfg: dict) -> dict:
    source = _body_text(item)
    if len(source) < 300:
        raise ValueError("正文不足 300 字")
    min_chars, max_chars = _summary_target(item, cfg)
    payload = {
        "title": item.get("title", ""),
        "source": item.get("source_name", ""),
        "category": item.get("category", ""),
        "original_summary": _truncate(item.get("ai_summary") or item.get("summary"), 500),
        "article": _truncate(source, int(cfg.get("max_input_chars", 8000))),
        "target_chars": [min_chars, max_chars],
    }
    result = chat_json("summary", payload, max_tokens=600,
                       config=cfg, item_ids=[item.get("item_id", "")])
    if result is None:
        raise AIError("任务关闭或预算不足")
    checked = validate_summary(result, source, min_chars, max_chars)
    checked["prompt_version"] = get_prompt_version("summary")
    return checked


def rewrite_summaries(items: list[dict], cfg: dict | None = None,
                      max_items: int = 60) -> dict:
    """只改当天新增 + 待复核，窗口内旧条目不动。"""
    cfg = cfg or load_ai_config()
    mode = effective_mode(cfg, "summary")
    stats = {"task": "summary", "mode": mode, "candidates": 0,
             "called": 0, "applied": 0, "failed": 0, "errors": []}
    if not cfg.get("enabled") or mode == "off" or not cfg.get("api_key"):
        return stats

    rolling = _rolling_first_seen()
    candidates = []
    for item in items:
        if item.get("filter_decision") not in ("accepted", "review"):
            continue
        if (item.get("filter_decision") != "review"
                and not _is_new_today(item, rolling)):
            continue
        if len(_body_text(item)) < 300:
            continue
        candidates.append(item)
    candidates = candidates[:max_items]
    stats["candidates"] = len(candidates)

    def _work(item):
        result = _summary_one(item, cfg)
        return {"item": item, "result": result}

    results, errors = _parallel(candidates, _work, int(cfg.get("concurrency", 6)))
    stats["called"] = len(candidates)
    stats["failed"] = len(errors)
    stats["errors"] = errors[:10]
    for row in results:
        item, checked = row["item"], row["result"]
        item["ai_summary_extractive"] = item.get("ai_summary") or ""
        item["ai_summary"] = checked["summary"]
        item["ai_summary_kind"] = "ai_rewrite"
        item["ai_summary_evidence"] = checked["evidence"]
        item["ai_summary_confidence"] = checked["confidence"]
        stats["applied"] += 1
    write_status({"summary": stats})
    return stats


# ────────────────────────────── 日报综述 ──────────────────────────────

def build_digest(items: list[dict], edition: str,
                 cfg: dict | None = None,
                 stats_out: dict | None = None) -> dict | None:
    cfg = cfg or load_ai_config()
    mode = effective_mode(cfg, "digest")
    stats = {"task": "digest", "mode": mode, "called": 0,
             "applied": 0, "failed": 0, "errors": []}

    def _done(result: dict | None) -> dict | None:
        if stats_out is not None:
            stats_out.update(stats)
        return result

    if not cfg.get("enabled") or mode == "off" or not cfg.get("api_key"):
        return _done(None)

    accepted = [x for x in items if x.get("filter_decision") == "accepted"
                and x.get("item_id")]
    if not accepted:
        return _done(None)
    payload = {
        "edition": edition,
        "items": [
            {"id": x.get("item_id", ""), "title": x.get("title", ""),
             "category": x.get("category", ""),
             "source": x.get("source_name", ""),
             "summary": _truncate(x.get("ai_summary") or x.get("summary"), 160)}
            for x in accepted[:300]
        ],
    }
    stats["called"] = 1
    try:
        raw = chat_json("digest", payload, max_tokens=1200, config=cfg,
                        item_ids=[x.get("item_id", "") for x in accepted[:5]])
        if raw is None:
            raise AIError("任务关闭或预算不足")
        digest = validate_digest(raw, accepted)
        digest["generated_at"] = datetime.now().isoformat(timespec="seconds")
        digest["mode"] = mode
        atomic_write(AI_DIR / f"digest_{edition}.json", digest)
        stats["applied"] = 1
        write_status({"digest": stats})
        return _done(digest)
    except Exception as exc:  # noqa: BLE001 — 综述失败整块隐藏
        stats["failed"] = 1
        stats["errors"] = [f"{type(exc).__name__}: {exc}"[:240]]
        write_status({"digest": stats})
        return _done(None)


# ────────────────────────────── 灰区二审 ──────────────────────────────

def _review_one(item: dict, cfg: dict) -> dict:
    source = _body_text(item) or item.get("summary") or ""
    payload = {
        "title": item.get("title", ""),
        "source": item.get("source_name", ""),
        "category": item.get("category", ""),
        "score": item.get("confidence_score", 0),
        "decision": item.get("filter_decision", ""),
        "score_breakdown": item.get("score_breakdown", {}),
        "article": _truncate(source, int(cfg.get("max_input_chars", 8000))),
    }
    result = chat_json("review", payload, max_tokens=400,
                       config=cfg, item_ids=[item.get("item_id", "")])
    if result is None:
        raise AIError("任务关闭或预算不足")
    checked = validate_review(result, source)
    checked["prompt_version"] = get_prompt_version("review")
    return checked


def run_reviews(items: list[dict], cfg: dict) -> dict:
    mode = effective_mode(cfg, "review")
    thresholds = cfg.get("thresholds") or {}
    low = float(thresholds.get("review_min", 50))
    high = float(thresholds.get("review_max", 85))
    candidates = [
        x for x in items
        if x.get("filter_decision") in ("accepted", "review")
        and (x.get("filter_decision") == "review"
             or low <= float(x.get("confidence_score") or 0) <= high)
    ][:80]
    stats = {"task": "review", "mode": mode, "candidates": len(candidates),
             "called": 0, "applied": 0, "failed": 0, "errors": []}
    if mode == "off" or not candidates:
        return stats

    def _work(item):
        return {"item": item, "result": _review_one(item, cfg)}

    results, errors = _parallel(candidates, _work, int(cfg.get("concurrency", 6)))
    stats["called"] = len(candidates)
    stats["failed"] = len(errors)
    stats["errors"] = errors[:10]
    for row in results:
        item = row["item"]
        checked = row["result"]
        checked["mode"] = mode
        item["ai_review"] = checked
        stats["applied"] += 1
    return stats


# ────────────────────────────── 分类复核 ──────────────────────────────

def _category_batch(batch: list[dict], cfg: dict, allowed: list[str]) -> list[dict]:
    payload = {
        "categories": allowed,
        "items": [
            {"id": x.get("item_id", ""), "title": x.get("title", ""),
             "summary": _truncate(x.get("ai_summary") or x.get("summary"), 260),
             "current": x.get("category", "")}
            for x in batch
        ],
    }
    raw = chat_json("category", payload, max_tokens=900, config=cfg,
                    item_ids=[x.get("item_id", "") for x in batch])
    if raw is None:
        raise AIError("任务关闭或预算不足")
    return validate_categories(raw, set(allowed),
                               {x.get("item_id", "") for x in batch})


def run_categories(items: list[dict], cfg: dict) -> dict:
    mode = effective_mode(cfg, "category")
    allowed = _categories()
    candidates = [x for x in items if x.get("filter_decision") in ("accepted", "review")
                  and x.get("item_id")][:250]
    thresholds = cfg.get("thresholds") or {}
    min_conf = float(thresholds.get("category_min_confidence", 0.75))
    hidden = _hidden_categories()
    stats = {"task": "category", "mode": mode, "candidates": len(candidates),
             "called": 0, "applied": 0, "changed": 0,
             "failed": 0, "errors": []}
    if mode == "off" or not allowed or not candidates:
        return stats
    batches = [candidates[i:i + 20] for i in range(0, len(candidates), 20)]
    stats["called"] = len(batches)
    failed = 0
    for batch in batches:
        try:
            rows = _category_batch(batch, cfg, allowed)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            stats["errors"].append(_error_row(batch[0], "category", exc))
            continue
        by_id = {x.get("item_id"): x for x in batch}
        for row in rows:
            item = by_id.get(row["id"])
            if not item:
                continue
            current = item.get("category")
            suggested = row["category"]
            confident = float(row["confidence"] or 0) >= min_conf
            blocked = "hidden_category" if suggested in hidden else ""
            applied = bool(confident and suggested and suggested != current
                           and not blocked)
            item["ai_category"] = {
                "category": suggested, "confidence": row["confidence"],
                "reason": row["reason"], "mode": mode,
                "agrees": suggested == current,
                "applied": applied, "threshold": min_conf,
                "blocked_reason": blocked,
                "prompt_version": get_prompt_version("category"),
            }
            if applied:
                if "category_before_ai" not in item:
                    item["category_before_ai"] = current
                item["category"] = suggested
                stats["changed"] += 1
            stats["applied"] += 1
    stats["failed"] = failed
    return stats


# ────────────────────────────── 正文质检 ──────────────────────────────

def _quality_one(item: dict, cfg: dict) -> dict:
    text = _html_text(item.get("content_html") or "") or _body_text(item)
    if len(text) < 500:
        raise ValueError("正文不足 500 字")
    payload = {
        "title": item.get("title", ""),
        "source": item.get("source_name", ""),
        "article": _truncate(text, int(cfg.get("max_input_chars", 8000))),
    }
    raw = chat_json("quality", payload, max_tokens=500,
                    config=cfg, item_ids=[item.get("item_id", "")])
    if raw is None:
        raise AIError("任务关闭或预算不足")
    checked = validate_quality(raw)
    checked["prompt_version"] = get_prompt_version("quality")
    return checked


def run_quality(items: list[dict], cfg: dict) -> dict:
    mode = effective_mode(cfg, "quality")
    rolling = _rolling_first_seen()
    candidates = [
        x for x in items
        if x.get("filter_decision") in ("accepted", "review")
        and (x.get("filter_decision") == "review"
             or _is_new_today(x, rolling))
        and len(_html_text(x.get("content_html") or "") or _body_text(x)) >= 500
    ][:30]
    stats = {"task": "quality", "mode": mode, "candidates": len(candidates),
             "called": 0, "applied": 0, "failed": 0, "errors": []}
    if mode == "off" or not candidates:
        return stats

    def _work(item):
        return {"item": item, "result": _quality_one(item, cfg)}

    results, errors = _parallel(candidates, _work, int(cfg.get("concurrency", 6)))
    stats["called"] = len(candidates)
    stats["failed"] = len(errors)
    stats["errors"] = errors[:10]
    for row in results:
        checked = row["result"]
        checked["mode"] = mode
        row["item"]["content_quality"] = checked
        stats["applied"] += 1
    return stats


# ────────────────────────────── 同事件去重 ──────────────────────────────

def _dedup_pairs(items: list[dict], max_pairs: int) -> list[tuple[dict, dict, int]]:
    rows = []
    for item in items:
        text = fingerprint_text(item)
        if len(text) < MIN_BODY_CHARS:
            continue
        dt = parse_datetime_utc(item.get("published_date", ""))
        rows.append((item, simhash64(text), dt))
    pairs = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            a, fa, ta = rows[i]
            b, fb, tb = rows[j]
            distance = hamming64(fa, fb)
            if not 4 <= distance <= 8:
                continue
            if ta and tb and abs((ta - tb).total_seconds()) > DEDUP_HOURS * 3600:
                continue
            pairs.append((a, b, distance))
    pairs.sort(key=lambda x: x[2])
    return pairs[:max_pairs]


def _dedup_one(pair, cfg: dict) -> dict:
    a, b, distance = pair
    payload = {
        "a": {"id": a.get("item_id", ""), "title": a.get("title", ""),
              "source": a.get("source_name", ""),
              "summary": _truncate(a.get("ai_summary") or a.get("summary"), 400),
              "body": _truncate(_body_text(a), 800)},
        "b": {"id": b.get("item_id", ""), "title": b.get("title", ""),
              "source": b.get("source_name", ""),
              "summary": _truncate(b.get("ai_summary") or b.get("summary"), 400),
              "body": _truncate(_body_text(b), 800)},
        "simhash_distance": distance,
    }
    raw = chat_json("dedup", payload, max_tokens=240, config=cfg,
                    item_ids=[a.get("item_id", ""), b.get("item_id", "")])
    if raw is None:
        raise AIError("任务关闭或预算不足")
    checked = validate_dedup(raw)
    checked["prompt_version"] = get_prompt_version("dedup")
    checked["distance"] = distance
    return checked


def _merge_cluster(members: list[dict]) -> dict:
    tier_rank = {"S": 4, "A": 3, "B": 2, "C": 1, "": 0}

    def key(item):
        dt = parse_datetime_utc(item.get("published_date", ""))
        return (tier_rank.get(str(item.get("authority_tier") or "").upper(), 0),
                len(_body_text(item)),
                -dt.timestamp() if dt else float("-inf"))
    rep = max(members, key=key)
    sources, urls = [], []
    for member in members:
        name, url = member.get("source_name", ""), member.get("url", "")
        if name and name not in sources:
            sources.append(name)
        if url and url not in urls:
            urls.append(url)
    merged = rep.setdefault("merged_sources", [])
    for name in sources:
        if name not in merged:
            merged.append(name)
    if len(members) > 1:
        rep["duplicate_count"] = int(rep.get("duplicate_count", 0)) + len(members) - 1
        rep["duplicate_urls"] = urls
        rep["cluster_sources"] = sources
    return rep


def run_dedup(items: list[dict], cfg: dict) -> dict:
    mode = effective_mode(cfg, "dedup")
    thresholds = cfg.get("thresholds") or {}
    max_pairs = int(thresholds.get("dedup_max_pairs", 150))
    threshold = float(thresholds.get("dedup_auto_merge", 0.9))
    pairs = _dedup_pairs(items, max_pairs)
    stats = {"task": "dedup", "mode": mode, "candidates": len(pairs),
             "called": 0, "applied": 0, "merged": 0,
             "failed": 0, "errors": []}
    if mode == "off" or not pairs:
        return stats

    def _work(pair):
        return {"pair": pair, "result": _dedup_one(pair, cfg)}

    results, errors = _parallel(pairs, _work, int(cfg.get("concurrency", 6)))
    stats["called"] = len(pairs)
    stats["failed"] = len(errors)
    stats["errors"] = errors[:10]

    high_pairs = []
    for row in results:
        a, b, _ = row["pair"]
        checked = row["result"]
        event = {"other_id": b.get("item_id"), "same_event": checked["same_event"],
                 "confidence": checked["confidence"], "reason": checked["reason"],
                 "mode": mode, "prompt_version": get_prompt_version("dedup")}
        a.setdefault("dedup_ai", []).append(event)
        b.setdefault("dedup_ai", []).append({
            **event, "other_id": a.get("item_id")})
        stats["applied"] += 1
        if checked["same_event"] and checked["confidence"] >= threshold:
            high_pairs.append((a, b))

    if mode != "on" or not high_pairs:
        return stats

    # 并查集：把高置信对聚成簇，每簇保留一个代表条目。
    by_id = {str(x.get("item_id")): x for x in items}
    parent = {iid: iid for iid in by_id}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    for a, b in high_pairs:
        ia, ib = str(a.get("item_id")), str(b.get("item_id"))
        if ia in parent and ib in parent:
            union(ia, ib)
    clusters: dict[str, list[dict]] = {}
    for iid in parent:
        clusters.setdefault(find(iid), []).append(by_id[iid])
    remove = set()
    for members in clusters.values():
        if len(members) < 2:
            continue
        rep = _merge_cluster(members)
        for member in members:
            if member is not rep:
                remove.add(str(member.get("item_id")))
                member["merged_into"] = rep.get("item_id")
        rep["ai_merged"] = True
    if remove:
        items[:] = [x for x in items if str(x.get("item_id")) not in remove]
        stats["merged"] = len(remove)
    return stats


# ────────────────────────────── 总入口 ──────────────────────────────

def run_sidecar(items: list[dict], cfg: dict | None = None) -> dict:
    """执行判断层四项任务，写回 classified_items.json。失败不抛异常。"""
    cfg = cfg or load_ai_config()
    if not cfg.get("enabled"):
        return {"enabled": False, "skipped": "ai_disabled"}
    if not cfg.get("api_key"):
        write_status({"sidecar": {"enabled": True, "skipped": "key_missing"}})
        return {"enabled": True, "skipped": "key_missing"}
    modes = {name: effective_mode(cfg, name)
             for name in ("review", "category", "quality", "dedup")}
    if all(mode == "off" for mode in modes.values()):
        return {"enabled": True, "skipped": "all_tasks_off"}

    stats = {"enabled": True, "modes": modes, "started_at":
             datetime.now().isoformat(timespec="seconds"), "tasks": {}}
    for name, fn in (("review", run_reviews), ("category", run_categories),
                     ("quality", run_quality), ("dedup", run_dedup)):
        try:
            stats["tasks"][name] = fn(items, cfg)
        except Exception as exc:  # noqa: BLE001 — 单项失败不影响其他项
            stats["tasks"][name] = {"task": name, "failed": 1,
                                    "errors": [f"{type(exc).__name__}: {exc}"[:240]]}
            audit.append({"event": "task_error", "task": name,
                          "error": f"{type(exc).__name__}: {exc}"})
    try:
        atomic_write(CLASSIFIED_ITEMS_PATH, items, indent=2)
    except Exception as exc:  # noqa: BLE001
        stats["write_error"] = f"{type(exc).__name__}: {exc}"
    stats["finished_at"] = datetime.now().isoformat(timespec="seconds")
    write_status({"sidecar": stats})
    return stats
