"""把 raw_items 解析为统一条目结构（RSS / Atom / 各 API / 爬虫）。

XML 只在子进程内按信源名从 feed_cache 读取，父进程不序列化整份 XML。
"""

import gzip
import hashlib
import html
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from urllib.parse import urljoin

import yaml

from ..utils import DATA_DIR, SOURCES_PATH, STATE_DIR, atomic_write, parse_datetime_utc
from ..utils.feed_xml import parse_feed
from ..utils.textnorm import item_id

RAW_ITEMS_PATH = DATA_DIR / "raw_items.json"
PARSED_ITEMS_PATH = DATA_DIR / "parsed_items.json"

_BLOCK_END_RE = re.compile(
    r'</(?:p|div|h[1-6]|li|tr|td|th|blockquote|pre|dl|dt|dd)\s*>', re.I)
_BR_RE = re.compile(r'<br\s*/?>', re.I)
_HR_RE = re.compile(r'<hr\s*/?>', re.I)
_ANY_TAG_RE = re.compile(r'<[^>]+>')
_SPACE_RE = re.compile(r'[ \t]+')
_MULTI_NL_RE = re.compile(r'\n{3,}')
TYPE_LABEL = {"rss": "RSS", "api": "API", "scraper": "HTTP"}


def strip_html(html_text: str) -> str:
    """去标签、解实体，只保留块级边界换行。"""
    text = _BLOCK_END_RE.sub('\n', html_text)
    text = _BR_RE.sub('\n', _HR_RE.sub('\n', text))
    text = html.unescape(_ANY_TAG_RE.sub('', text))
    text = _MULTI_NL_RE.sub('\n\n', _SPACE_RE.sub(' ', text))
    return text.strip()


def _read_cached_xml(name: str) -> str:
    if not name:
        return ""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    base = STATE_DIR / "feed_cache"
    for path in (base / f"{digest}.xml.gz", base / f"{digest}.xml"):
        try:
            if not path.exists():
                continue
            raw = path.read_bytes()
            return (gzip.decompress(raw) if path.suffix == ".gz" else raw).decode("utf-8")
        except OSError:
            continue
        except Exception:
            return ""
    return ""


def _base_item(source: dict, title: str, url: str, summary: str,
               published: str = "", source_type: str | None = None, **extra) -> dict:
    item = {
        "title": title, "url": url, "summary": summary,
        "published_date": published,
        "source_name": source["source_name"],
        "language": source["language"],
        "source_type": source_type or TYPE_LABEL.get(source.get("type", "rss"), "RSS"),
        "parse_time": datetime.now().isoformat(),
    }
    item.update(extra)
    return item


def parse_entry(source_info: dict, entry) -> dict:
    title = entry.get("title", "").strip()
    link = entry.get("link", "").strip()
    summary = strip_html(entry.get("summary", entry.get("description", "")).strip())

    full_body, raw = "", ""
    content_list = entry.get("content", [])
    if content_list and isinstance(content_list, list):
        first = content_list[0]
        raw = (first.get("value", "") if hasattr(first, "get") else str(first)).strip()
        if raw:
            full_body = strip_html(raw)

    raw_date = entry.get("published") or entry.get("updated") or ""
    if not raw_date:
        parsed = entry.get("published_parsed", entry.get("updated_parsed"))
        if parsed:
            try:
                raw_date = datetime(*parsed[:6]).isoformat()
            except Exception:
                raw_date = ""
    dt = parse_datetime_utc(raw_date)
    item = _base_item(source_info, title, link, summary,
                      dt.isoformat() if dt else "")
    if full_body and full_body != summary:
        item["full_body"] = full_body
        if raw:
            # 原始 HTML 只留在 data 中间产物，上屏前再由 report_generator 净化。
            item["content_html_raw"] = raw
    return item


def parse_api_secrss(source_info: dict, raw_text: str) -> list[dict]:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    if data.get("code") != "10000":
        return []
    return [
        _base_item(
            source_info, article.get("title", "").strip(),
            f"https://www.secrss.com/articles/{article.get('id', '')}",
            article.get("summary", "").strip(), article.get("published_at", ""))
        for article in data.get("data", [])
        if article.get("title", "").strip()
    ]


def parse_api_arxiv(source_info: dict, raw_text: str) -> list[dict]:
    try:
        feed = parse_feed(raw_text)
    except Exception:
        return []
    items = []
    for entry in feed.entries:
        title = entry.get("title", "").strip()
        if not title:
            continue
        items.append(_base_item(
            source_info, title, entry.get("link", "").strip(),
            entry.get("summary", "").strip(), entry.get("published", ""),
            authors=[a.get("name", "") for a in entry.get("authors", []) if a.get("name")],
            categories=[c.get("term", "") for c in entry.get("tags", []) if c.get("term")]))
    return items


def parse_api_semantic_scholar(source_info: dict, raw_text: str) -> list[dict]:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    for paper in data.get("data", []):
        title = paper.get("title", "").strip()
        if not title:
            continue
        items.append(_base_item(
            source_info, title, paper.get("url", ""),
            paper.get("abstract", "") or paper.get("title", ""),
            paper.get("publicationDate", ""),
            authors=[a.get("name", "") for a in paper.get("authors", []) if a.get("name")],
            categories=[]))
    return items


def _api_ref_label(value) -> str:
    """Datatracker 外键是内部路径，取最后一节；纯数字 id 不可读，返回空。"""
    if not value:
        return ""
    text = str(value)
    if not text.startswith("/api/"):
        return text
    seg = text.rstrip("/").split("/")[-1]
    return "" if seg.isdigit() else seg


def parse_api_ietf(source_info: dict, raw_text: str) -> list[dict]:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    for doc in data.get("objects", []):
        title = doc.get("title", "").strip()
        if not title:
            continue
        name = doc.get("name", "")
        parts = [f"状态: {_api_ref_label(doc.get('state')) or '未知'}"]
        if level := _api_ref_label(doc.get("intended_std_level")):
            parts.append(f"标准级别: {level}")
        if group := _api_ref_label(doc.get("group")):
            parts.append(f"工作组: {group}")
        items.append(_base_item(
            source_info, f"{name} - {title}" if name else title,
            f"https://datatracker.ietf.org/doc/{name}/" if name else "",
            " | ".join(parts), doc.get("time", ""),
            authors=[], categories=["IETF", "标准草案"]))
    return items


def parse_api_mitre_attack(source_info: dict, raw_text: str) -> list[dict]:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    wanted = ("attack-pattern", "malware", "tool", "intrusion-set", "campaign")
    items, seen = [], set()
    for obj in data.get("objects", []):
        obj_type = obj.get("type")
        name = obj.get("name", "").strip()
        if obj_type not in wanted or not name or name in seen:
            continue
        seen.add(name)
        description = obj.get("description", "")
        link = next((ref["url"] for ref in obj.get("external_references", [])
                     if ref.get("source_name") == "mitre-attack" and ref.get("url")), "")
        items.append(_base_item(
            source_info, f"[MITRE {obj_type}] {name}", link,
            description[:500] if description else name, obj.get("modified", ""),
            authors=[], categories=[obj_type, "MITRE ATT&CK"]))
    return items


def _github_repo_item(source_info: dict, repo: dict, *,
                      source_type: str = "GitHub Repo") -> dict | None:
    full_name = repo.get("full_name", "").strip()
    if not full_name:
        return None
    description = repo.get("description", "") or ""
    topics = repo.get("topics", [])
    summary = description[:500] if description else full_name
    summary += f" | stars: {repo.get('stargazers_count', 0)} | 语言: {repo.get('language') or '未知'}"
    if topics:
        summary += f" | 标签: {', '.join(topics[:5])}"
    owner = repo.get("owner")
    return _base_item(
        source_info, full_name,
        repo.get("html_url", f"https://github.com/{full_name}"), summary,
        repo.get("created_at", "") or repo.get("updated_at", ""),
        source_type, authors=[owner.get("login", "")] if owner else [],
        categories=topics[:5])


def parse_api_github(source_info: dict, raw_text: str) -> list[dict]:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    for repo in data.get("items", []):
        item = _github_repo_item(source_info, repo, source_type="API")
        if item:
            items.append(item)
    return items


def parse_api_github_repo(source_info: dict, raw_text: str) -> list[dict]:
    """GitHub Releases / 单仓库 / 通用 JSON API 三种返回形态。"""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    if isinstance(data, list):
        for rel in data:
            tag = rel.get("tag_name", "")
            name = rel.get("name", "") or tag
            if not name:
                continue
            html_url = rel.get("html_url", "")
            repo_hint = ""
            if html_url and "github.com" in html_url:
                parts = html_url.split("/")
                if len(parts) >= 5:
                    repo_hint = f"{parts[3]}/{parts[4]}"
            author = rel.get("author")
            items.append(_base_item(
                source_info, f"[{repo_hint}] {name}" if repo_hint else name,
                html_url, (rel.get("body", "") or "")[:500] or f"Release {name}",
                rel.get("published_at", ""), "GitHub Release",
                authors=[author.get("login", "")] if author else [],
                categories=["工具发布", "GitHub"]))
        return items

    if isinstance(data, dict) and data.get("full_name"):
        item = _github_repo_item(source_info, data)
        if item:
            items.append(item)
    return items


def parse_api_wordpress(source_info: dict, raw_text: str) -> list[dict]:
    """WordPress REST API /wp-json/wp/v2/posts；RSS 被 WAF 拦截时使用。"""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    items = []
    for post in data:
        if not isinstance(post, dict):
            continue
        title_node, excerpt_node = post.get("title") or {}, post.get("excerpt") or {}
        title = strip_html(title_node.get("rendered", "") if isinstance(title_node, dict)
                           else str(title_node))
        if not title:
            continue
        summary = strip_html(excerpt_node.get("rendered", "") if isinstance(excerpt_node, dict)
                             else str(excerpt_node))
        published = post.get("date_gmt") or post.get("date") or ""
        if published and "T" in published and not published.endswith("Z"):
            published += "Z"
        items.append(_base_item(
            source_info, title, post.get("link", ""), summary, published,
            "WordPress API"))
    return items


API_PARSERS = {
    "安全内参": parse_api_secrss,
    "arXiv cs.CR": parse_api_arxiv,
    "Semantic Scholar": parse_api_semantic_scholar,
    "IETF Datatracker": parse_api_ietf,
    "MITRE ATT&CK": parse_api_mitre_attack,
    "GitHub Security Trending": parse_api_github,
}
API_PLATFORM_PARSERS = {
    "github_repo": parse_api_github_repo,
    "secrss": parse_api_secrss,
    "wordpress": parse_api_wordpress,
}


def _normalize_item_dates(items: list[dict]) -> int:
    bad = 0
    for item in items:
        raw = item.get("published_date", "")
        if not raw:
            continue
        dt = parse_datetime_utc(raw)
        if dt is None:
            bad += 1
            item["published_date"] = ""
        else:
            item["published_date"] = dt.isoformat()
    return bad


def _parse_workers() -> int:
    """PARSE_WORKERS 显式覆盖；仅在 app.py 入口默认并行，避免 Windows spawn 重导测试模块。"""
    raw = os.environ.get("PARSE_WORKERS", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    import __main__
    if str(getattr(__main__, "__file__", "") or "").endswith("app.py"):
        return min(8, os.cpu_count() or 1)
    return 1


def _parse_source(source: dict) -> tuple[list[dict], list[str]]:
    name = source.get("source_name", "")
    source_type = source.get("type", "rss")
    items, messages = [], []
    xml_text = source.get("xml_text") or _read_cached_xml(name)
    if not xml_text:
        return items, [f"  [PARSE] {name}: 无缓存内容，跳过"]

    if source_type == "api":
        parser_fn = API_PLATFORM_PARSERS.get(source.get("api_platform", "")) \
            or API_PARSERS.get(name)
        if parser_fn:
            try:
                items = parser_fn(source, xml_text)
            except Exception as e:
                messages.append(f"  [PARSE ERROR] {name} API: {e}")
        return items, messages

    if source_type == "scraper":
        from ..utils.scraper import extract_articles
        try:
            items = extract_articles(source, xml_text)
            relative = 0
            for item in items:
                url = item.get("url", "") or ""
                if not url or url.startswith(("http://", "https://")):
                    continue
                try:
                    item["url"] = urljoin(source.get("url", ""), url)
                except ValueError:
                    pass
                if not item["url"].startswith(("http://", "https://")):
                    relative += 1
            if relative:
                messages.append(
                    f"  [PARSE] {name}: {relative} 条链接无法补全为绝对地址，"
                    "报告中将不可点击")
        except Exception as e:
            messages.append(f"  [PARSE ERROR] {name} scraper: {e}")
        return items, messages

    try:
        for entry in parse_feed(xml_text).entries:
            try:
                items.append(parse_entry(source, entry))
            except Exception as e:
                messages.append(f"  [PARSE ERROR] {name}: {e}")
                items.append({
                    "title": entry.get("title", "").strip(),
                    "url": entry.get("link", "").strip(), "summary": "",
                    "published_date": "", "source_name": name,
                    "language": source.get("language"),
                    "source_type": TYPE_LABEL.get(source.get("type", "rss"), "RSS"),
                    "parse_time": datetime.now().isoformat(), "parse_error": True,
                })
    except Exception as e:
        messages.append(f"  [PARSE ERROR] {name} feed: {e}")
    return items, messages


def _parse_sources(sources: list[dict]) -> list[tuple[list[dict], list[str]]]:
    workers = _parse_workers()
    if len(sources) < 4 or workers <= 1:
        return [_parse_source(src) for src in sources]
    try:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(_parse_source, sources))
    except Exception as e:  # 并行不可用不应阻断解析
        print(f"  [PARSE] 并行解析不可用，回退串行: {type(e).__name__}: {e}")
        return [_parse_source(src) for src in sources]


def _source_rules(cfg_sources: list[dict]):
    """配置优先的逐源开关与标题排除规则。"""
    flags, excludes = {}, {}
    for src in cfg_sources:
        name = src.get("name", "")
        values = {}
        if src.get("fulltext") is False:
            values["fulltext"] = False
        selector = src.get("content_selector")
        if isinstance(selector, str) and selector.strip():
            values["content_selector"] = selector.strip()
        if isinstance(src.get("pass_through"), dict) and src["pass_through"].get("enabled"):
            values["pass_through"] = src["pass_through"]
        if values:
            flags[name] = values
        patterns = src.get("title_exclude")
        if isinstance(patterns, list):
            compiled = []
            for pattern in patterns:
                if not isinstance(pattern, str) or not pattern.strip():
                    continue
                try:
                    compiled.append(re.compile(pattern, re.I))
                except re.error as e:
                    print(f"  [PARSE] {name or '?'} title_exclude 正则无效已跳过: "
                          f"{pattern}（{e}）")
            if compiled:
                excludes[name] = compiled
    return flags, excludes


def parse_all() -> list[dict]:
    if not RAW_ITEMS_PATH.exists():
        raise FileNotFoundError(
            f"缺少抓取结果 {RAW_ITEMS_PATH}，无法解析（请先执行抓取阶段，"
            "或检查上一步是否失败）")
    with open(RAW_ITEMS_PATH, "r", encoding="utf-8") as f:
        raw_sources = json.load(f)

    tasks = [dict(source) for source in raw_sources if not source.get("error")]
    all_items = []
    for items, messages in _parse_sources(tasks):
        for msg in messages:
            print(msg)
        all_items.extend(items)

    try:
        with open(SOURCES_PATH, encoding="utf-8") as f:
            cfg_sources = (yaml.safe_load(f) or {}).get("sources", [])
    except Exception as e:
        cfg_sources = []
        print(f"  [PARSE] 读取 source_config.yaml 失败，逐源开关降级为 raw_items 兜底: {e}")
    source_flags, exclude_rules = _source_rules(cfg_sources)
    for src in raw_sources:
        name = src.get("source_name", "")
        if name in source_flags:
            continue
        values = {}
        if src.get("fulltext") is False:
            values["fulltext"] = False
        selector = src.get("content_selector")
        if isinstance(selector, str) and selector.strip():
            values["content_selector"] = selector.strip()
        if isinstance(src.get("pass_through"), dict) and src["pass_through"].get("enabled"):
            values["pass_through"] = src["pass_through"]
        if values:
            source_flags[name] = values

    if exclude_rules:
        kept, removed = [], {}
        for item in all_items:
            rules = exclude_rules.get(item.get("source_name", ""))
            if rules and any(rule.search(item.get("title") or "") for rule in rules):
                removed[item["source_name"]] = removed.get(item["source_name"], 0) + 1
            else:
                kept.append(item)
        if removed:
            detail = "、".join(f"{k} {v} 条" for k, v in removed.items())
            print(f"[PARSER] 逐源标题排除: 丢弃 {sum(removed.values())} 条（{detail}）")
            all_items = kept

    for item in all_items:
        item["item_id"] = item_id(item.get("url", ""))
        flags = source_flags.get(item.get("source_name", ""))
        if flags:
            item["source_flags"] = flags
    unparsable = _normalize_item_dates(all_items)
    print(f"[PARSER] 解析完成: {len(all_items)} 条"
          + (f"（{unparsable} 条时间无法解析，已置空并按“保留”处理）" if unparsable else ""))
    atomic_write(PARSED_ITEMS_PATH, all_items, indent=2)
    return all_items


if __name__ == "__main__":
    parse_all()
