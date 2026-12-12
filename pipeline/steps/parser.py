import feedparser
import gzip
import hashlib
import html
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import yaml

from ..utils import DATA_DIR, SOURCES_PATH, STATE_DIR, atomic_write, parse_datetime_utc
from ..utils.textnorm import item_id

RAW_ITEMS_PATH = DATA_DIR / "raw_items.json"
PARSED_ITEMS_PATH = DATA_DIR / "parsed_items.json"


# 预编译：原先每个条目跑 16 次 re.sub（块级标签逐个循环），4000+ 条时
# 正则编译与整串扫描是解析阶段的固定开销。合并为一次块级标签匹配。
_BLOCK_END_RE = re.compile(
    r'</(?:p|div|h[1-6]|li|tr|td|th|blockquote|pre|dl|dt|dd)\s*>', re.I)
_BR_RE = re.compile(r'<br\s*/?>', re.I)
_HR_RE = re.compile(r'<hr\s*/?>', re.I)
_ANY_TAG_RE = re.compile(r'<[^>]+>')
_SPACE_RE = re.compile(r'[ \t]+')
_MULTI_NL_RE = re.compile(r'\n{3,}')


def strip_html(html_text: str) -> str:
    """去除 HTML 标签，解码 HTML 实体，保留纯文本（保留段落边界）"""
    text = _BLOCK_END_RE.sub('\n', html_text)
    text = _BR_RE.sub('\n', text)
    text = _HR_RE.sub('\n', text)
    text = _ANY_TAG_RE.sub('', text)
    text = html.unescape(text)
    text = _SPACE_RE.sub(' ', text)
    text = _MULTI_NL_RE.sub('\n\n', text)
    return text.strip()


def _read_cached_xml(name: str) -> str:
    """按信源名读取 feed_cache（gzip 优先，兼容旧明文）。

    子进程直接读缓存文件，父进程只传信源元数据；避免把 24MB XML
    通过 ProcessPoolExecutor 逐个序列化，IPC 成本比解析本身还高。
    """
    if not name:
        return ""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
    base = STATE_DIR / "feed_cache"
    for path in (base / f"{digest}.xml.gz", base / f"{digest}.xml"):
        try:
            if not path.exists():
                continue
            raw = path.read_bytes()
            if path.suffix == ".gz":
                return gzip.decompress(raw).decode("utf-8")
            return raw.decode("utf-8")
        except OSError:
            continue
        except Exception:
            return ""
    return ""


TYPE_LABEL = {"rss": "RSS", "api": "API", "scraper": "HTTP"}


def parse_entry(source_info: dict, entry) -> dict:
    """将 feedparser 的 entry 转换为统一结构"""
    title = entry.get("title", "").strip()
    link = entry.get("link", "").strip()

    # 摘要 = <description>/<summary>（短文本）
    summary = strip_html(entry.get("summary", entry.get("description", "")).strip())

    # 正文 = <content:encoded>（若有，否则与摘要同）
    full_body = ""
    raw = ""
    content_list = entry.get("content", [])
    if content_list and isinstance(content_list, list) and len(content_list) > 0:
        raw = content_list[0].get("value", "") if hasattr(content_list[0], "get") else str(content_list[0])
        raw = raw.strip()
        if raw:
            full_body = strip_html(raw)

    # 统一解析为 UTC 无时区 ISO 字符串（后续过期过滤依赖可比较的时间）
    raw_date = entry.get("published") or entry.get("updated") or ""
    if not raw_date:
        parsed_struct = entry.get("published_parsed", entry.get("updated_parsed", None))
        if parsed_struct:
            try:
                raw_date = datetime(*parsed_struct[:6]).isoformat()
            except Exception:
                raw_date = ""
    dt = parse_datetime_utc(raw_date)
    pub_date = dt.isoformat() if dt else ""

    result = {
        "title": title,
        "url": link,
        "summary": summary,
        "published_date": pub_date,
        "source_name": source_info["source_name"],
        "language": source_info["language"],
        "source_type": TYPE_LABEL.get(source_info.get("type", "rss"), "RSS"),
        "parse_time": datetime.now().isoformat(),
    }

    # content:encoded 与 description 不同时存为 full_body；
    # 同时保留一份净化后的结构化 HTML（RSS 自带全文的条目无需再抓页面）
    if full_body and full_body != summary:
        result["full_body"] = full_body
        if raw:
            # 净化留到“确认上屏”之后（report_generator._materialize_content_html）。
            # 全量候选约 4005 条、其中 530 条带正文 HTML，而最终展示约 200 条；
            # 在这里逐条跑 BeautifulSoup 是解析阶段最大的单项开销。
            # 原始 HTML 只停留在 data/ 中间产物，不会进入报告或对外接口。
            result["content_html_raw"] = raw

    return result


def parse_api_secrss(source_info: dict, raw_text: str) -> list[dict]:
    """解析 安全内参 API JSON 为统一格式"""
    items = []
    try:
        data = json.loads(raw_text)
        if data.get("code") != "10000":
            return items
        for article in data.get("data", []):
            title = article.get("title", "").strip()
            if not title:
                continue
            link = f"https://www.secrss.com/articles/{article.get('id', '')}"
            summary = article.get("summary", "").strip()
            published = article.get("published_at", "")
            items.append({
                "title": title,
                "url": link,
                "summary": summary,
                "published_date": published,
                "source_name": source_info["source_name"],
                "language": source_info["language"],
                "source_type": TYPE_LABEL.get(source_info.get("type", "api"), "API"),
                "parse_time": datetime.now().isoformat(),
            })
    except Exception:
        pass
    return items


def parse_api_arxiv(source_info: dict, raw_text: str) -> list[dict]:
    """解析 arXiv API 返回的 Atom XML 为统一格式"""
    try:
        feed = feedparser.parse(raw_text)
    except Exception:
        return []
    items = []
    for entry in feed.entries:
        title = entry.get("title", "").strip()
        if not title:
            continue
        link = entry.get("link", "").strip()
        summary = entry.get("summary", "").strip()
        published = entry.get("published", "")
        authors = [a.get("name", "") for a in entry.get("authors", []) if a.get("name")]
        categories = [c.get("term", "") for c in entry.get("tags", []) if c.get("term")]
        items.append({
            "title": title,
            "url": link,
            "summary": summary,
            "published_date": published,
            "source_name": source_info["source_name"],
            "language": source_info["language"],
            "source_type": TYPE_LABEL.get(source_info.get("type", "api"), "API"),
            "authors": authors,
            "categories": categories,
            "parse_time": datetime.now().isoformat(),
        })
    return items


def parse_api_semantic_scholar(source_info: dict, raw_text: str) -> list[dict]:
    """解析 Semantic Scholar API 返回的 JSON"""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    for paper in data.get("data", []):
        title = paper.get("title", "").strip()
        if not title:
            continue
        link = paper.get("url", "")
        summary = paper.get("abstract", "") or paper.get("title", "")
        published = paper.get("publicationDate", "")
        authors = [a.get("name", "") for a in paper.get("authors", []) if a.get("name")]
        items.append({
            "title": title,
            "url": link,
            "summary": summary,
            "published_date": published,
            "source_name": source_info["source_name"],
            "language": source_info["language"],
            "source_type": TYPE_LABEL.get(source_info.get("type", "api"), "API"),
            "authors": authors,
            "categories": [],
            "parse_time": datetime.now().isoformat(),
        })
    return items


def _api_ref_label(value) -> str:
    """Datatracker 的外键字段是内部路径（/api/v1/group/group/1634/、
    /api/v1/name/intendedstdlevelname/ps/），直接进摘要就是噪声。
    取最后一节；纯数字 id 不可读，返回空。"""
    if not value:
        return ""
    text = str(value)
    if not text.startswith("/api/"):
        return text
    seg = text.rstrip("/").split("/")[-1]
    return "" if seg.isdigit() else seg


def parse_api_ietf(source_info: dict, raw_text: str) -> list[dict]:
    """解析 IETF Datatracker API 返回的 JSON"""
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
        link = f"https://datatracker.ietf.org/doc/{name}/" if name else ""
        state = _api_ref_label(doc.get("state"))
        summary_parts = [f"状态: {state or '未知'}"]
        level = _api_ref_label(doc.get("intended_std_level"))
        if level:
            summary_parts.append(f"标准级别: {level}")
        group = _api_ref_label(doc.get("group"))
        if group:
            summary_parts.append(f"工作组: {group}")
        summary = " | ".join(summary_parts)
        published = doc.get("time", "")
        items.append({
            "title": f"{name} - {title}" if name else title,
            "url": link,
            "summary": summary,
            "published_date": published,
            "source_name": source_info["source_name"],
            "language": source_info["language"],
            "source_type": TYPE_LABEL.get(source_info.get("type", "api"), "API"),
            "authors": [],
            "categories": ["IETF", "标准草案"],
            "parse_time": datetime.now().isoformat(),
        })
    return items


def parse_api_mitre_attack(source_info: dict, raw_text: str) -> list[dict]:
    """解析 MITRE ATT&CK STIX JSON"""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    seen_names = set()
    for obj in data.get("objects", []):
        if obj.get("type") not in ("attack-pattern", "malware", "tool", "intrusion-set", "campaign"):
            continue
        name = obj.get("name", "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        description = obj.get("description", "")
        summary = description[:500] if description else name
        ext_refs = obj.get("external_references", [])
        link = ""
        for ref in ext_refs:
            if ref.get("source_name") == "mitre-attack" and ref.get("url"):
                link = ref["url"]
                break
        modified = obj.get("modified", "")
        items.append({
            "title": f"[MITRE {obj['type']}] {name}",
            "url": link,
            "summary": summary,
            "published_date": modified,
            "source_name": source_info["source_name"],
            "language": source_info["language"],
            "source_type": TYPE_LABEL.get(source_info.get("type", "api"), "API"),
            "authors": [],
            "categories": [obj.get("type", ""), "MITRE ATT&CK"],
            "parse_time": datetime.now().isoformat(),
        })
    return items


def parse_api_github(source_info: dict, raw_text: str) -> list[dict]:
    """解析 GitHub API 返回的仓库搜索 JSON"""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []
    for repo in data.get("items", []):
        full_name = repo.get("full_name", "").strip()
        if not full_name:
            continue
        description = repo.get("description", "") or ""
        topics = repo.get("topics", [])
        stars = repo.get("stargazers_count", 0)
        language = repo.get("language") or "未知"
        summary = description[:500] if description else full_name
        summary += f" | stars: {stars} | 语言: {language}"
        if topics:
            summary += f" | 标签: {', '.join(topics[:5])}"
        items.append({
            "title": full_name,
            "url": repo.get("html_url", f"https://github.com/{full_name}"),
            "summary": summary,
            "published_date": repo.get("created_at", ""),
            "source_name": source_info["source_name"],
            "language": source_info["language"],
            "source_type": TYPE_LABEL.get(source_info.get("type", "api"), "API"),
            "authors": [repo.get("owner", {}).get("login", "")] if repo.get("owner") else [],
            "categories": topics[:5],
            "parse_time": datetime.now().isoformat(),
        })
    return items


def parse_api_github_repo(source_info: dict, raw_text: str) -> list[dict]:
    """解析 GitHub Releases API 或 Repo API 返回的 JSON"""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    items = []

    # Releases API: 返回列表 [{tag_name, name, body, html_url, published_at}]
    if isinstance(data, list):
        for rel in data:
            tag = rel.get("tag_name", "")
            name = rel.get("name", "") or tag
            if not name:
                continue
            body = rel.get("body", "") or ""
            summary = body[:500] if body else f"Release {name}"
            # 从 html_url 推断仓库名
            html_url = rel.get("html_url", "")
            repo_hint = ""
            if html_url and "github.com" in html_url:
                parts = html_url.split("/")
                if len(parts) >= 5:
                    repo_hint = f"{parts[3]}/{parts[4]}"
            title = f"[{repo_hint}] {name}" if repo_hint else name
            items.append({
                "title": title,
                "url": html_url,
                "summary": summary,
                "published_date": rel.get("published_at", ""),
                "source_name": source_info["source_name"],
                "language": source_info["language"],
                "source_type": "GitHub Release",
                "authors": [rel.get("author", {}).get("login", "")] if rel.get("author") else [],
                "categories": ["工具发布", "GitHub"],
                "parse_time": datetime.now().isoformat(),
            })
        return items

    # Repo API: 返回单个仓库对象 {full_name, description, html_url, created_at, topics}
    if isinstance(data, dict):
        full_name = data.get("full_name", "")
        if full_name:
            description = data.get("description", "") or ""
            topics = data.get("topics", [])
            summary = description[:500] if description else full_name
            if topics:
                summary += f" | 标签: {', '.join(topics[:5])}"
            items.append({
                "title": full_name,
                "url": data.get("html_url", f"https://github.com/{full_name}"),
                "summary": summary,
                "published_date": data.get("created_at", ""),
                "source_name": source_info["source_name"],
                "language": source_info["language"],
                "source_type": "GitHub Repo",
                "authors": [data.get("owner", {}).get("login", "")] if data.get("owner") else [],
                "categories": topics[:5],
                "parse_time": datetime.now().isoformat(),
            })
        return items

    # 搜索/组织/通用 API: 返回 {items: [...]} 或 {data: [...]} 或 {docs: [...]}
    data_key = "items" if "items" in data else ("data" if "data" in data else ("docs" if "docs" in data else None))
    if data_key is not None:
        items_data = data[data_key]
        if not isinstance(items_data, list):
            items_data = [items_data]
        for repo in items_data:
            # GitHub repo 格式
            if "full_name" in repo:
                full_name = repo.get("full_name", "").strip()
                if not full_name:
                    continue
                description = repo.get("description", "") or ""
                topics = repo.get("topics", [])
                stars = repo.get("stargazers_count", 0)
                language = repo.get("language") or "未知"
                summary = description[:500] if description else full_name
                summary += f" | stars: {stars} | 语言: {language}"
                if topics:
                    summary += f" | 标签: {', '.join(topics[:5])}"
                items.append({
                    "title": full_name,
                    "url": repo.get("html_url", f"https://github.com/{full_name}"),
                    "summary": summary,
                    "published_date": repo.get("created_at", "") or repo.get("updated_at", ""),
                    "source_name": source_info["source_name"],
                    "language": source_info["language"],
                    "source_type": "GitHub Repo",
                    "authors": [repo.get("owner", {}).get("login", "")] if repo.get("owner") else [],
                    "categories": topics[:5],
                    "parse_time": datetime.now().isoformat(),
                })
            # 通用 JSON API 格式：{title, slug, publishedAt, content}
            elif "title" in repo and "slug" in repo:
                items.append({
                    "title": repo["title"],
                    "url": f"https://aisle.com/blog/{repo['slug']}",
                    "summary": repo.get("content", "")[:500] if repo.get("content") else "",
                    "published_date": repo.get("publishedAt", ""),
                    "source_name": source_info["source_name"],
                    "language": source_info["language"],
                    "source_type": "API",
                    "parse_time": datetime.now().isoformat(),
                })
    return items


# API 解析器注册表: source_name -> parse function
API_PARSERS = {
    "安全内参": parse_api_secrss,
    "arXiv cs.CR": parse_api_arxiv,
    "Semantic Scholar": parse_api_semantic_scholar,
    "IETF Datatracker": parse_api_ietf,
    "MITRE ATT&CK": parse_api_mitre_attack,
    "GitHub Security Trending": parse_api_github,
}

def parse_api_wordpress(source_info: dict, raw_text: str) -> list[dict]:
    """解析 WordPress REST API /wp-json/wp/v2/posts 返回的 JSON 列表。

    用于官网订阅源被 WAF/改版拦截、但 WP REST API 仍可访问的站点
    （2026-12-11 实测：绿盟科技博客）。
    """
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
        title_node = post.get("title") or {}
        title = strip_html(title_node.get("rendered", "") if isinstance(title_node, dict)
                           else str(title_node))
        if not title:
            continue
        excerpt_node = post.get("excerpt") or {}
        summary = strip_html(excerpt_node.get("rendered", "") if isinstance(excerpt_node, dict)
                             else str(excerpt_node))
        published = post.get("date_gmt") or post.get("date") or ""
        # date_gmt 是 UTC 但不带时区后缀，补 Z 让下游按 UTC 归一。
        if published and "T" in published and not published.endswith("Z"):
            published += "Z"
        items.append({
            "title": title,
            "url": post.get("link", ""),
            "summary": summary,
            "published_date": published,
            "source_name": source_info["source_name"],
            "language": source_info["language"],
            "source_type": "WordPress API",
            "parse_time": datetime.now().isoformat(),
        })
    return items


# api_platform -> parser 映射（用于 github_repo 等平台级分发）
API_PLATFORM_PARSERS = {
    "github_repo": parse_api_github_repo,
    "secrss": parse_api_secrss,
    "wordpress": parse_api_wordpress,
}


def _normalize_item_dates(items: list[dict]) -> int:
    """把全部条目的 published_date 归一到 UTC 无时区 ISO 字符串。

    各 API 解析器直接沿用上游返回的原始时间串（format 五花八门，且常带
    时区偏移）。在此统一归一，保证下游过期过滤不会因为格式差异静默失效。
    返回无法解析的条目数。
    """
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
    """解析并发度。

    默认只在 app.py 入口下自动并行；unittest/调试脚本保持串行，避免
    Windows spawn 重新导入测试主模块。PARSE_WORKERS 可显式覆盖：
    0/1 = 串行，N>1 = 固定并发。
    """
    raw = os.environ.get("PARSE_WORKERS", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    import __main__
    main_file = str(getattr(__main__, "__file__", "") or "")
    if main_file.endswith("app.py"):
        return min(8, os.cpu_count() or 1)
    return 1


def _parse_source(source: dict) -> tuple[list[dict], list[str]]:
    """解析单个信源，返回 (items, 错误/提示消息)。可在子进程中运行。"""
    name = source.get("source_name", "")
    source_type = source.get("type", "rss")
    items: list[dict] = []
    messages: list[str] = []
    # 旧 raw_items 内联 xml_text；新版只存元数据，按需从 feed_cache 读。
    xml_text = source.get("xml_text") or _read_cached_xml(name)
    if not xml_text:
        return items, [f"  [PARSE] {name}: 无缓存内容，跳过"]

    # API 类型信源：先用 api_platform 查找，再 fallback 到 source_name
    if source_type == "api":
        parser_fn = None
        api_platform = source.get("api_platform", "")
        if api_platform and api_platform in API_PLATFORM_PARSERS:
            parser_fn = API_PLATFORM_PARSERS[api_platform]
        elif name in API_PARSERS:
            parser_fn = API_PARSERS[name]
        if parser_fn is not None:
            try:
                items = parser_fn(source, xml_text)
            except Exception as e:
                messages.append(f"  [PARSE ERROR] {name} API: {e}")
        return items, messages

    # HTTP 爬虫类型
    if source_type == "scraper":
        from ..utils.scraper import extract_articles
        try:
            items = extract_articles(source, xml_text)
            # 兜底：把仍未补全的相对链接按页面地址解析为绝对地址。
            still_relative = 0
            for it in items:
                url = it.get("url", "") or ""
                if url.startswith(("http://", "https://")) or not url:
                    continue
                try:
                    it["url"] = urljoin(source.get("url", ""), url)
                except ValueError:
                    pass
                if not it["url"].startswith(("http://", "https://")):
                    still_relative += 1
            if still_relative:
                messages.append(
                    f"  [PARSE] {name}: {still_relative} 条链接无法补全为绝对地址，"
                    "报告中将不可点击")
        except Exception as e:
            messages.append(f"  [PARSE ERROR] {name} scraper: {e}")
        return items, messages

    # RSS/Atom 类型
    try:
        feed = feedparser.parse(xml_text)
        for entry in feed.entries:
            try:
                items.append(parse_entry(source, entry))
            except Exception as e:
                messages.append(f"  [PARSE ERROR] {name}: {e}")
                items.append({
                    "title": entry.get("title", "").strip(),
                    "url": entry.get("link", "").strip(),
                    "summary": "",
                    "published_date": "",
                    "source_name": name,
                    "language": source.get("language"),
                    "source_type": TYPE_LABEL.get(source.get("type", "rss"), "RSS"),
                    "parse_time": datetime.now().isoformat(),
                    "parse_error": True,
                })
    except Exception as e:
        messages.append(f"  [PARSE ERROR] {name} feed: {e}")
    return items, messages


def _parse_sources(sources: list[dict]) -> list[tuple[list[dict], list[str]]]:
    """按信源解析；能并行时用进程池，失败自动回退串行。顺序保持输入顺序。"""
    if len(sources) < 4:
        return [_parse_source(src) for src in sources]
    workers = _parse_workers()
    if workers <= 1:
        return [_parse_source(src) for src in sources]
    try:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(_parse_source, sources))
    except Exception as e:  # noqa: BLE001 — 并行不可用不应阻断解析
        print(f"  [PARSE] 并行解析不可用，回退串行: {type(e).__name__}: {e}")
        return [_parse_source(src) for src in sources]


def parse_all() -> list[dict]:
    """解析所有已抓取的原始数据 (RSS + API)"""
    if not RAW_ITEMS_PATH.exists():
        raise FileNotFoundError(
            f"缺少抓取结果 {RAW_ITEMS_PATH}，无法解析（请先执行抓取阶段，"
            f"或检查上一步是否失败）")
    with open(RAW_ITEMS_PATH, "r", encoding="utf-8") as f:
        raw_sources = json.load(f)

    # 只收集元数据；XML 由 _parse_source 在各自进程内按需读取。
    # 串行回退时同样适用（每次读一个源的缓存，总 I/O 不变）。
    tasks: list[dict] = []
    for source in raw_sources:
        if source.get("error"):
            continue
        tasks.append(dict(source))

    all_items: list[dict] = []
    for items, messages in _parse_sources(tasks):
        for msg in messages:
            print(msg)
        all_items.extend(items)

    # 逐源行为开关随条目下沉，供全文抓取（跳过必败请求）与评分（关注源直采）读取。
    # 以 source_config.yaml 为准（--skip-fetch 时 raw_items 可能是旧格式，
    # 里面没有这两个字段），raw_items 里的同名字段作为兜底。
    source_flags = {}
    try:
        with open(SOURCES_PATH, encoding="utf-8") as f:
            cfg_sources = (yaml.safe_load(f) or {}).get("sources", [])
    except Exception as e:  # noqa: BLE001 — 配置损坏不应阻断解析
        cfg_sources = []
        print(f"  [PARSE] 读取 source_config.yaml 失败，逐源开关降级为 raw_items 兜底: {e}")

    def _flags_of(src: dict) -> dict:
        flags = {}
        # 配置用 name，raw_items 用 source_name
        if src.get("fulltext") is False:
            flags["fulltext"] = False
        pt = src.get("pass_through")
        if isinstance(pt, dict) and pt.get("enabled"):
            flags["pass_through"] = pt
        return flags

    for src in cfg_sources:
        flags = _flags_of(src)
        if flags:
            source_flags[src.get("name", "")] = flags
    for src in raw_sources:
        name = src.get("source_name", "")
        if name in source_flags:
            continue
        flags = _flags_of(src)
        if flags:
            source_flags[name] = flags

    # 逐源标题排除（source_config.yaml 的 title_exclude，正则、忽略大小写）。
    # 用在「整个源里某类稿子不要」的场景（2026-11-14：先知社区过滤所有带 CVE 的
    # 漏洞复现标题）；比全局负向词更精准，不影响其他信源的同类标题。
    # 放在评分之前，被排除的条目不占关键词/配额，也不进待复核。
    exclude_rules: dict[str, list] = {}
    for src in cfg_sources:
        patterns = src.get("title_exclude")
        if not isinstance(patterns, list) or not patterns:
            continue
        compiled = []
        for p in patterns:
            if not isinstance(p, str) or not p.strip():
                continue
            try:
                compiled.append(re.compile(p, re.I))
            except re.error as e:
                print(f"  [PARSE] {src.get('name', '?')} title_exclude 正则无效已跳过: {p}（{e}）")
        if compiled:
            exclude_rules[str(src.get("name", ""))] = compiled

    if exclude_rules:
        kept, removed = [], {}
        for item in all_items:
            rules = exclude_rules.get(item.get("source_name", ""))
            title = item.get("title") or ""
            if rules and any(r.search(title) for r in rules):
                removed[item["source_name"]] = removed.get(item["source_name"], 0) + 1
                continue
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
