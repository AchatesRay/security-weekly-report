"""RSS/Atom 容错解析工具。

大体积订阅源（公众号全文 RSS 可达数 MB）直接交给 feedparser 会占用大量
CPU/内存，单次解析缓慢。本模块只做**内存内**预处理，绝不改写缓存 XML：

1. 去掉 BOM、XML 声明前的垃圾字符与非法控制字符；
2. 修复裸 ``&``、未知 HTML 实体（``&nbsp;`` 等）；
3. 截掉根元素之后的尾部垃圾；
4. 超过阈值时先截取前 N 个完整 ``</item>`` / ``</entry>``（默认 80），
   截取失败（0 条）再回退到全量解析。
"""

from __future__ import annotations

import html
import html.entities
import re

import feedparser

DEFAULT_TRUNCATE_BYTES = 1_500_000
DEFAULT_MAX_ENTRIES = 80

_XML_ENTITIES = frozenset({"amp", "lt", "gt", "quot", "apos"})
_CDATA_RE = re.compile(r"(<!\[CDATA\[.*?\]\]>)", re.S)
_ENTITY_RE = re.compile(r"&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]+);")
_BARE_AMP_RE = re.compile(
    r"&(?!#\d+;|#x[0-9a-fA-F]+;|(?:amp|lt|gt|quot|apos);)")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ENTRY_CLOSE_RE = re.compile(r"</(?:item|entry)\s*>", re.I)
_ROOT_OPEN_RE = re.compile(r"<(rss|feed|rdf:RDF)\b", re.I)
_TAIL_CLOSE_RE = re.compile(r"</(?:rss|feed|rdf:RDF)\s*>", re.I)
_LEADING_RE = re.compile(r"<\?xml|<rss\b|<feed\b|<rdf:RDF\b", re.I)


def _repair_entities(chunk: str) -> str:
    def repl(match: re.Match) -> str:
        token = match.group(1)
        if token.startswith("#") or token in _XML_ENTITIES:
            return match.group(0)
        decoded = html.unescape(match.group(0))
        if decoded == match.group(0):
            return "&amp;" + token + ";"
        # 解码结果若会破坏 XML 结构，则保守转义成字面量。
        if "<" in decoded or "&" in decoded:
            return "&amp;" + token + ";"
        return decoded

    return _ENTITY_RE.sub(repl, chunk)


def repair_xml_noise(xml_text: str) -> str:
    """修复裸 & 与未知实体，保护 CDATA 段；同时剔除非法控制字符。"""
    text = _CONTROL_RE.sub("", xml_text or "")
    parts = _CDATA_RE.split(text)
    for i in range(0, len(parts), 2):
        part = _repair_entities(parts[i])
        parts[i] = _BARE_AMP_RE.sub("&amp;", part)
    return "".join(parts)


def _strip_leading_junk(xml_text: str) -> str:
    text = xml_text.lstrip("\ufeff \t\r\n")
    match = _LEADING_RE.search(text)
    if match and match.start() > 0:
        text = text[match.start():]
    return text


def _trim_trailing_junk(xml_text: str) -> str:
    matches = list(_TAIL_CLOSE_RE.finditer(xml_text))
    if matches:
        return xml_text[:matches[-1].end()].rstrip()
    return xml_text.rstrip()


def truncate_feed_xml(xml_text: str, max_entries: int = DEFAULT_MAX_ENTRIES) -> tuple[str, int]:
    """截取前 ``max_entries`` 个完整 item/entry，并补齐根元素闭合标签。"""
    matches = list(_ENTRY_CLOSE_RE.finditer(xml_text))
    if len(matches) <= max_entries:
        return xml_text, len(matches)
    cut = matches[max_entries - 1].end()
    prefix = xml_text[:cut]
    root_match = _ROOT_OPEN_RE.search(prefix)
    root = root_match.group(1) if root_match else "rss"
    lower = prefix.lower()
    suffix = ""
    if root.lower() == "rss":
        # RSS 2.0 的 item 在 <channel> 内；若 channel 未闭合则先补上。
        if "<channel" in lower and lower.rfind("<channel") > lower.rfind("</channel>"):
            suffix += "</channel>"
        suffix += "</rss>"
    elif root.lower() == "rdf:rdf":
        suffix += "</rdf:RDF>"
    else:
        suffix += "</feed>"
    return prefix + suffix, max_entries


def parse_feed(xml_text: str, *, truncate_bytes: int = DEFAULT_TRUNCATE_BYTES,
               max_entries: int = DEFAULT_MAX_ENTRIES):
    """容错解析 RSS/Atom；大输入优先截断解析，失败回退全量。仅内存处理。"""
    original = xml_text or ""
    cleaned = _trim_trailing_junk(
        _strip_leading_junk(repair_xml_noise(original)))
    if not cleaned:
        return feedparser.parse("")

    size = len(cleaned.encode("utf-8", "ignore"))
    truncated = False
    candidate = cleaned
    if size > truncate_bytes and max_entries > 0:
        candidate, count = truncate_feed_xml(cleaned, max_entries)
        truncated = count >= max_entries
    try:
        feed = feedparser.parse(candidate)
    except Exception:
        feed = None
    if feed is not None and getattr(feed, "entries", None):
        if truncated:
            try:
                feed["_qagent_truncated_entries"] = max_entries
            except Exception:
                pass
        return feed
    if candidate != cleaned:
        # 截断后解析不出条目：回退全量（修复后的）原文。
        try:
            return feedparser.parse(cleaned)
        except Exception:
            return feed if feed is not None else feedparser.parse("")
    if feed is None:
        try:
            return feedparser.parse("")
        except Exception:
            return feed
    return feed
