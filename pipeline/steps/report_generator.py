"""报告生成 — Jinja2 渲染单份响应式 HTML 日报（桌面/移动共用）

数据流：translated_items.json（优先）> enhanced_items.json > classified_items.json

2026-09-29 修复：
  1. **数据文件与报告不一致**：原先先写 data_*.json，再渲染 HTML。若渲染
     抛异常，报告 HTML 保持旧版而 data_*.json 已是新版，前端按需加载详情时
     会拿到与列表不匹配的数据。现在渲染成功后才落盘数据文件。
  2. **分类兜底**：group_by_category 依赖 CATEGORY_ORDER 必须包含“未分类”，
     若管理员把 settings.json 的 category_order 改掉（例如删掉“未分类”），
     分类落入“未分类”时会 KeyError 并让整个报告生成失败。现在强制补全。
  3. **缺失输入静默降级**：三个数据源都不存在时原先直接 FileNotFoundError
     被上层吞掉，只打印一行错误并保留旧报告。现在抛出明确的错误信息，
     由编排器统一报告失败。
  4. 相对路径全部改为项目绝对路径。
"""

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
from ..utils.rolling_store import update_store
from ..utils.textnorm import item_id

CLASSIFIED_ITEMS_PATH = DATA_DIR / "classified_items.json"
TRANSLATED_ITEMS_PATH = DATA_DIR / "translated_items.json"
ENHANCED_ITEMS_PATH = DATA_DIR / "enhanced_items.json"
FETCH_STATUS_PATH = DATA_DIR / "fetch_status.json"
SOURCE_HEALTH_PATH = DATA_DIR / "source_health.json"
LATEST_REPORT = REPORTS_DIR / "Security_Reports.html"

UNCLASSIFIED = "未分类"


def _json_for_script(obj) -> Markup:
    """紧凑 JSON 注入 <script>：避免 tojson 的空格撑大单页，并转义 </script>。"""
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    text = (text.replace("</", "<\\/")
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029"))
    return Markup(text)

# 日更滚动窗口默认值（settings.json 的 report.rolling 可覆盖）
DEFAULT_WINDOW_DAYS = 14
DEFAULT_WINDOW_MAX_PER_SOURCE = 8
DEFAULT_MAX_TOTAL_ITEMS = 120
# 新鲜度保底（2026-11-16 新增）：最近 fresh_hours 小时内发布/入库的条目
# 至少保留 fresh_quota 条，避免新的低分条目被窗口里的高分旧条目长期挤出。
DEFAULT_FRESH_QUOTA = 24
DEFAULT_FRESH_HOURS = 48

# 信源组别 → 告警严重级别
SOURCE_ALERT_SEVERITY = {
    "政府与CERT": "high",
    "安全厂商": "medium",
    "安全媒体": "medium",
    "国内信源": "medium",
    "AI厂商": "low",
    "开发者社区": "low",
}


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


def _load_categories() -> list[dict]:
    """分类唯一正本：config/categories.json；坏文件回退默认值。"""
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
    c["name"] for c in CATEGORY_DEFS if not c.get("report_visible", True)
}


def _category_order() -> list[str]:
    """返回报告页分类顺序（隐藏分类不展示，未分类始终兜底）。"""
    order = [c["name"] for c in CATEGORY_DEFS
             if c.get("report_visible", True) and c["name"] not in HIDDEN_REPORT_CATEGORIES]
    if UNCLASSIFIED not in order:
        order.append(UNCLASSIFIED)
    return order


def get_edition(dt: datetime | None = None) -> str:
    """返回日报版本号（本地日期），如 2026-11-11。

    日更模式下 data_<edition>.json / 归档页 / 台账都用同一个字符串，
    调换口径时只改这一处。``dt`` 缺省取当前本地时间，便于调用方
    （如 orchestrator 写台账）无需自己传时间。
    """
    return (dt or datetime.now()).strftime("%Y-%m-%d")


def get_week_number(dt: datetime) -> str:
    """兼容旧调用：周号口径已废弃，返回值同 get_edition()。"""
    return get_edition(dt)


def _load_reader_profile() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg.get("reader_profile", {}) or {}
    except Exception:
        return {}


def _load_report_config() -> dict:
    """读取 settings.json 的 report 段（滚动窗口开关/天数/单源上限）。"""
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg.get("report", {}) or {}
    except Exception:
        return {}


def _load_quality() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg.get("quality", {}) or {}
    except Exception:
        return {}


def _rank_key(it: dict) -> float:
    """报告排序：优先相关性，其次深度，最后关键词原始强度。"""
    for key in ("raw_score", "relevance_score", "confidence_score"):
        v = it.get(key)
        if v is None:
            continue
        try:
            return float(v)
        except (TypeError, ValueError):
            continue
    return 0.0


def _apply_diversity(items: list[dict], max_per_source: int = 3,
                     max_series_per_source: int = 1) -> list[dict]:
    """单源配额 + 同系列合并：避免一个信源/一个报告系列霸榜。"""
    ranked = sorted(items, key=_rank_key, reverse=True)
    counts: Counter = Counter()
    series_counts: Counter = Counter()
    out = []
    for item in ranked:
        src = item.get("source_name") or ""
        if counts[src] >= max_per_source:
            continue
        if item.get("series_hit"):
            if series_counts[src] >= max_series_per_source:
                continue
            series_counts[src] += 1
        counts[src] += 1
        out.append(item)
    return out


def _parse_day(value) -> datetime | None:
    """只取日期部分解析；格式不认识时返回 None（不抛异常）。"""
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d")
    except ValueError:
        return None


def _is_fresh(item: dict, cutoff: datetime) -> bool:
    """条目是否落在新鲜窗口内：优先发布日期，缺失时退回首次入库日期。

    与前端展示口径一致（build_json_items 的 date 字段同源）。
    """
    day = (_parse_day(item.get("published_date"))
           or _parse_day(item.get("first_seen")))
    # 日期精度只到“天”：按日期比，避免“今天 08:00 入库、日期 11-14 00:00”
    # 这类条目被时间戳边界错误排除。
    return day is not None and day.date() >= cutoff.date()


def _fresh_options() -> dict:
    """从 settings.json 的 report.rolling 读取新鲜度保底参数。"""
    rolling = (_load_report_config().get("rolling", {}) or {})
    try:
        quota = max(0, int(rolling.get("fresh_quota", DEFAULT_FRESH_QUOTA)))
    except (TypeError, ValueError):
        quota = DEFAULT_FRESH_QUOTA
    try:
        hours = max(1, int(rolling.get("fresh_hours", DEFAULT_FRESH_HOURS)))
    except (TypeError, ValueError):
        hours = DEFAULT_FRESH_HOURS
    first = rolling.get("fresh_first", True)
    return {"fresh_quota": quota, "fresh_hours": hours,
            "fresh_first": bool(first)}


def _pick_with_quotas(items: list[dict], max_total: int = 120,
                      max_per_source: int = 8,
                      max_series_per_source: int = 1,
                      fresh_quota: int = 0,
                      fresh_hours: int = DEFAULT_FRESH_HOURS,
                      fresh_first: bool = True,
                      now: datetime | None = None) -> list[dict]:
    """相关性降序 + 单源/系列配额 + 新鲜度保底 → 最终上屏列表。

    新鲜度保底（2026-11-16）：滚动窗口按分数排 120 条时，新条目（分数通常
    80~110）几乎永远挤不过窗口里累积的高分旧条目，实测量产环境中连续多天
    版面不变。这里先从最近 ``fresh_hours`` 小时的条目里按分数取 ``fresh_quota``
    条（同样受单源/系列配额约束），再按分数补齐其余名额。

    ``fresh_first=True`` 时最终顺序是「新鲜条目在前（按分数）+ 其余按分数」，
    让读者打开页面就能看到最近两天的内容；置 False 则整表按分数排。
    """
    ranked = sorted(items, key=_rank_key, reverse=True)
    counts: Counter = Counter()
    series_counts: Counter = Counter()

    def take(item: dict) -> bool:
        src = item.get("source_name") or ""
        if counts[src] >= max_per_source:
            return False
        if item.get("series_hit"):
            if series_counts[src] >= max_series_per_source:
                return False
        counts[src] += 1
        if item.get("series_hit"):
            series_counts[src] += 1
        return True

    fresh: list[dict] = []
    if fresh_quota > 0:
        cutoff = (now or datetime.now()) - timedelta(hours=max(1, int(fresh_hours)))
        for item in ranked:
            if len(fresh) >= fresh_quota:
                break
            if not _is_fresh(item, cutoff):
                continue
            if take(item):
                fresh.append(item)

    chosen = {id(x) for x in fresh}
    rest: list[dict] = []
    for item in ranked:
        if len(fresh) + len(rest) >= max_total:
            break
        if id(item) in chosen:
            continue
        if take(item):
            rest.append(item)

    ordered = fresh + rest if fresh_first else sorted(
        fresh + rest, key=_rank_key, reverse=True)
    return ordered[:max(1, int(max_total))]


def select_display_items(items: list[dict]) -> tuple[list[dict], list[dict]]:
    """按报告展示规则挑条目，返回 (收录条目, 待复核条目)。

    规则在此唯一定义（单源/系列配额 → 相关性排序 → 总量上限），报告与
    翻译步骤共用：只有真正会上报告的条目才值得送去翻译，未上屏的条目
    不消耗翻译额度（2026-11-10 新增，节省约一半翻译字符）。
    """
    profile = _load_reader_profile()
    quality = _load_quality()
    quotas = quality.get("quotas", {}) or {}
    max_per_source = int(quotas.get("max_per_source", 3) or 3)
    max_total = int(profile.get("max_total_items", DEFAULT_MAX_TOTAL_ITEMS)
                    or DEFAULT_MAX_TOTAL_ITEMS)

    accepted_all = [i for i in items if i.get("filter_decision") != "review"]
    accepted_items = _pick_with_quotas(
        accepted_all, max_total=max_total, max_per_source=max_per_source,
        max_series_per_source=1, **_fresh_options())
    # 关注源直采条目排在待复核最前面：它们分数常为 0，
    # 按相关度排序会被几十条普通待复核条目淹没。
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
    """滚动窗口排版：相关性降序 → 单源/系列配额 → 新鲜度保底 → 总量上限。

    配额与保底逻辑直接复用 _pick_with_quotas()，与每日 select_display_items()
    保持一致；差别只在口径是“整个窗口”而不是“当天”。
    """
    return _pick_with_quotas(
        items, max_total=max_total, max_per_source=max_per_source,
        max_series_per_source=max_series_per_source,
        fresh_quota=fresh_quota, fresh_hours=fresh_hours,
        fresh_first=fresh_first)


def group_by_category(items: list[dict]) -> dict:
    """兼容旧接口：按分类对内容分组。"""
    order = _category_order()
    groups = {cat: [] for cat in order}
    for item in items:
        cat = item.get("category", UNCLASSIFIED)
        # 隐藏分类直接跳过，不能落到「未分类」——否则 ⑦ 的内容会
        # 换个名字继续占版面，还多出一个“未分类” tab。
        if cat in HIDDEN_REPORT_CATEGORIES:
            continue
        if cat not in groups:
            cat = UNCLASSIFIED
        groups[cat].append(item)
    return {k: v for k, v in groups.items() if v}


def _source_color(source_name: str) -> int:
    """为信源名称生成确定性的色相值 (0-360)"""
    h = int(hashlib.md5(source_name.encode()).hexdigest()[:6], 16) % 360
    return h


def _strip_summary_prefix(body: str, summary: str, min_overlap: int = 60) -> str:
    """正文以摘要开头时剥掉这段重复内容（摘要栏已经显示过一遍）。

    只剥离"从正文开头起、忽略空白后完全一致"的那一段：
    - 摘要被翻译成中文、正文仍是外文时，二者对不上，自然不会误剥；
    - 正文与摘要基本同文（剥完所剩无几）时返回空串：既然没有别的内容，
      就不必在正文栏把同一段话再显示一遍。
    """
    if not body or not summary:
        return body
    key = re.sub(r"\s+", "", summary).rstrip("….。！？!?")
    if len(key) < min_overlap:
        return body

    i = 0
    cut = 0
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
    """结构化正文以摘要开头时剥掉第一个块（摘要栏已展示过）。

    纯文本链路的 _strip_summary_prefix() 处理不了标签；这里只看第一个
    块级节点的可见文字，匹配则整块移除，避免同一段话在页面上出现两遍。
    """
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


def build_json_items(items: list[dict]) -> list[dict]:
    """预处理条目为前端 JSON 格式"""
    result = []
    for item in items:
        summary_zh = item.get("summary_zh") or ""
        summary_orig = item.get("summary", "") or ""
        # 译文可信（显式翻译成功）→ 用译文；否则若译文长度不及原文一半，
        # 说明摘要曾被全文替换、译文只覆盖了原短摘要，此时回退展示原文
        if summary_zh and (item.get("summary_translated")
                           or len(summary_zh) >= len(summary_orig) * 0.5):
            summary = summary_zh
        else:
            summary = summary_orig

        ai_summary = item.get("ai_summary_zh") or item.get("ai_summary") or ""
        full_body = item.get("full_body") or ""
        content_html = item.get("content_html") or ""
        # 第二档：摘要栏与正文栏不再把同一段话显示两遍
        if ai_summary:
            full_body = _strip_summary_prefix(full_body, ai_summary)
            summary = _strip_summary_prefix(summary, ai_summary)
            content_html = _strip_html_summary_prefix(content_html, ai_summary)

        result.append({
            # 稳定主键：图片目录名、收藏快照与滚动窗口去重都依赖它。
            # 早期链路已赋值（parser/fulltext_extractor/image_localizer），
            # 这里只是把它带进报告 JSON；缺失时按规范化 URL 现算。
            "item_id": (item.get("item_id")
                        or item_id(item.get("url", ""))),
            "title": item.get("title_zh") or item.get("title", ""),
            "summary": summary,
            # AI 生成的中文摘要（优先使用翻译后的版本）
            "ai_summary": ai_summary,
            # 摘要来源：extractive（自动提炼）/ fallback（原文节选）/ empty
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
            # 选文标注快照需要知道条目首次进入滚动窗口的时间
            "first_seen": item.get("first_seen", ""),
            # 关注源直采命中的原因（栏目/关键词），前端用于展示「关注」标记
            "focus_reason": item.get("focus_reason", ""),
            "confidence_score": item.get("confidence_score", 0),
            # 不截顶的证据强度，用于前端排序/展示（截顶分大量并列满分）
            "raw_score": item.get("raw_score", item.get("confidence_score", 0)),
            "relevance_score": item.get("relevance_score", 0),
            "depth_score": item.get("depth_score", 0),
            "topic_fit": item.get("topic_fit", 0),
            "commercial_score": item.get("commercial_score", 0),
            "authority_tier": item.get("authority_tier", ""),
            "selection_reason": item.get("selection_reason", ""),
            "score_breakdown": item.get("score_breakdown") or {},
            "series_hit": bool(item.get("series_hit")),
            "full_body": full_body,
            # 结构化正文（白名单净化后的 HTML）；前端优先渲染它，
            # 为空时回退到按纯文本分段的旧逻辑
            "content_html": content_html,
            # 供前端如实标注“未翻译”的内容（只看报告实际展示的标题与摘要；
            # 正文按设计不翻译，不参与该标记）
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


def build_brief_items(items: list[dict], cat_index: dict[str, int],
                      edition: str = "") -> list[dict]:
    """把报告 JSON 映射成新版模板的紧凑字段（同时保留原始字段）。

    `edition` 是报告日（`%Y-%m-%d`），仅用于派生展示字段 `is_new`
    （`first_seen` 是否等于报告日）；该字段不写回滚动库。

    新旧字段并存是有意为之：前端展示用 `id/ai/source/...`，收藏与标注
    接口仍按服务端原有的 `item_id/source_name/published_date/...` 提交。
    正文大字段在这里直接剔除，选中条目时从单篇 JSON 按需加载。
    """
    result = []
    for item in items:
        x = dict(item)
        category = item.get("category", UNCLASSIFIED)
        cat = cat_index.get(category)
        if cat is None:
            cat = BRIEF_PREFIX_ORDER.get(category[:1], 6)
        # 列表只需要摘要/短字段；正文与长原文摘要按需从单篇 JSON 加载。
        # 旧模板把这些字段全部内联，单页 9MB；这里先压缩到约 300KB。
        for _k in ("full_body", "content_html", "ai_summary", "score_breakdown",
                   "merged_sources", "duplicate_urls", "cluster_sources",
                   "extract_strategy", "last_seen"):
            x.pop(_k, None)
        if item.get("ai_summary"):
            x["summary"] = ""
        else:
            x["summary"] = (x.get("summary") or "")[:800]
        x.update({
            "id": item.get("item_id", ""),
            "ed": item.get("data_edition") or "",
            "ai": item.get("ai_summary", ""),
            "kind": item.get("ai_summary_kind", ""),
            "source": item.get("source_name", ""),
            "date": (item.get("published_date") or item.get("first_seen") or "")[:10],
            "type": item.get("content_type", ""),
            "stype": item.get("source_type", ""),
            "cat": cat,
            "hue": item.get("source_hue", 210),
            "score": item.get("confidence_score", 0),
            "raw": item.get("raw_score", item.get("confidence_score", 0)),
            "bd": item.get("score_breakdown") or {},
            "ft": item.get("fulltext_fetched", True),
            "dup": item.get("duplicate_count", 0),
            "dec": item.get("filter_decision") or "accepted",
            "is_new": bool(edition and (item.get("first_seen") or "")[:10] == edition),
        })
        result.append(x)
    return result


def build_brief_meta(items: list[dict], groups: dict, edition: str,
                     total_count: int, review_count: int, window_days: int,
                     generate_time: str) -> dict:
    """新版模板的刊头/分类元数据。"""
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
        categories.append({
            "i": i, "prefix": prefix, "name": name, "short": short,
            "color": color, "count": len(cat_items),
        })

    year = 0
    try:
        d = datetime.strptime(edition, "%Y-%m-%d")
        year = d.year
        week = d.isocalendar().week
        weekday = "周" + "一二三四五六日"[d.weekday()]
    except Exception:
        week = 0
        weekday = ""

    sources = sorted({x.get("source_name", "") for x in items if x.get("source_name")})
    lead = ""
    for x in items:
        if x.get("filter_decision") != "review" and x.get("item_id"):
            lead = x["item_id"]
            break

    return {
        "meta": {
            "edition": edition, "year": year,
            "week": week, "weekday": weekday,
            "total": total_count, "review": review_count,
            "sources": len(sources), "windowDays": window_days,
            "updated": generate_time[11:16] if len(generate_time) >= 16 else "08:00",
        },
        "categories": categories,
        "lead": lead,
        "picks": [],
    }


def save_weekly_data(items: list[dict], week_str: str):
    """将本周数据保存为独立 JSON 文件（过渡期兼容，默认不再调用）"""
    path = REPORTS_DIR / f"data_{week_str}.json"
    atomic_write(path, items)


def _item_content_digest(item: dict) -> str:
    """条目正文的稳定摘要，用于 manifest 完整性核对。"""
    payload = (item.get("content_html") or item.get("full_body")
               or item.get("ai_summary") or item.get("summary") or "")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_report_manifest(accepted: list[dict], review: list[dict],
                          groups: dict, cat_index: dict, edition: str,
                          generated_at: str) -> dict:
    """生成轻量报告清单，替代 all / review / cat 三族数据文件。

    读者正文仍由单篇 ``data_<edition>_item_<id>.json`` 提供；本清单只保留
    id / 标题 / 分类 / 来源 / URL / 收录决策 / 正文哈希，供保留期与运行审计
    在不加载全文的情况下核对条目集合。
    """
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
            "item_id": iid,
            "title": item.get("title") or "",
            "category": category,
            "category_index": cat_index.get(category, -1),
            "source_name": item.get("source_name") or "",
            "url": item.get("url") or "",
            "decision": "accepted" if iid in accepted_ids else "review",
            "content_sha256": _item_content_digest(item),
        })

    return {
        "version": 1,
        "edition": edition,
        "generated_at": generated_at,
        "counts": {
            "accepted": len(accepted),
            "review": len(review),
            "items": len(rows),
        },
        "categories": categories,
        "items": rows,
    }


def save_report_manifest(accepted: list[dict], review: list[dict],
                         groups: dict, cat_index: dict, edition: str,
                         generated_at: str) -> Path:
    path = REPORTS_DIR / f"data_{edition}_manifest.json"
    manifest = build_report_manifest(
        accepted, review, groups, cat_index, edition, generated_at)
    atomic_write(path, manifest)
    return path


def _remove_legacy_data(edition: str) -> int:
    """删掉同一版遗留的 all / review / cat 文件（含 .gz）。

    默认模式重跑当天报告时，上一轮可能还留着旧数据族；不清理会继续占磁盘，
    也会让旧缓存页误以为兜底文件仍可用。
    """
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
    """把每条正文单独落盘，供前端按篇懒加载。

    移动端首次打开一篇文章只取 ``data_<edition>_item_<item_id>.json``
    （约 20KB），不再整包拉取分类 JSON（最大一类约 2MB）。分类 / review /
    all 三族默认停写，旧归档页仍保留它们作为缓存兜底。

    ``keep_ids`` 是当前窗口仍在展示的条目：同一天重跑时，早先写入但本轮
    未被重新选中的单篇文件必须保留，否则滚动窗口里指向本版的条代会 404。
    """
    written: set[str] = set()
    for item in items:
        iid = str(item.get("item_id") or "")
        # item_id 是 URL 的 sha1 前 16 位；仍做一次白名单校验，杜绝路径穿越
        if not iid or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", iid):
            continue
        path = REPORTS_DIR / f"data_{edition}_item_{iid}.json"
        atomic_write(path, item)
        written.add(path.name)

    # 同一天重跑时条目集合可能变化：清掉本次未写入、且不在当前窗口内的
    # 旧单篇文件，避免残留；窗口内旧条目（可能来自早先同版运行）保留。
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


PARSED_ITEMS_PATH_FALLBACK = DATA_DIR / "parsed_items.json"


def _count_items_by_source() -> dict:
    """统计每个信源最终留下的条目数（优先用最终产物）"""
    for path in (CLASSIFIED_ITEMS_PATH, PARSED_ITEMS_PATH_FALLBACK):
        if path.exists():
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                counts: dict[str, int] = {}
                for i in data:
                    name = i.get("source_name", "")
                    counts[name] = counts.get(name, 0) + 1
                return counts
            except Exception:
                continue
    return {}


def generate_source_alerts() -> list[dict]:
    """检查哪些启用的信源本周未获取到数据，返回告警列表。"""
    alerts = []
    try:
        with open(SOURCES_PATH, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except Exception as e:
        print(f"[REPORT] 信源配置读取失败，跳过信源告警: {e}")
        return alerts

    sources = cfg.get("sources", [])
    if not isinstance(sources, list):
        return alerts

    fetch_status = {}
    if FETCH_STATUS_PATH.exists():
        try:
            with open(FETCH_STATUS_PATH, encoding="utf-8") as f:
                fetch_status = json.load(f)
        except Exception:
            pass

    source_health = {}
    if SOURCE_HEALTH_PATH.exists():
        try:
            with open(SOURCE_HEALTH_PATH, encoding="utf-8") as f:
                source_health = json.load(f)
        except Exception:
            pass

    source_item_counts = _count_items_by_source()

    for src in sources:
        if not isinstance(src, dict) or not src.get("enabled", True):
            continue
        name = src.get("name")
        if not name:
            continue
        group = src.get("group", "其他")
        status = fetch_status.get(name, {})
        fetch_ok = status.get("status") == "success"
        item_count = source_item_counts.get(name, 0)
        health = source_health.get(name, {})
        cons_fails = health.get("consecutive_failures", 0)

        if status.get("status") == "auto_disabled":
            alerts.append({
                "source_name": name,
                "group": group,
                "severity": "high",
                "reason": f"连续失败已进入退避重试（当前间隔 {cons_fails} 轮）",
                "fetch_error": status.get("error"),
            })
        elif cons_fails >= 3 and not fetch_ok and item_count == 0:
            alerts.append({
                "source_name": name,
                "group": group,
                "severity": "high" if cons_fails >= 5 else "medium",
                "reason": f"连续{cons_fails}次抓取失败",
                "fetch_error": status.get("error"),
            })
        elif not fetch_ok and item_count == 0:
            alerts.append({
                "source_name": name,
                "group": group,
                "severity": SOURCE_ALERT_SEVERITY.get(group, "low"),
                "reason": "抓取失败",
                "fetch_error": status.get("error"),
            })
        elif fetch_ok and item_count == 0:
            alerts.append({
                "source_name": name,
                "group": group,
                "severity": SOURCE_ALERT_SEVERITY.get(group, "low"),
                "reason": "无匹配条目",
                "fetch_error": None,
            })
        elif name not in fetch_status and item_count == 0:
            alerts.append({
                "source_name": name,
                "group": group,
                "severity": SOURCE_ALERT_SEVERITY.get(group, "low"),
                "reason": "未抓取",
                "fetch_error": None,
            })

    severity_order = {"high": 0, "medium": 1, "low": 2}
    alerts.sort(key=lambda a: (severity_order.get(a["severity"], 9), a["source_name"]))
    return alerts


def _load_report_items() -> tuple[list[dict], str]:
    """按优先级装载报告数据，返回 (条目, 来源文件)"""
    for path in (TRANSLATED_ITEMS_PATH, ENHANCED_ITEMS_PATH, CLASSIFIED_ITEMS_PATH):
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError(f"{path.name} 内容不是列表，文件可能已损坏")
            return data, path.name
    raise FileNotFoundError(
        "找不到任何可用的报告数据源（translated_items.json / enhanced_items.json / "
        "classified_items.json 均不存在）。请检查管道前序步骤是否失败。")


def _precompress_reports(week_str: str):
    """预压缩报告数据 JSON 文件。

    单篇正文文件（data_*_item_*.json）只是前端按需取用，由 Caddy 在传输层
    压缩；若也给它们生成 .gz，同版会多出上百个小文件且没人读取。
    """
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
        window_days = max(1, int(rolling_cfg.get("window_days", DEFAULT_WINDOW_DAYS)))
    except (TypeError, ValueError):
        window_days = DEFAULT_WINDOW_DAYS
    profile = _load_reader_profile()
    try:
        max_total = max(1, int(profile.get("max_total_items", DEFAULT_MAX_TOTAL_ITEMS)))
    except (TypeError, ValueError):
        max_total = DEFAULT_MAX_TOTAL_ITEMS
    try:
        window_max_per_source = max(
            1, int(rolling_cfg.get("max_per_source", DEFAULT_WINDOW_MAX_PER_SOURCE)))
    except (TypeError, ValueError):
        window_max_per_source = DEFAULT_WINDOW_MAX_PER_SOURCE

    # 滚动窗口的日期区间（含今天往前 window_days-1 天）
    window_start = now - timedelta(days=window_days - 1)
    date_range = f"{window_start.strftime('%Y.%m.%d')}-{now.strftime('%Y.%m.%d')}"

    # 今日新增条目：单源/系列配额 → 相关性排序 → 总量上限。
    # 规则抽到 select_display_items()，翻译步骤复用同一份，避免两处漂移。
    accepted_today, review_items = select_display_items(items)

    # 正文图片本地化：只给**今天新增**的条目下载。窗口内旧条目的
    # content_html 已经是 /reports/assets/... 本地路径，重复跑不会产生
    # 额外请求；待复核条目是当天数据，也一并处理。
    try:
        img_stats = localize_items(accepted_today + review_items)
        if img_stats.get("items_with_html"):
            print(f"[IMAGES] 正文图片: 本地化 {img_stats['images_localized']} 张，"
                  f"复用 {img_stats['images_reused']} 张，失败 {img_stats['images_failed']} 张"
                  f"（新增 {img_stats['bytes'] / 1024:.0f} KB，图片步骤 "
                  f"{img_stats.get('seconds', 0):.1f}s，其中下载 "
                  f"{img_stats.get('download_seconds', 0):.1f}s）")
    except Exception as e:  # noqa: BLE001 — 图片是锦上添花，不能拖垮报告
        print(f"[IMAGES] 图片本地化失败，保留原链: {type(e).__name__}: {e}")

    json_today = build_json_items(accepted_today)
    json_review = build_json_items(review_items)
    for x in json_today + json_review:
        x["data_edition"] = edition

    # 近 N 天累加：store 存的是最终上屏 JSON 快照，渲染直接复用。
    # 待复核条目只保留当天的，不进入滚动窗口。
    if rolling_enabled:
        window_items, roll_stats = update_store(json_today, window_days=window_days)
        print(f"[ROLLING] 窗口 {window_days} 天：新增 {roll_stats['added']} 条，"
              f"刷新 {roll_stats['refreshed']} 条，过期删除 {roll_stats['expired']} 条，"
              f"窗口共 {roll_stats['total']} 条")
    else:
        window_items = json_today

    # 隐藏分类（⑦ 商业动态）在排版前就剔除，避免它先占掉 120 条名额再被丢掉
    hidden_count = sum(1 for x in window_items
                       if x.get("category") in HIDDEN_REPORT_CATEGORIES)
    if hidden_count:
        print(f"[REPORT] 隐藏分类 ⑦ 产业与商业动态 {hidden_count} 条（仅保留在后台/待复核）")
        window_items = [x for x in window_items
                        if x.get("category") not in HIDDEN_REPORT_CATEGORIES]

    # 窗口级排版：相关性降序 → 单源/系列配额 → 总量上限
    accepted_items = layout_window(window_items, max_total=max_total,
                                   max_per_source=window_max_per_source,
                                   **_fresh_options())

    json_items = accepted_items + json_review

    # 主题分类（①~⑦）：供侧栏导航、分类计数与分类 JSON 使用。
    groups = group_by_category(accepted_items)
    cat_index = {name: i for i, name in enumerate(groups)}

    all_items = accepted_items + json_review

    total_count = len(accepted_items)
    review_count = len(json_review)

    source_alerts = generate_source_alerts()

    # 翻译状态（用于模板展示提示横幅）
    translation_warning = ""
    translation_status_path = DATA_DIR / "translation_status.json"
    if translation_status_path.exists():
        try:
            with open(translation_status_path, encoding="utf-8") as f:
                ts = json.load(f)
            # 新增额度耗尽/鉴权失败/SDK 缺失三种状态：报告顶部也要给出原因，
            # 不能只写“部分内容未翻译”而让人以为是偶发失败。
            if ts.get("status") in ("unavailable", "partial", "quota_exhausted",
                                    "auth_failed", "sdk_missing"):
                translation_warning = ts.get("message", "部分内容未能翻译")
        except Exception:
            pass

    # 主题分类标题与数量（侧栏导航；前缀由模板统一加，这里只保留分类名）
    cat_names = []
    cat_counts = []
    for cat in groups:
        name = re.sub(r"^[★●◐①②③④⑤⑥⑦]\s*", "", cat)
        cat_names.append(name)
        cat_counts.append(len(groups[cat]))

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
    template = env.get_template("weekly_report.html")

    brief_items = build_brief_items(json_items, cat_index, edition)
    brief_meta = build_brief_meta(
        json_items, groups, edition, total_count, review_count,
        window_days, now.strftime("%Y-%m-%d %H:%M"))

    html = template.render(
        week_str=edition,
        window_days=window_days,
        date_range=date_range,
        generate_time=now.strftime("%Y-%m-%d %H:%M"),
        total_count=total_count,
        review_count=review_count,
        groups=groups,
        json_items=json_items,
        source_alerts=source_alerts,
        translation_warning=translation_warning,
        cat_names=cat_names,
        cat_counts=cat_counts,
        brief_items=brief_items,
        brief_meta=brief_meta,
        brief_items_json=_json_for_script(brief_items),
        brief_meta_json=_json_for_script(brief_meta),
    )

    # ── 渲染成功后才落盘 ──
    # 顺序很关键：data_*.json 是前端按需加载详情的依据，必须先确保 HTML
    # 能成功渲染，否则会出现“新数据 + 旧页面”的不一致
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    # 7 天过渡开关：旧浏览器缓存页仍可能按分类 JSON 懒加载。
    # 默认只写 manifest + 单篇；需要兜底时在 .env 设 REPORT_LEGACY_DATA=1，
    # 过渡期结束后删除本分支与模板里的 _loadCatDetail 兜底。
    legacy = os.environ.get("REPORT_LEGACY_DATA", "").strip().lower() in (
        "1", "true", "yes", "on")
    # 只写今天新增/待复核条目的单篇 JSON；窗口内旧条目的文件留在各自版本，
    # 由前端按 item.ed（data_edition）定位，避免每天重写 140 份正文。
    window_ids = {str(x.get("item_id")) for x in json_items if x.get("item_id")}
    item_file_count = save_item_data(
        json_today + json_review, edition, keep_ids=window_ids)
    manifest_path = save_report_manifest(
        accepted_items, json_review, groups, cat_index, edition,
        now.strftime("%Y-%m-%d %H:%M:%S"))
    if legacy:
        save_weekly_data(accepted_items, edition)
        save_weekly_data(json_review, f"{edition}_review")
        for cat_idx, (cat_name, cat_items) in enumerate(groups.items()):
            save_weekly_data(cat_items, f"{edition}_cat_{cat_idx}")
        print("[REPORT] 兼容模式：仍写 all/review/cat 数据文件（REPORT_LEGACY_DATA=1）")
    else:
        removed = _remove_legacy_data(edition)
        if removed:
            print(f"[REPORT] 清理同版遗留数据文件 {removed} 个")
    print(f"[REPORT] 单篇正文 JSON: {item_file_count} 个；清单: {manifest_path.name}")

    atomic_write_text(LATEST_REPORT, html)

    print(f"[REPORT] 日报生成完成: {LATEST_REPORT}")
    print(f"[REPORT] 共 {total_count} 条（窗口 {window_days} 天，"
          f"其中 {review_count} 条待复核）")

    # 清理过期图片目录（保留当前条目引用的目录，避免误删正在用的图）
    try:
        removed = prune_assets(keep_ids={i.get("item_id") for i in all_items
                                         if i.get("item_id")})
        if removed:
            print(f"[IMAGES] 清理过期图片目录 {removed} 个")
    except Exception as e:  # noqa: BLE001
        print(f"[IMAGES] 清理过期目录失败: {type(e).__name__}: {e}")

    _precompress_reports(edition)

    return str(LATEST_REPORT)


if __name__ == "__main__":
    generate_report()
