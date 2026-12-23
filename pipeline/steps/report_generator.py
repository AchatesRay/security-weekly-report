"""报告生成：Jinja2 渲染单份响应式 HTML 日报（桌面/移动共用）。"""

import hashlib
import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

from .image_localizer import localize_items, prune_assets
from ..utils import (CATEGORIES_PATH, DATA_DIR, REPORTS_DIR, SETTINGS_PATH,
                     SOURCES_PATH, TEMPLATES_DIR, atomic_write,
                     atomic_write_text, precompress)
from ..utils.html_sanitize import sanitize_fragment
from ..utils.rolling_store import update_store
from ..utils.textnorm import item_id

CLASSIFIED_ITEMS_PATH = DATA_DIR / "classified_items.json"
TRANSLATED_ITEMS_PATH = DATA_DIR / "translated_items.json"
ENHANCED_ITEMS_PATH = DATA_DIR / "enhanced_items.json"
LATEST_REPORT = REPORTS_DIR / "Security_Reports.html"
PARSED_ITEMS_PATH_FALLBACK = DATA_DIR / "parsed_items.json"
UNCLASSIFIED = "未分类"
DEFAULT_WINDOW_DAYS = 14
DEFAULT_WINDOW_MAX_PER_SOURCE = 8
DEFAULT_MAX_TOTAL_ITEMS = 120
DEFAULT_FRESH_QUOTA = 24
DEFAULT_FRESH_HOURS = 48
DEFAULT_CATEGORIES = [
    {"name": "① AI/LLM 安全", "prefix": "①", "short": "AI 安全", "color": "#0a84ff", "report_visible": True},
    {"name": "② 威胁情报与攻防对抗", "prefix": "②", "short": "威胁情报", "color": "#ff453a", "report_visible": True},
    {"name": "③ 漏洞态势与供应链安全", "prefix": "③", "short": "漏洞与供应链", "color": "#ff9f0a", "report_visible": True},
    {"name": "④ 政策法规与标准框架", "prefix": "④", "short": "政策与标准", "color": "#30d158", "report_visible": True},
    {"name": "⑤ 产业动态与技术趋势", "prefix": "⑤", "short": "产业趋势", "color": "#bf5af2", "report_visible": True},
    {"name": "⑥ 数据安全与隐私保护", "prefix": "⑥", "short": "数据安全", "color": "#64d2ff", "report_visible": True},
    {"name": "⑦ 产业与商业动态", "prefix": "⑦", "short": "产业与商业", "color": "#ffd60a", "report_visible": False},
    {"name": UNCLASSIFIED, "prefix": "", "short": "未分类", "color": "#8e8e93", "report_visible": True},
]


def _json_for_script(obj) -> Markup:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    text = (text.replace("</", "<\\/").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))
    return Markup(text)


def _load_categories() -> list[dict]:
    try:
        with open(CATEGORIES_PATH, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("categories") if isinstance(data, dict) else data
        if isinstance(rows, list) and rows:
            out = [r for r in rows if isinstance(r, dict) and r.get("name")]
            if out:
                return out
    except Exception:
        pass
    return [dict(r) for r in DEFAULT_CATEGORIES]


CATEGORY_DEFS = _load_categories()
HIDDEN_REPORT_CATEGORIES = {
    c["name"] for c in CATEGORY_DEFS if not c.get("report_visible", True)}


def _category_order() -> list[str]:
    order = [c["name"] for c in CATEGORY_DEFS
             if c.get("report_visible", True)
             and c["name"] not in HIDDEN_REPORT_CATEGORIES]
    if UNCLASSIFIED not in order:
        order.append(UNCLASSIFIED)
    return order


def get_edition(dt: datetime | None = None) -> str:
    return (dt or datetime.now()).strftime("%Y-%m-%d")


def _load_reader_profile() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f).get("reader_profile", {}) or {}
    except Exception:
        return {}


def _load_report_config() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f).get("report", {}) or {}
    except Exception:
        return {}


def _load_quality() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f).get("quality", {}) or {}
    except Exception:
        return {}


def _rank_key(it: dict) -> float:
    for key in ("raw_score", "relevance_score", "confidence_score"):
        v = it.get(key)
        if v is None:
            continue
        try:
            return float(v)
        except (TypeError, ValueError):
            continue
    return 0.0


def _parse_day(value) -> datetime | None:
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d")
    except ValueError:
        return None


def _display_order(items: list[dict]) -> list[dict]:
    """列表展示顺序：按发布时间倒序；同日按相关性分降序，无日期垫底。"""
    def key(it: dict):
        day = _parse_day(it.get("published_date")) or _parse_day(it.get("first_seen"))
        return (day is not None, day or datetime.min, _rank_key(it))
    return sorted(items, key=key, reverse=True)


def _is_fresh(item: dict, cutoff: datetime) -> bool:
    day = (_parse_day(item.get("published_date"))
           or _parse_day(item.get("first_seen")))
    return day is not None and day.date() >= cutoff.date()


def _cfg_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fresh_options() -> dict:
    rolling = (_load_report_config().get("rolling", {}) or {})
    try:
        quota = max(0, int(rolling.get("fresh_quota", DEFAULT_FRESH_QUOTA)))
    except (TypeError, ValueError):
        quota = DEFAULT_FRESH_QUOTA
    try:
        hours = max(1, int(rolling.get("fresh_hours", DEFAULT_FRESH_HOURS)))
    except (TypeError, ValueError):
        hours = DEFAULT_FRESH_HOURS
    return {"fresh_quota": quota, "fresh_hours": hours,
            "fresh_first": bool(rolling.get("fresh_first", True))}


def _pick_with_quotas(items: list[dict], max_total: int = 120,
                      max_per_source: int = 8,
                      max_series_per_source: int = 1,
                      fresh_quota: int = 0,
                      fresh_hours: int = DEFAULT_FRESH_HOURS,
                      fresh_first: bool = True,
                      now: datetime | None = None) -> list[dict]:
    ranked = sorted(items, key=_rank_key, reverse=True)
    counts: Counter = Counter()
    series_counts: Counter = Counter()

    def take(item: dict) -> bool:
        src = item.get("source_name") or ""
        if max_per_source > 0 and counts[src] >= max_per_source:
            return False
        if item.get("series_hit") and max_series_per_source > 0:
            if series_counts[src] >= max_series_per_source:
                return False
        counts[src] += 1
        if item.get("series_hit"):
            series_counts[src] += 1
        return True

    fresh = []
    if fresh_quota > 0:
        cutoff = (now or datetime.now()) - timedelta(hours=max(1, int(fresh_hours)))
        for item in ranked:
            if len(fresh) >= fresh_quota:
                break
            if _is_fresh(item, cutoff) and take(item):
                fresh.append(item)
    chosen = {id(x) for x in fresh}
    rest = []
    max_total = int(max_total)
    for item in ranked:
        if max_total > 0 and len(fresh) + len(rest) >= max_total:
            break
        if id(item) in chosen:
            continue
        if take(item):
            rest.append(item)
    ordered = (fresh + rest if fresh_first
               else sorted(fresh + rest, key=_rank_key, reverse=True))
    if max_total <= 0:
        return ordered
    return ordered[:max(1, max_total)]


def select_display_items(items: list[dict]) -> tuple[list[dict], list[dict]]:
    profile = _load_reader_profile()
    quotas = _load_quality().get("quotas", {}) or {}
    max_per_source = _cfg_int(quotas.get("max_per_source"), 3)
    max_total = _cfg_int(profile.get("max_total_items"), DEFAULT_MAX_TOTAL_ITEMS)
    rolling = _load_report_config().get("rolling", {}) or {}
    max_series = _cfg_int(rolling.get("max_per_series"), 1)
    accepted_all = [i for i in items if i.get("filter_decision") != "review"]
    accepted_items = _pick_with_quotas(
        accepted_all, max_total=max_total, max_per_source=max_per_source,
        max_series_per_source=max_series, **_fresh_options())
    review_items = sorted(
        (i for i in items if i.get("filter_decision") == "review"),
        key=lambda i: (1 if i.get("focus_reason") else 0, _rank_key(i)),
        reverse=True)
    return accepted_items, review_items


def layout_window(items: list[dict], max_total: int = 120,
                  max_per_source: int = 8,
                  max_series_per_source: int = 1,
                  fresh_quota: int = 0,
                  fresh_hours: int = DEFAULT_FRESH_HOURS,
                  fresh_first: bool = True) -> list[dict]:
    return _pick_with_quotas(
        items, max_total=max_total, max_per_source=max_per_source,
        max_series_per_source=max_series_per_source,
        fresh_quota=fresh_quota, fresh_hours=fresh_hours,
        fresh_first=fresh_first)


def group_by_category(items: list[dict]) -> dict:
    groups = {cat: [] for cat in _category_order()}
    for item in items:
        cat = item.get("category", UNCLASSIFIED)
        if cat in HIDDEN_REPORT_CATEGORIES:
            continue
        if cat not in groups:
            cat = UNCLASSIFIED
        groups[cat].append(item)
    return {k: v for k, v in groups.items() if v}


def _source_color(source_name: str) -> int:
    return int(hashlib.md5(source_name.encode()).hexdigest()[:6], 16) % 360


def _strip_summary_prefix(body: str, summary: str,
                          min_overlap: int = 60) -> str:
    if not body or not summary:
        return body
    key = re.sub(r"\s+", "", summary).rstrip("….。！？!?")
    if len(key) < min_overlap:
        return body
    i = cut = 0
    for idx, ch in enumerate(body):
        if ch.isspace():
            continue
        if i < len(key) and ch == key[i]:
            i += 1
            cut = idx + 1
            if i == len(key):
                break
        else:
            return body
    if i < len(key):
        return body
    rest = body[cut:].lstrip()
    return rest if len(rest) >= min_overlap else ""


def _strip_html_summary_prefix(html_text: str, summary: str,
                               min_overlap: int = 60) -> str:
    if not html_text or not summary:
        return html_text
    key = re.sub(r"\s+", "", summary).rstrip("….。！？!?")
    if len(key) < min_overlap:
        return html_text
    try:
        soup = BeautifulSoup(html_text, "html.parser")
    except Exception:
        return html_text
    first = soup.find(["p", "h1", "h2", "h3", "h4", "h5", "h6",
                       "blockquote", "li"])
    if first is None:
        return html_text
    text = re.sub(r"\s+", "", first.get_text())
    if not text:
        return html_text
    head = key[:min(len(key), 120)]
    if text.startswith(head[:40]) or head.startswith(text[:40]):
        first.decompose()
        rest = str(soup).strip()
        visible = re.sub(r"<[^>]+>", "", rest).strip()
        return rest if len(visible) >= min_overlap else ""
    return html_text


def _materialize_content_html(items: list[dict]) -> int:
    done = 0
    for item in items:
        raw = item.pop("content_html_raw", "")
        if raw and not item.get("content_html"):
            cleaned = sanitize_fragment(raw, item.get("url", ""))
            if cleaned:
                item["content_html"] = cleaned
                done += 1
    return done


def build_json_items(items: list[dict]) -> list[dict]:
    result = []
    for item in items:
        item.pop("content_html_raw", None)
        summary_zh = item.get("summary_zh") or ""
        summary_orig = item.get("summary", "") or ""
        if summary_zh and (item.get("summary_translated")
                           or len(summary_zh) >= len(summary_orig) * 0.5):
            summary = summary_zh
        else:
            summary = summary_orig
        ai_summary = item.get("ai_summary_zh") or item.get("ai_summary") or ""
        full_body = item.get("full_body") or ""
        content_html = item.get("content_html") or ""
        if ai_summary:
            full_body = _strip_summary_prefix(full_body, ai_summary)
            summary = _strip_summary_prefix(summary, ai_summary)
            content_html = _strip_html_summary_prefix(content_html, ai_summary)
        # 待复核条目允许公开一条精简的 AI 审核建议（报告页展示，带免责标识）；
        # 完整 evidence/risk 仍只留在 classified_items.json 与后台。
        review_public = None
        if item.get("filter_decision") == "review":
            raw_review = item.get("ai_review")
            if isinstance(raw_review, dict):
                verdict = str(raw_review.get("verdict") or "")
                if verdict in ("include", "exclude", "uncertain"):
                    try:
                        confidence = float(raw_review.get("confidence") or 0)
                    except (TypeError, ValueError):
                        confidence = 0.0
                    review_public = {
                        "verdict": verdict,
                        "reason": str(raw_review.get("reason") or "")[:160],
                        "confidence": round(
                            max(0.0, min(1.0, confidence)), 2),
                    }
        result.append({
            "item_id": (item.get("item_id")
                        or item_id(item.get("url", ""))),
            "title": item.get("title_zh") or item.get("title", ""),
            "summary": summary, "ai_summary": ai_summary,
            "ai_summary_kind": (item.get("ai_summary_kind")
                                or ("extractive" if ai_summary else "empty")),
            "url": item.get("url", ""),
            "source_name": item.get("source_name", ""),
            "published_date": (item.get("published_date") or "")[:10],
            "content_type": item.get("content_type") or "",
            "source_type": item.get("source_type") or "",
            "category": item.get("category", UNCLASSIFIED),
            "merged_sources": item.get("merged_sources") or [],
            "duplicate_count": item.get("duplicate_count", 0),
            "duplicate_urls": item.get("duplicate_urls") or [],
            "cluster_sources": item.get("cluster_sources") or [],
            "fulltext_fetched": item.get("fulltext_fetched"),
            "extract_strategy": item.get("extract_strategy", ""),
            "scoring_matched": item.get("scoring_matched") or {},
            "source_hue": _source_color(item.get("source_name", "")),
            "filter_decision": item.get("filter_decision", ""),
            "ai_review": review_public,
            "first_seen": item.get("first_seen", ""),
            "focus_reason": item.get("focus_reason", ""),
            "confidence_score": item.get("confidence_score", 0),
            "raw_score": item.get("raw_score", item.get("confidence_score", 0)),
            "relevance_score": item.get("relevance_score", 0),
            "depth_score": item.get("depth_score", 0),
            "topic_fit": item.get("topic_fit", 0),
            "commercial_score": item.get("commercial_score", 0),
            "authority_tier": item.get("authority_tier", ""),
            "selection_reason": item.get("selection_reason", ""),
            "score_breakdown": item.get("score_breakdown") or {},
            "series_hit": bool(item.get("series_hit")),
            "full_body": full_body, "content_html": content_html,
            "untranslated": bool(item.get("title_translated") is False
                                 or item.get("ai_summary_translated") is False),
        })
    return result


def _brief_categories() -> list[tuple]:
    rows = [(c.get("prefix", ""),
             re.sub(r"^[★●◐①②③④⑤⑥⑦]\s*", "", c["name"]),
             c.get("short") or c["name"], c.get("color") or "#8e8e93")
            for c in CATEGORY_DEFS if c.get("prefix")]
    return rows or [(r["prefix"], r["name"], r["short"], r["color"])
                    for r in DEFAULT_CATEGORIES if r.get("prefix")]


BRIEF_CATEGORIES = _brief_categories()
BRIEF_PREFIX_ORDER = {c[0]: i for i, c in enumerate(BRIEF_CATEGORIES)}
BRIEF_CAT_BY_PREFIX = {c[0]: c for c in BRIEF_CATEGORIES}


def _brief_preview(text: str, limit: int = 80) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("。", "！", "？", "；", ". ", "! ", "? ", "; "):
        pos = cut.rfind(sep)
        if pos >= limit * 0.6:
            return cut[:pos + len(sep)].rstrip()
    return cut.rstrip() + "…"


def build_brief_items(items: list[dict], cat_index: dict[str, int],
                      edition: str = "") -> list[dict]:
    result = []
    for item in items:
        category = item.get("category", UNCLASSIFIED)
        cat = cat_index.get(category)
        if cat is None:
            cat = BRIEF_PREFIX_ORDER.get(category[:1], 6)
        ai_summary = item.get("ai_summary") or ""
        result.append({
            "id": item.get("item_id", ""), "title": item.get("title", ""),
            "ai": _brief_preview(ai_summary),
            "summary": ("" if ai_summary
                        else _brief_preview(item.get("summary") or "")),
            "kind": item.get("ai_summary_kind", ""),
            "source": item.get("source_name", ""),
            "date": (item.get("published_date") or item.get("first_seen") or "")[:10],
            "type": item.get("content_type", ""),
            "stype": item.get("source_type", ""), "cat": cat,
            "hue": item.get("source_hue", 210),
            "score": item.get("confidence_score", 0),
            "raw": item.get("raw_score", item.get("confidence_score", 0)),
            "ft": item.get("fulltext_fetched", True),
            "dup": item.get("duplicate_count", 0),
            "dec": item.get("filter_decision") or "accepted",
            "is_new": bool(edition and (item.get("first_seen") or "")[:10] == edition),
            "first_seen": item.get("first_seen", ""),
            "url": item.get("url", ""), "category": category,
            "ed": item.get("data_edition") or "",
            "relevance_score": item.get("relevance_score", 0),
        })
    return result


def build_brief_meta(items: list[dict], groups: dict, edition: str,
                     total_count: int, review_count: int, window_days: int,
                     generate_time: str) -> dict:
    categories = []
    for i, (cat_name, cat_items) in enumerate(groups.items()):
        prefix = cat_name[:1]
        meta = BRIEF_CAT_BY_PREFIX.get(prefix)
        if meta:
            name, short, color = meta[1], meta[2], meta[3]
        else:
            name = re.sub(r"^[★●◐①②③④⑤⑥⑦]\s*", "", cat_name)
            short = name[:10]
            color = "#8e8e93"
        categories.append({"i": i, "prefix": prefix, "name": name,
                           "short": short, "color": color,
                           "count": len(cat_items)})
    year = 0
    try:
        d = datetime.strptime(edition, "%Y-%m-%d")
        year = d.year
        week = d.isocalendar().week
        weekday = "周" + "一二三四五六日"[d.weekday()]
    except Exception:
        week = 0
        weekday = ""
    sources = sorted({x.get("source_name", "") for x in items
                      if x.get("source_name")})
    lead = ""
    for x in items:
        if x.get("filter_decision") != "review" and x.get("item_id"):
            lead = x["item_id"]
            break
    return {
        "meta": {"edition": edition, "year": year, "week": week,
                 "weekday": weekday, "total": total_count,
                 "review": review_count, "sources": len(sources),
                 "windowDays": window_days,
                 "updated": (generate_time[11:16]
                             if len(generate_time) >= 16 else "08:00")},
        "categories": categories, "lead": lead, "picks": [],
    }


def save_weekly_data(items: list[dict], week_str: str):
    atomic_write(REPORTS_DIR / f"data_{week_str}.json", items)


def _item_content_digest(item: dict) -> str:
    payload = (item.get("content_html") or item.get("full_body")
               or item.get("ai_summary") or item.get("summary") or "")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_report_manifest(accepted: list[dict], review: list[dict],
                          groups: dict, cat_index: dict, edition: str,
                          generated_at: str, digest: dict | None = None) -> dict:
    accepted_ids = {str(x.get("item_id")) for x in accepted if x.get("item_id")}
    categories = []
    for idx, (cat_name, cat_items) in enumerate(groups.items()):
        categories.append({
            "index": idx,
            "name": re.sub(r"^[★●◐①②③④⑤⑥⑦]\s*", "", cat_name),
            "count": len(cat_items),
        })
    rows = []
    for item in accepted + review:
        iid = str(item.get("item_id") or "")
        if not iid:
            continue
        category = item.get("category") or ""
        rows.append({
            "item_id": iid, "title": item.get("title") or "",
            "category": category,
            "category_index": cat_index.get(category, -1),
            "source_name": item.get("source_name") or "",
            "url": item.get("url") or "",
            "decision": "accepted" if iid in accepted_ids else "review",
            "content_sha256": _item_content_digest(item),
        })
    manifest = {
        "version": 1, "edition": edition, "generated_at": generated_at,
        "counts": {"accepted": len(accepted), "review": len(review),
                   "items": len(rows)},
        "categories": categories, "items": rows,
    }
    if digest:
        manifest["digest"] = digest
    return manifest


def save_report_manifest(accepted: list[dict], review: list[dict],
                         groups: dict, cat_index: dict, edition: str,
                         generated_at: str, digest: dict | None = None) -> Path:
    path = REPORTS_DIR / f"data_{edition}_manifest.json"
    atomic_write(path, build_report_manifest(
        accepted, review, groups, cat_index, edition, generated_at, digest))
    return path


def _remove_legacy_data(edition: str) -> int:
    paths = [REPORTS_DIR / f"data_{edition}.json",
             REPORTS_DIR / f"data_{edition}_review.json"]
    paths.extend(REPORTS_DIR.glob(f"data_{edition}_cat_*.json"))
    removed = 0
    for path in paths:
        for candidate in (path, Path(str(path) + ".gz")):
            if candidate.exists():
                try:
                    candidate.unlink()
                    removed += 1
                except OSError:
                    pass
    return removed


def save_item_data(items: list[dict], edition: str,
                   keep_ids: set[str] | None = None) -> int:
    written = set()
    for item in items:
        iid = str(item.get("item_id") or "")
        if not iid or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", iid):
            continue
        path = REPORTS_DIR / f"data_{edition}_item_{iid}.json"
        atomic_write(path, item)
        written.add(path.name)
    keep = keep_ids if keep_ids is not None else {
        str(x.get("item_id")) for x in items if x.get("item_id")}
    for old in REPORTS_DIR.glob(f"data_{edition}_item_*.json"):
        if old.name in written:
            continue
        old_id = old.name[len(f"data_{edition}_item_"):-len(".json")]
        if old_id in keep:
            continue
        try:
            old.unlink()
        except OSError:
            pass
        gz = old.with_name(old.name + ".gz")
        if gz.exists():
            try:
                gz.unlink()
            except OSError:
                pass
    return len(written)


def _load_report_items() -> tuple[list[dict], str]:
    for path in (TRANSLATED_ITEMS_PATH, ENHANCED_ITEMS_PATH,
                 CLASSIFIED_ITEMS_PATH):
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError(f"{path.name} 内容不是列表，文件可能已损坏")
            return data, path.name
    raise FileNotFoundError(
        "找不到任何可用的报告数据源（translated_items.json / "
        "enhanced_items.json / classified_items.json 均不存在）。"
        "请检查管道前序步骤是否失败。")


def _precompress_reports(week_str: str):
    for f in REPORTS_DIR.glob(f"data_{week_str}*.json"):
        if "_item_" in f.name:
            continue
        gz = precompress(f)
        if gz:
            print(f"[COMPRESS] {gz.name} ({gz.stat().st_size:,} bytes)")


def generate_report():
    items, source_file = _load_report_items()
    print(f"[REPORT] 数据来源: {source_file}（{len(items)} 条）")
    now = datetime.now()
    edition = get_edition(now)
    report_cfg = _load_report_config()
    rolling_cfg = report_cfg.get("rolling", {}) or {}
    rolling_enabled = bool(rolling_cfg.get("enabled", True))
    try:
        window_days = max(1, int(
            rolling_cfg.get("window_days", DEFAULT_WINDOW_DAYS)))
    except (TypeError, ValueError):
        window_days = DEFAULT_WINDOW_DAYS
    profile = _load_reader_profile()
    max_total = _cfg_int(profile.get("max_total_items"), DEFAULT_MAX_TOTAL_ITEMS)
    window_max_per_source = _cfg_int(
        rolling_cfg.get("max_per_source"), DEFAULT_WINDOW_MAX_PER_SOURCE)
    window_max_per_series = _cfg_int(rolling_cfg.get("max_per_series"), 1)
    window_start = now - timedelta(days=window_days - 1)
    date_range = f"{window_start.strftime('%Y.%m.%d')}-{now.strftime('%Y.%m.%d')}"

    accepted_today, review_items = select_display_items(items)
    _materialize_content_html(accepted_today + review_items)
    try:
        img_stats = localize_items(accepted_today + review_items)
        if img_stats.get("items_with_html"):
            skipped = img_stats.get("images_skipped_host", 0)
            print(f"[IMAGES] 正文图片: 本地化 {img_stats['images_localized']} 张，"
                  f"复用 {img_stats['images_reused']} 张，失败 "
                  f"{img_stats['images_failed']} 张"
                  + (f"，跳过已知死主机 {skipped} 张" if skipped else "")
                  + (f"（新增 {img_stats['bytes'] / 1024:.0f} KB，图片步骤 "
                     f"{img_stats.get('seconds', 0):.1f}s，其中下载 "
                     f"{img_stats.get('download_seconds', 0):.1f}s）"))
    except Exception as e:
        print(f"[IMAGES] 图片本地化失败，保留原链: {type(e).__name__}: {e}")

    json_today = build_json_items(accepted_today)
    json_review = build_json_items(review_items)
    for x in json_today + json_review:
        x["data_edition"] = edition

    if rolling_enabled:
        window_items, roll_stats = update_store(json_today,
                                                window_days=window_days)
        print(f"[ROLLING] 窗口 {window_days} 天：新增 {roll_stats['added']} 条，"
              f"刷新 {roll_stats['refreshed']} 条，过期删除 "
              f"{roll_stats['expired']} 条，窗口共 {roll_stats['total']} 条")
    else:
        window_items = json_today

    hidden_count = sum(1 for x in window_items
                       if x.get("category") in HIDDEN_REPORT_CATEGORIES)
    if hidden_count:
        print(f"[REPORT] 隐藏分类 ⑦ 产业与商业动态 {hidden_count} 条"
              "（仅保留在后台/待复核）")
        window_items = [x for x in window_items
                        if x.get("category") not in HIDDEN_REPORT_CATEGORIES]

    accepted_items = layout_window(
        window_items, max_total=max_total,
        max_per_source=window_max_per_source,
        max_series_per_source=window_max_per_series, **_fresh_options())
    json_items = accepted_items + json_review
    groups = group_by_category(accepted_items)
    cat_index = {name: i for i, name in enumerate(groups)}

    # AI 日报综述：只在任务 on 时返回；关闭或失败都返回 None，整块隐藏。
    digest = None
    digest_stats: dict = {}
    try:
        from ..ai.tasks import build_digest
        digest = build_digest(accepted_items, edition, stats_out=digest_stats)
        if digest:
            print(f"[AI-DIGEST] 今日要点：精选 {len(digest.get('picks') or [])} 篇，"
                  f"事件 {len(digest.get('events') or [])} 条")
    except Exception as e:  # noqa: BLE001
        print(f"[AI-DIGEST] 已隐藏今日要点：{type(e).__name__}: {e}")
        digest_stats = {"task": "digest", "failed": 1,
                        "errors": [f"{type(e).__name__}: {e}"[:200]]}
    try:
        from ..ai.ledger import record_stage
        record_stage("digest", digest_stats)
    except Exception:
        pass
    all_items = accepted_items + json_review
    total_count = len(accepted_items)
    review_count = len(json_review)

    translation_warning = ""
    translation_status_path = DATA_DIR / "translation_status.json"
    if translation_status_path.exists():
        try:
            with open(translation_status_path, encoding="utf-8") as f:
                ts = json.load(f)
            if ts.get("status") in ("unavailable", "partial", "quota_exhausted",
                                    "auth_failed"):
                translation_warning = ts.get("message", "部分内容未能翻译")
        except Exception:
            pass

    cat_names, cat_counts = [], []
    for cat in groups:
        cat_names.append(re.sub(r"^[★●◐①②③④⑤⑥⑦]\s*", "", cat))
        cat_counts.append(len(groups[cat]))

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)),
                      autoescape=True)
    template = env.get_template("weekly_report.html")
    # 列表展示顺序：分组不变，每个主题内按发布时间倒序（同日按相关性分降序）；
    # 头条仍取原相关性排序的首条，不随展示顺序变化。
    display_items = _display_order(accepted_items) + _display_order(json_review)
    brief_items = build_brief_items(display_items, cat_index, edition)
    brief_meta = build_brief_meta(
        json_items, groups, edition, total_count, review_count,
        window_days, now.strftime("%Y-%m-%d %H:%M"))
    html = template.render(
        week_str=edition, window_days=window_days, date_range=date_range,
        generate_time=now.strftime("%Y-%m-%d %H:%M"),
        total_count=total_count, review_count=review_count, groups=groups,
        json_items=json_items, translation_warning=translation_warning,
        cat_names=cat_names, cat_counts=cat_counts, brief_items=brief_items,
        brief_meta=brief_meta, digest=digest,
        brief_items_json=_json_for_script(brief_items),
        brief_meta_json=_json_for_script(brief_meta))

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    legacy = os.environ.get("REPORT_LEGACY_DATA", "").strip().lower() in (
        "1", "true", "yes", "on")
    window_ids = {str(x.get("item_id")) for x in json_items if x.get("item_id")}
    item_file_count = save_item_data(json_today + json_review, edition,
                                     keep_ids=window_ids)
    manifest_path = save_report_manifest(
        accepted_items, json_review, groups, cat_index, edition,
        now.strftime("%Y-%m-%d %H:%M:%S"), digest)
    if legacy:
        save_weekly_data(accepted_items, edition)
        save_weekly_data(json_review, f"{edition}_review")
        for cat_idx, (cat_name, cat_items) in enumerate(groups.items()):
            save_weekly_data(cat_items, f"{edition}_cat_{cat_idx}")
        print("[REPORT] 兼容模式：仍写 all/review/cat 数据文件"
              "（REPORT_LEGACY_DATA=1）")
    else:
        removed = _remove_legacy_data(edition)
        if removed:
            print(f"[REPORT] 清理同版遗留数据文件 {removed} 个")
    print(f"[REPORT] 单篇正文 JSON: {item_file_count} 个；"
          f"清单: {manifest_path.name}")
    atomic_write_text(LATEST_REPORT, html)
    print(f"[REPORT] 日报生成完成: {LATEST_REPORT}")
    print(f"[REPORT] 共 {total_count} 条（窗口 {window_days} 天，"
          f"其中 {review_count} 条待复核）")
    try:
        removed = prune_assets(keep_ids={i.get("item_id") for i in all_items
                                         if i.get("item_id")})
        if removed:
            print(f"[IMAGES] 清理过期图片目录 {removed} 个")
    except Exception as e:
        print(f"[IMAGES] 清理过期目录失败: {type(e).__name__}: {e}")
    _precompress_reports(edition)
    return str(LATEST_REPORT)


if __name__ == "__main__":
    generate_report()
