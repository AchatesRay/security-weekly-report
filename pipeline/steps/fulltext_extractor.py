"""全文抽取：定位正文、去模板、按块级边界取文本，并产出白名单 HTML。

安全边界：只处理 safe_get 已抓回的 HTML，绝不自行联网。
"""

import base64
import html
import json
import re
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

try:
    import trafilatura
except ImportError:  # pragma: no cover
    trafilatura = None

from ..utils import (DATA_DIR, SETTINGS_PATH, UnsafeURLError, atomic_write,
                     safe_get)
from ..utils.html_sanitize import (count_blocks, count_images,
                                   fragment_text_length, sanitize_fragment)
from ..utils.textnorm import item_id

PARSED_ITEMS_PATH = DATA_DIR / "parsed_items.json"
SUMMARY_MIN_LENGTH = 300
REQUEST_TIMEOUT = 12.0
MAX_BODY_LENGTH = 20000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_WORKERS = 16
SECOND_OPINION_MIN_LEN = 300
SECOND_OPINION_RATIO = 1.5
SECOND_OPINION_SHORT_LINE_RATIO = 0.6
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/125.0.0.0 Safari/537.36")
_FULLTEXT_CFG: dict | None = None


def _fulltext_cfg() -> dict:
    global _FULLTEXT_CFG
    if _FULLTEXT_CFG is None:
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                _FULLTEXT_CFG = json.load(f).get("fulltext", {}) or {}
        except Exception:
            _FULLTEXT_CFG = {}
    return _FULLTEXT_CFG


def _request_timeout() -> float:
    try:
        return max(5.0, min(30.0, float(
            _fulltext_cfg().get("timeout", REQUEST_TIMEOUT))))
    except (TypeError, ValueError):
        return REQUEST_TIMEOUT


def _max_workers() -> int:
    try:
        return max(1, min(32, int(
            _fulltext_cfg().get("concurrency", MAX_WORKERS))))
    except (TypeError, ValueError):
        return MAX_WORKERS


def _fallback_enabled() -> bool:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return bool((json.load(f).get("fulltext", {}) or {}).get(
                "fallback_enabled", True))
    except Exception:
        return True


def _wayback_enabled() -> bool:
    """Wayback 回退默认关闭，需在 settings.fulltext.wayback_fallback 显式开启。"""
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return bool((json.load(f).get("fulltext", {}) or {}).get(
                "wayback_fallback", False))
    except Exception:
        return False


_BLOCK_TAGS = frozenset({
    'p', 'div', 'section', 'article', 'main', 'header', 'footer', 'aside', 'nav',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'ul', 'ol', 'dl', 'dt', 'dd',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'blockquote',
    'figure', 'figcaption', 'hr', 'br', 'fieldset', 'details', 'summary', 'address',
    'form',
})
_DROP_TAGS = frozenset({'script', 'style', 'noscript', 'template', 'svg', 'canvas'})
_SEMANTIC_SELECTORS = ('article', 'main', '[role="main"]',
                       '[itemprop="articleBody"]', '[itemprop="mainEntity"]')
_CONTENT_SELECTORS = (
    '[class*="article-body"]', '[class*="articleBody"]', '[class*="article-content"]',
    '[class*="article__content"]', '[class*="article-text"]', '[class*="post-content"]',
    '[class*="post-body"]', '[class*="post__content"]', '[class*="entry-content"]',
    '[class*="entry_text"]', '[class*="entry-text"]', '[class*="story-body"]',
    '[class*="story-content"]', '[class*="content-body"]', '[class*="markdown-body"]',
    '[class*="rich_media_content"]', '[class*="blog-content"]',
    '[class*="blog-post-content"]', '[class*="detail-content"]',
    '[class*="news-content"]', '[class*="art-content"]', '[id*="article-body"]',
    '[id*="article-content"]', '[id*="post-content"]', '[id*="entry-content"]',
    '[id*="main-content"]', '[id*="content-main"]', '[class*="message_rich_type"]',
)
# 不删 sidebar（WordPress 的 no-sidebar 会误伤正文）、aria-hidden（选项卡内容）、
# textarea（Discuz 正文真实位置）。
_BOILERPLATE_SELECTORS = [
    'nav', 'footer', 'aside', '.nav', '.navbar', '.navigation', '.menu', '.topbar',
    '.header-bar', '.top-nav', '.footer', '.foot', '.bottom-bar', '.footer-content',
    '.site-footer', '.sidebar', '.side-bar', '.aside', '.sidepanel', '.right-rail',
    '.left-rail', '.ad', '.ads', '.advertisement', '.advert', '.banner',
    '.banner-ad', '.sponsored', '.social-share', '.share-buttons', '.social-media',
    '.social-links', '.comments', '.comment', '#comments', '.comment-section',
    '.comment-list', '.comment-form', '.comment-respond', '.comment-content',
    '.related-posts', '.related-articles', '.recommendations', '.suggestions',
    '.popular-posts', '.trending', '.most-read', '.must-read', '.you-may-like',
    '.newsletter', '.subscribe', '.signup', '.mailing-list', '.email-signup',
    '.cookie', '.cookie-banner', '.cookie-consent', '.gdpr', '.notice-consent',
    '.popup', '.modal', '.overlay', '.lightbox', '.dialog', '.breadcrumb',
    '.breadcrumbs', '.pagination', '.page-nav', '.page-navigation', '.skip-link',
    '.visually-hidden', '.sr-only', '.screen-reader', '.hidden', '.copyright',
    '.legal', '.disclaimer', '.terms', '.privacy', '.search-box', '.search-form',
    '.search-bar', '.search-input', '.widget', '.widget-area', '.widget-title',
    '.author-bio', '.author-info', '.byline', '.tag-cloud', '.post-tags',
    '.category-list', '.post-navigation', '.prev-post', '.next-post', '#sidebar',
    '#nav', '#navigation', '#footer', '#search', 'form', 'button', 'input',
    'select', 'iframe', '[role="navigation"]', '[role="banner"]',
    '[role="contentinfo"]', '[role="complementary"]', '[role="search"]',
    '[role="dialog"]', '[class*="advert"]', '[id*="advert"]', '[class*="banner"]',
    '[class*="cookie"]', '[class*="consent"]', '[class*="newsletter"]',
    '[class*="subscribe"]', '[class*="share"]', '[class*="social"]',
    '[class*="related"]', '[class*="recommend"]', '[class*="popular"]',
    '[class*="promo"]', '[class*="sponsor"]', '[class*="breadcrumb"]',
    '[class*="pagination"]', '[class*="login"]', '[class*="signin"]',
    '[class*="user-menu"]', '[class*="toolbar"]', '[class*="dropdown"]',
    '[class*="mega-menu"]', '[class*="post-meta"]', '[class*="entry-meta"]',
    '[class*="article-meta"]', '[class*="tag-list"]', '[class*="post-tags"]',
    '[class*="tags-"]', '[class*="read-more"]', '[class*="more-link"]',
    '[class*="byline"]', '[class*="author"]', '[class*="rating"]',
    '[class*="vote"]', '[class*="reaction"]', '[class*="site-header"]',
    '[class*="main-nav"]', '[class*="primary-menu"]', '[class*="menu-item"]',
    '[class*="site-nav"]', '[class*="bbs_thread"]', 'script', 'style',
    'noscript', 'template', '#wm-ipp-base', '#wm-ipp', '#donato',
    '[class*="wb-autocomplete"]',
]
_ATTR_RE = {
    'class': re.compile(r'\.([\w-]+)'),
    'id': re.compile(r'#([\w-]+)'),
    'tag': re.compile(r'([A-Za-z][\w-]*)'),
    'role': re.compile(r'\[role="([\w-]+)"\]'),
    'class_sub': re.compile(r'\[class\*="([\w-]+)"\]'),
    'id_sub': re.compile(r'\[id\*="([\w-]+)"\]'),
}


def _compile_selector_rules(selectors):
    """选择器都是简单形态，编译为集合/子串表后单遍遍历，避免反复 select。"""
    tags, classes, ids, roles, class_sub, id_sub = set(), set(), set(), set(), [], []
    for sel in selectors:
        sel = sel.strip()
        if m := _ATTR_RE['class'].fullmatch(sel):
            classes.add(m.group(1))
        elif m := _ATTR_RE['id'].fullmatch(sel):
            ids.add(m.group(1))
        elif m := _ATTR_RE['tag'].fullmatch(sel):
            tags.add(m.group(1).lower())
        elif m := _ATTR_RE['role'].fullmatch(sel):
            roles.add(m.group(1))
        elif m := _ATTR_RE['class_sub'].fullmatch(sel):
            class_sub.append(m.group(1))
        elif m := _ATTR_RE['id_sub'].fullmatch(sel):
            id_sub.append(m.group(1))
    return tags, classes, ids, roles, class_sub, id_sub


(_DROP_BY_TAG, _DROP_BY_CLASS, _DROP_BY_ID, _DROP_BY_ROLE,
 _DROP_BY_CLASS_SUB, _DROP_BY_ID_SUB) = _compile_selector_rules(
    _BOILERPLATE_SELECTORS)
_MIN_CONTENT_LEN = 200
_NEAR_MAX_RATIO = 0.90
_INNER_BODY_RATIO = 0.60


def _has_high_link_density(tag, text_len: int, threshold: float = 0.50) -> bool:
    if text_len == 0:
        return True
    links = tag.find_all('a')
    if not links:
        return False
    return sum(len(a.get_text(strip=True)) for a in links) / text_len >= threshold


def _pick_container(candidates, min_len: int = _MIN_CONTENT_LEN,
                    link_density: float = 0.50):
    """文本量最大一档（≥90%）里取 HTML 最紧凑者，兼顾完整与密度。"""
    sized, seen = [], set()
    for tag in candidates:
        if id(tag) in seen:
            continue
        seen.add(id(tag))
        text_len = len(tag.get_text(' ', strip=True))
        if text_len < min_len or _has_high_link_density(tag, text_len, link_density):
            continue
        sized.append((text_len, tag))
    if not sized:
        return None
    max_len = max(n for n, _ in sized)
    return min((tag for n, tag in sized if n >= max_len * _NEAR_MAX_RATIO),
               key=lambda tag: len(str(tag)))


def _locate_content(soup: BeautifulSoup):
    """语义标签 → 正文类名 → body 文本量回退 → 任一语义标签。"""
    semantic = _pick_container(soup.select(", ".join(_SEMANTIC_SELECTORS)))
    if semantic is not None:
        inner = _pick_container(soup.select(", ".join(_CONTENT_SELECTORS)))
        if (inner is not None and inner is not semantic
                and semantic in inner.parents):
            sem_len = len(semantic.get_text(' ', strip=True))
            inner_len = len(inner.get_text(' ', strip=True))
            if sem_len and inner_len >= sem_len * _INNER_BODY_RATIO:
                return inner
        return semantic
    best = _pick_container(soup.select(", ".join(_CONTENT_SELECTORS)))
    if best is not None:
        return best
    body = soup.find('body') or soup
    best = _pick_container(body.find_all(['div', 'section', 'article']),
                           link_density=0.40)
    if best is not None:
        return best
    for sel in ('article', 'main', '[role="main"]'):
        found = soup.select_one(sel)
        if found is not None and found.get_text(strip=True):
            return found
    return None


def _protected_ids(container) -> set:
    ids = set()
    if container is None:
        return ids
    ids.add(id(container))
    ids.update(id(p) for p in container.parents)
    return ids


def _drop_comments(soup: BeautifulSoup) -> None:
    """删除 HTML 注释节点。

    BeautifulSoup 把注释当成 NavigableString 的子类，`get_text()` 与
    块级遍历都会把注释内容当正文；部分 CMS 会把旧模板整段注释留在页面里
    （实测数世咨询的页头面包屑），不清理就会漏进摘要与正文。
    """
    for node in soup.find_all(string=lambda s: isinstance(s, Comment)):
        node.extract()


def _select_container(soup: BeautifulSoup, selector: str):
    """按信源配置的 CSS 选择器取正文容器；选择器无效或未命中返回 None。"""
    if not selector:
        return None
    try:
        return soup.select_one(selector)
    except Exception:
        return None


def _is_boilerplate_element(elem) -> bool:
    if elem.name in _DROP_BY_TAG:
        return True
    classes = elem.get('class')
    if classes and (any(c in _DROP_BY_CLASS for c in classes)
                    or any(s in ' '.join(classes) for s in _DROP_BY_CLASS_SUB)):
        return True
    elem_id = elem.get('id')
    if elem_id and (elem_id in _DROP_BY_ID
                    or any(s in elem_id for s in _DROP_BY_ID_SUB)):
        return True
    return bool(elem.get('role') in _DROP_BY_ROLE)


def _remove_boilerplate_elements(soup: BeautifulSoup, protected: set | None = None):
    protected = protected or set()
    for elem in soup.find_all(True):
        if id(elem) in protected or elem.parent is None:
            continue
        if _is_boilerplate_element(elem):
            elem.decompose()
    for elem in soup.find_all('header'):
        if (id(elem) in protected or elem.parent is None
                or elem.find_parent(['article', 'main']) is not None
                or elem.find('h1') is not None):
            continue
        elem.decompose()


def _prepare_pre_blocks(soup: BeautifulSoup):
    for pre in soup.find_all('pre'):
        text = pre.get_text()
        pre.clear()
        if text:
            pre.append(NavigableString(text))


def _extract_block_text(container) -> str:
    """只在块级标签边界换行，内联标签之间不插换行。"""
    out: list[str] = []

    def walk(node):
        for child in node.children:
            if isinstance(child, NavigableString):
                if child:
                    out.append(str(child))
                continue
            if not isinstance(child, Tag) or child.name in _DROP_TAGS:
                continue
            if child.name == 'pre':
                out.extend(('\n', child.get_text(), '\n'))
                continue
            if child.name == 'br':
                out.append('\n')
                continue
            block = child.name in _BLOCK_TAGS
            if block:
                out.append('\n')
            walk(child)
            if block:
                out.append('\n')

    walk(container)
    return ''.join(out)


# 整行噪音（锚定匹配，无论长短）；顺序不影响布尔判定。
_LINE_NOISE_PATTERNS = [re.compile(p, re.I) for p in (
    r'^(?:copyright|©|\(c\))\s*(?:©\s*)?\d{4}',
    r'^all\s+(?:rights\s+)?reserved\.?\s*$',
    r'^privacy\s+(?:policy|statement)\s*$',
    r'^terms\s+of\s+(?:service|use)\s*$',
    r'^(?:subscribe|sign\s+up|newsletter|follow\s+us|share\s+(?:this|on)[^\n]{0,20})\s*$',
    r'^(?:read\s+more|more|next|previous|prev)\s*$',
    r'^(?:comments?|leave\s+a\s+(?:comment|reply)|post\s+a\s+comment)\s*$',
    r'^(?:登录|注册|登陆|立即登录|免费注册|退出登录|返回顶部)$',
    r'^(?:分享|收藏|点赞|评论|转发|打赏|赞赏|赞赏记录|留言|回复)(?:支持|作者|一下|我们|本文)?\s*\d*$',
    r'^(?:返回|查看|阅读)\s*(?:原文|全部|更多|详情)$',
    r'^阅读\s*[（(]\s*\d+\s*[)）]$',
    r'^(?:登录|注册)(?:后)?(?:方可)?(?:查看|浏览|阅读)(?:全文|全部|内容)?[！!]?$',
    r'^阅读原文$',
    r'^AI\s*(?:评分|导读)\s*\d*$',
    r'^(?:推荐理由|精选|正文\s*·\s*AI\s*翻译|来源[:：]\s*|作者[:：]\s*|编辑[:：]\s*)$',
    r'^(?:参与人|雪币|最新回复|游客)$',
    r'^(?:查看被引用的帖子|在新标签页中打开|扫码关注|关注我们)$',
    r'^(?:tags?|标签|分类)[:：][^\n]{0,40}$',
    r'^#\s*\S{0,18}$',
    r'^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$',
    r'^[A-Z][a-z]{2}\s+\d{1,2},\s+\d{4}$',
    r'^[A-Z][a-z]{2,8}\.?\s+\d{1,2},\s+\d{4}$',
    r'^\d{1,2}\s+[A-Z][a-z]{2,8}\s+\d{4}$',
    r'^\d+\s*(?:秒|分钟|小时|天|周|个月|月|年)前$',
    r'^(?:发表于|发布于|更新于|最后更新)\s*[:：]?[^\n]{0,30}$',
    r'^(?:最后于|本帖最后由|本文最后由|编辑于)\s*[^\n]{0,40}$',
    r'^被[^\n]{0,32}编辑(?:[，,]\s*原因[:：][^\n]{0,40})?$',
    r'^[，,]\s*原因[:：][^\n]{0,40}$',
    r'^上传的附件[:：][^\n]{0,120}$',
    r'^(?:[\w-]+\.)+(?:com|org|net|cn|io|ai|dev|gov|edu|co|me|xyz|info|uk|de|jp|fr|ru|tv|news|blog|app|site)$',
    r'^(?:首页|主页|网站首页|返回首页|上一篇|下一篇|上一页|下一页|查看更多|更多内容)$',
    r'^(?:posted\s+(?:on|in|by)|published\s+on|written\s+by|filed\s+under)[^\n]{0,40}$',
)]
_LINE_NOISE_PATTERNS.extend([
    re.compile(r'^(?:版权所有|免责声明|法律声明|备案号|京ICP|沪ICP|粤ICP).{0,40}$'),
])
_NAV_WORD_RE = re.compile(
    r'^(?:blog|news|recent|featured|video|videos|category|categories|tags?|home|menu|'
    r'search|login|log\s?in|sign\s?in|sign\s?up|register|subscribe|newsletter|contact|'
    r'about|resources|events|webinars?|podcasts?|case\s+studies|whitepapers?|'
    r'start\s+free\s+trial|free\s+trial|request\s+a?\s*demo|read\s+more|see\s+more|'
    r'learn\s+more|view\s+all|show\s+more|more|next|previous|prev|share|follow|'
    r'organisation|organization|company|team|careers|press|publications|archive)$',
    re.I)
_META_SEP_RE = re.compile(r'\s*[·•|｜]\s*')
_META_HINT_RE = re.compile(
    r'@|\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}|\d+\s*(?:秒|分钟|小时|天|周|个月|月|年)前|'
    r'精选|AI\s*评分|AI\s*导读|推荐理由|来源\s*[:：]|作者\s*[:：]|编辑\s*[:：]',
    re.I)
_SENT_END_RE = re.compile(r'[。！？!?；;.]\s*$')
_TAG_RUN_RE = re.compile(r'(?:#\s*[^\s#]{1,20}\s*){2,}')
_SHORT_LINE_MAX = 60
_SHORT_LINE_NOISE_PATTERNS = [re.compile(p, re.I) for p in (
    r'搜索|search',
    r'登录|注册|sign\s*in|sign\s*up|log\s*in',
    r'评论|点赞|收藏|转发|打赏|留言|回复',
    r'相关(?:阅读|文章|推荐)|延伸阅读|推荐阅读|猜你喜欢|热门(?:文章|推荐|阅读)',
    r'最新文章|更多精彩|更多内容|下一篇|上一篇',
    r'分享到|扫码|二维码|关注我们|微信公众号|订阅',
    r'follow\s+us|share\s+(?:this|on)',
    r'首页|主页|导航|栏目|菜单|网站地图|sitemap',
    r'newsletter|邮箱订阅|邮件订阅|subscribe|delivered\s+daily',
    r'广告|推广|赞助|sponsored|advertisement|affiliate',
    r'隐私政策|服务条款|使用条款|privacy\s+policy|terms\s+of\s+(?:service|use)',
    r'cookie|consent',
    r'查看更多|阅读全文|阅读原文|read\s+more|min\s+read',
    r'copyright|all\s+rights\s+reserved|版权所有|©',
    r'tags?\s*[:：]|标签\s*[:：]|filed\s+under|posted\s+in',
    r'阅读量|浏览量|已阅|views?\s*[:：]\s*\d',
    r'责任编辑|编辑\s*[:：]|作者\s*[:：]|来源\s*[:：]|转载|本文来自|编译\s*[:：]',
    r'featured|精选|推荐理由|AI\s*评分|AI\s*导读',
    r'参与人|雪币|最新回复|游客',
    r'版权|免责声明|备案号',
    r'下载\s*APP|客户端下载|app\s*store|google\s*play',
)]
_INVISIBLE_RE = re.compile(r'[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]')
_PURE_SYMBOL_RE = re.compile(r'^[\W_]+$')
_MULTI_NEWLINE_RE = re.compile(r'\n{3,}')
_SPACE_RE = re.compile(r'[ \t\u00a0\u3000\u2000-\u200a]+')
_DUP_MIN_LEN = 6
_DUP_MIN_COUNT = 3


def _is_metadata_run(stripped: str) -> bool:
    if len(stripped) > 120 or _SENT_END_RE.search(stripped):
        return False
    if not _META_HINT_RE.search(stripped):
        return False
    parts = [p.strip() for p in _META_SEP_RE.split(stripped) if p.strip()]
    return len(parts) >= 3 and all(len(p) <= 40 for p in parts)


def _is_noise_line(stripped: str) -> bool:
    if any(p.search(stripped) for p in _LINE_NOISE_PATTERNS):
        return True
    if _NAV_WORD_RE.match(stripped):
        return True
    if _TAG_RUN_RE.search(stripped) and len(stripped) <= 80:
        return True
    if _is_metadata_run(stripped):
        return True
    if len(stripped) <= _SHORT_LINE_MAX and any(
            p.search(stripped) for p in _SHORT_LINE_NOISE_PATTERNS):
        return True
    return bool(_PURE_SYMBOL_RE.match(stripped))


def _collapse_repeated_lines(lines: list[str]) -> list[str]:
    counts = Counter(line for line in lines if len(line) >= _DUP_MIN_LEN)
    repeated = {line for line, n in counts.items() if n >= _DUP_MIN_COUNT}
    if not repeated:
        return lines
    seen, out = set(), []
    for line in lines:
        if line in repeated:
            if line in seen:
                continue
            seen.add(line)
        out.append(line)
    return out


def _collapse_inline_repeats(text: str, min_unit: int = 6, min_count: int = 3,
                             max_line: int = 3000) -> str:
    """收敛同一行内连续重复 ≥3 次的短语（论坛登录墙常见）。"""
    if len(text) > max_line:
        return text
    n, out, i = len(text), [], 0
    while i < n:
        if text[i] in ' \t':
            out.append(text[i])
            i += 1
            continue
        anchor = text[i:i + min_unit]
        if len(anchor) < min_unit or len(anchor.strip()) < min_unit:
            out.append(text[i])
            i += 1
            continue
        limit = min(120, (n - i) // min_count)
        search_end = min(n, i + limit + min_unit)
        collapsed = False
        pos = text.find(anchor, i + min_unit, search_end)
        while pos != -1:
            L = pos - i
            if min_unit <= L <= limit:
                unit = text[i:i + L]
                count, j = 1, i + L
                while True:
                    k = j
                    while k < n and text[k] in ' \t':
                        k += 1
                    if text[k:k + L] == unit:
                        count += 1
                        j = k + L
                    else:
                        break
                if count >= min_count:
                    out.append(unit)
                    i = j
                    collapsed = True
                    break
            pos = text.find(anchor, pos + 1, search_end)
        if not collapsed:
            out.append(text[i])
            i += 1
    return ''.join(out).strip()


def _has_adjacent_repeat(text: str, min_unit: int = 6, max_gap: int = 160,
                         max_line: int = 3000) -> bool:
    """廉价探测 ≥6 字片段是否近距离再现；误报只会多跑一次收敛。"""
    if len(text) > max_line:
        return False
    seen = {}
    for i in range(len(text) - min_unit + 1):
        gram = text[i:i + min_unit]
        prev = seen.get(gram)
        if prev is not None and i - prev <= max_gap:
            return True
        seen[gram] = i
    return False


def _clean_noise_lines(text: str) -> str:
    text = _INVISIBLE_RE.sub('', text)
    lines = []
    for line in text.split('\n'):
        stripped = line.strip()
        if not stripped or _is_noise_line(stripped):
            continue
        if _has_adjacent_repeat(stripped.replace(' ', '')):
            stripped = _collapse_inline_repeats(stripped)
            if not stripped or _is_noise_line(stripped):
                continue
        lines.append(stripped)
    deduped = []
    for line in lines:
        if not deduped or deduped[-1] != line:
            deduped.append(line)
    return _MULTI_NEWLINE_RE.sub(
        '\n\n', '\n'.join(_collapse_repeated_lines(deduped))).strip()


def _fallback_extract_text(html_text: str) -> str:
    text = re.sub(r'<script[^>]*>[\s\S]*?</script>', '', html_text, flags=re.I)
    text = re.sub(r'<style[^>]*>[\s\S]*?</style>', '', text, flags=re.I)
    for tag in ('p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'tr',
                'td', 'th', 'blockquote', 'pre', 'dl', 'dt', 'dd'):
        text = re.sub(rf'</{tag}>', '\n', text, flags=re.I)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'<hr\s*/?>', '\n', text, flags=re.I)
    return html.unescape(re.sub(r'<[^>]+>', '', text))


_KX_URL_PAIRS = {
    'K9': 'a', 'L8': 'b', 'M7': 'c', 'N6': 'd', 'P5': 'e', 'Q4': 'f',
    'R3': 'g', 'S2': 'h', 'T1': 'i', 'U0': 'j', 'V1': 'k', 'W2': 'l',
    'X3': 'm', 'Y4': 'n', 'Z5': 'o', 'A6': 'p', 'B7': 'q', 'C8': 'r',
    'D9': 's', 'E0': 't', 'F1': 'u', 'G2': 'v', 'H3': 'w', 'I4': 'x',
    'J5': 'y', 'K6': 'z', 'l9': 'A', 'm8': 'B', 'n7': 'C', 'o6': 'D',
    'p5': 'E', 'q4': 'F', 'r3': 'G', 's2': 'H', 't1': 'I', 'u0': 'J',
    'v1': 'K', 'w2': 'L', 'x3': 'M', 'y4': 'N', 'z5': 'O', 'a6': 'P',
    'b7': 'Q', 'c8': 'R', 'd9': 'S', 'e0': 'T', 'f1': 'U', 'g2': 'V',
    'h3': 'W', 'i4': 'X', 'j5': 'Y', 'k6': 'Z', '@1': '0', '#2': '1',
    '$3': '2', '%4': '3', '^5': '4', '&6': '5', '*7': '6', '(8': '7',
    ')9': '8', '!0': '9', '-_': '+', '|~': '/', '`.': '=',
}
_CIPHER_TOKEN_RE = re.compile(r"[A-Za-z0-9@#$%^&*()!_|~`.-]{30,}")


def _kx_url_decrypt(value: str) -> str:
    """复现看雪 kx_url_decrypt + xn.urldecode；失败原样返回。"""
    try:
        if 'http://' in value or 'https://' in value or 'www.' in value:
            return value
        encoded = value[3:]
        for key in sorted(_KX_URL_PAIRS, key=len, reverse=True):
            encoded = encoded.replace(key, _KX_URL_PAIRS[key])
        encoded = ''.join(ch for ch in encoded + '=' * (-len(encoded) % 4)
                          if ch.isalnum() or ch in '+/=')
        raw = base64.b64decode(encoded).decode('utf-8', 'replace')
        return urllib.parse.unquote(raw.replace('_', '%'))
    except Exception:
        return value


def _decode_cipher_token(match) -> str:
    raw = match.group(0)
    url = _kx_url_decrypt(raw)
    return url if url != raw and url.lower().startswith(
        ('http://', 'https://')) else raw


def _decode_encrypted_links(soup) -> None:
    for anchor in list(soup.find_all('a', href=True)):
        href = anchor.get('href', '')
        if not href.startswith('elink@'):
            continue
        url = _kx_url_decrypt(href[len('elink@'):].strip())
        if not url.lower().startswith(('http://', 'https://')):
            continue
        anchor['href'] = url
        anchor_text = anchor.get_text('', strip=False).strip()
        if len(anchor_text) >= 20 and not re.search(r'\s', anchor_text):
            anchor.string = url
    for mark in soup.find_all('mark', class_='encrypted'):
        raw = mark.get_text('', strip=False).strip()
        if len(raw) < 20 or re.search(r'\s', raw):
            continue
        url = _kx_url_decrypt(raw)
        if not url.lower().startswith(('http://', 'https://')):
            continue
        parent = mark.find_parent('a')
        if parent is not None and parent.get('href', '').lower().startswith(
                ('http://', 'https://')):
            mark.replace_with(url)
        else:
            link = soup.new_tag('a', href=url)
            link.string = url
            mark.replace_with(link)
    for node in soup.find_all(string=True):
        text = str(node)
        if 'K9s2c8' in text or 'Q4x3' in text:
            replaced = _CIPHER_TOKEN_RE.sub(_decode_cipher_token, text)
            if replaced != text:
                node.replace_with(replaced)


_CHROME_BLOCK_RE = re.compile(
    r'^(?:(?:最后于|本帖最后由|本文最后由|编辑于)[^\n]{0,60}'
    r'(?:被[^\n]{0,32}编辑)?(?:[，,]\s*原因[:：][^\n]{0,60})?'
    r'|被[^\n]{0,32}编辑(?:[，,]\s*原因[:：][^\n]{0,60})?'
    r'|[，,]\s*原因[:：][^\n]{0,60}|上传的附件[:：][^\n]{0,120})$')


def _clean_chrome_blocks(container) -> None:
    for elem in list(container.find_all(['div', 'p', 'fieldset', 'section'])):
        if elem.parent is None:
            continue
        text = re.sub(r'\s+', ' ', elem.get_text(' ', strip=True)).strip()
        if 0 < len(text) <= 200 and _CHROME_BLOCK_RE.match(text):
            elem.decompose()
    for child in reversed(list(container.children)):
        if isinstance(child, NavigableString):
            if not str(child).strip():
                child.extract()
            continue
        if not isinstance(child, Tag):
            continue
        text = re.sub(r'\s+', ' ', child.get_text(' ', strip=True)).strip()
        if not text and not child.find(['img', 'pre', 'table', 'figure']):
            child.decompose()
            continue
        break


def _custom_extract_pair(html_text: str, base_url: str = "",
                         title: str = "", selector: str = "") -> tuple[str, str]:
    """同一棵 DOM 先取纯文本，再清开头并序列化为净化 HTML。

    selector 来自信源配置 `content_selector`：站点模板差异用配置表达，
    未配置时仍走通用的容器打分逻辑。
    """
    text, content_html = "", ""
    try:
        soup = BeautifulSoup(html_text, 'lxml')
        _drop_comments(soup)
        _prepare_pre_blocks(soup)
        _decode_encrypted_links(soup)
        guarded = _select_container(soup, selector) or _locate_content(soup)
        _remove_boilerplate_elements(soup, _protected_ids(guarded))
        container = (_select_container(soup, selector)
                     or _locate_content(soup) or guarded or soup)
        rendered = container.select_one('div.js-message-html')
        if (rendered is not None and container.find('textarea') is not None
                and len(rendered.get_text(strip=True)) >= 100):
            for textarea in container.find_all('textarea'):
                textarea.decompose()
            container = rendered
        html_container = container if container is not soup else (soup.body or soup)
        try:
            _clean_chrome_blocks(html_container)
        except Exception:
            pass
        try:
            text = _extract_block_text(container)
        except Exception:
            text = ""
        try:
            _clean_leading_blocks(html_container, title)
        except Exception:
            pass
        try:
            content_html = sanitize_fragment(str(html_container), base_url)
        except Exception:
            content_html = ""
    except Exception:
        text = _fallback_extract_text(html_text)
    if text:
        text = _clean_noise_lines(_SPACE_RE.sub(' ', text))
    return text, content_html


def extract_text_from_html(html_text: str, selector: str = "") -> str:
    if not html_text:
        return ""
    return _custom_extract_pair(html_text, selector=selector)[0]


def _needs_second_opinion(html_text: str, custom_text: str) -> bool:
    if len(custom_text) < SECOND_OPINION_MIN_LEN:
        return True
    if len([ln for ln in custom_text.splitlines() if len(ln.strip()) >= 40]) < 2:
        return True
    visible = _SPACE_RE.sub(" ", _fallback_extract_text(html_text)).strip()
    return len(visible) >= 1000 and len(custom_text) < len(visible) * 0.25


def _trafilatura_text(html_text: str) -> str:
    if trafilatura is None:
        return ""
    try:
        out = trafilatura.extract(html_text, include_comments=False,
                                  include_tables=True, favor_recall=True)
    except Exception:
        return ""
    if not out:
        return ""
    out = _clean_noise_lines(out)
    return "\n".join(ln for ln in (_SPACE_RE.sub(" ", x).strip()
                                   for x in out.split("\n")) if ln)


def _looks_like_navigation(text: str) -> bool:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return (not lines or sum(1 for ln in lines if len(ln) < 15) / len(lines)
            > SECOND_OPINION_SHORT_LINE_RATIO)


_DATE_ONLY_RE = re.compile(
    r"^\s*\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?\s*(?:\d{1,2}:\d{2})?\s*$")


def _clean_leading_blocks(container, title: str = "") -> None:
    if title:
        target = re.sub(r"\s+", "", title)
        for heading in container.find_all(["h1", "h2"]):
            if re.sub(r"\s+", "", heading.get_text()) == target:
                heading.decompose()
                break
    removed = 0
    for child in list(container.children):
        if removed >= 3 or not isinstance(child, Tag):
            continue
        text = child.get_text(" ", strip=True)
        if not text:
            child.decompose()
            continue
        only_link = child.find("a")
        if (child.name == "p" and only_link is not None and len(text) <= 40
                and re.search(r"/(?:category|tag|topic|channel)/",
                              only_link.get("href") or "", re.I)):
            child.decompose()
            removed += 1
            continue
        looks_meta = (_DATE_ONLY_RE.match(text) or _is_metadata_run(text)
                      or re.search(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}", text)
                      or text in ("登录", "注册", "分享", "收藏"))
        if len(text) <= 40 and looks_meta:
            child.decompose()
            removed += 1
            continue
        break


def _trafilatura_html(html_text: str, base_url: str) -> str:
    if trafilatura is None:
        return ""
    try:
        out = trafilatura.extract(
            html_text, output_format="html", include_comments=False,
            include_tables=True, include_images=True, include_links=True,
            include_formatting=True, favor_recall=True, url=base_url or None)
    except Exception:
        return ""
    return sanitize_fragment(out, base_url) if out else ""


def extract_text_and_html_cascade(html_text: str, base_url: str = "",
                                  title: str = "",
                                  selector: str = "") -> tuple[str, str, str, str]:
    """一次自研抽取；两个 trafilatura 第二意见仍分别按原口径判断。"""
    if not html_text:
        return "", "custom", "", "custom"
    text, content_html = _custom_extract_pair(html_text, base_url, title, selector)
    text_strategy = "custom"
    if _fallback_enabled() and _needs_second_opinion(html_text, text):
        rescued = _trafilatura_text(html_text)
        if (len(rescued) >= SECOND_OPINION_MIN_LEN
                and len(rescued) >= len(text) * SECOND_OPINION_RATIO
                and not _looks_like_navigation(rescued)):
            text, text_strategy = rescued, "trafilatura_rescue"
    html_strategy = "custom"
    custom_len, custom_blocks = fragment_text_length(content_html), count_blocks(content_html)
    if not (custom_len >= 300 and custom_blocks >= 3) and _fallback_enabled():
        rescued = _trafilatura_html(html_text, base_url)
        rescued_len = fragment_text_length(rescued)
        if rescued_len >= 300 and (
                rescued_len >= custom_len * 1.2
                or (count_images(rescued) >= count_images(content_html) + 2
                    and rescued_len >= custom_len * 0.8)):
            content_html, html_strategy = rescued, "trafilatura"
    return text, text_strategy, content_html, html_strategy


def extract_html_cascade(html_text: str, base_url: str = "",
                         title: str = "",
                         selector: str = "") -> tuple[str, str]:
    _, _, content_html, source = extract_text_and_html_cascade(
        html_text, base_url, title, selector)
    return content_html, source


def extract_text_cascade(html_text: str,
                         selector: str = "") -> tuple[str, str]:
    text, strategy, _, _ = extract_text_and_html_cascade(
        html_text, selector=selector)
    return text, strategy


_SUMMARY_TRUNCATED_TAIL_RE = re.compile(
    r"(?:\.{3,}|…+|\[…\]|\[\.\.\.\])"
    r"|(?:阅读原文|阅读全文|查看全文|查看原文|点击查看|点击阅读|继续阅读|展开全文|"
    r"read\s+more|continue\s+reading|read\s+the\s+full\s+(?:article|story|post)|"
    r"view\s+(?:the\s+)?full\s+(?:article|story)|full\s+story)"
    r"\s*[»›>→.…]*\s*$",
    re.I,
)


def _summary_looks_truncated(summary: str) -> bool:
    """RSS 摘要以省略号/“阅读原文”等截断尾收尾时，即使已较长也应尝试抓全文。"""
    text = (summary or "").strip()
    if len(text) < 20:
        return False
    tail = text[-80:]
    return bool(_SUMMARY_TRUNCATED_TAIL_RE.search(tail))


_CHALLENGE_HTML_MARKERS = (
    "cf-browser-verification", "challenge-platform", "cf_chl_opt",
    "just a moment...</title>", "<title>attention required",
    "checking your browser before accessing", "ddos-guard",
)
_CHALLENGE_TEXT_RE = re.compile(
    r"enable\s+javascript|javascript\s+is\s+(?:required|disabled)|"
    r"just\s+a\s+moment|checking\s+your\s+browser|verify\s+(?:that\s+)?you\s+are\s+human|"
    r"attention\s+required|人机验证|安全验证|请开启\s*javascript|访问过于频繁|验证码",
    re.I,
)


def _looks_like_challenge_page(html_text: str, text: str) -> bool:
    """识别 Cloudflare 等 JS 壳页/人机校验页；长文一律不判，避免误杀安全文章。"""
    if len((text or "").strip()) >= 800:
        return False
    head = (html_text or "")[:30000].lower()
    if any(marker in head for marker in _CHALLENGE_HTML_MARKERS):
        return True
    return bool(_CHALLENGE_TEXT_RE.search(text or ""))


_REPLACE_MIN_GROWTH = 1.15


def _should_replace_summary(old_summary: str, new_body: str) -> bool:
    """替换守卫：新正文至少 200 字，且比原摘要明显更长（>1.15 倍）才覆盖。"""
    new = (new_body or "").strip()
    old = (old_summary or "").strip()
    if len(new) < 200:
        return False
    if not old:
        return True
    return len(new) > len(old) * _REPLACE_MIN_GROWTH


def _extract_response(resp, url: str, title: str, selector: str
                      ) -> tuple[str | None, str, str, str, str]:
    text, strategy, content_html, html_source = extract_text_and_html_cascade(
        resp.text, resp.url or url, title, selector)
    if _looks_like_challenge_page(resp.text, text):
        return None, "", "challenge_page", strategy, html_source
    if len(text) < 200:
        if fragment_text_length(content_html) >= 200:
            try:
                text = BeautifulSoup(content_html, "lxml").get_text("\n")
            except Exception:
                text = ""
        if len(text) < 200:
            return None, "", "too_short", strategy, html_source
    return (text[:MAX_BODY_LENGTH], content_html,
            "truncated" if resp.truncated else "ok", strategy, html_source)


def _fetch_via_wayback(url: str, title: str, selector: str,
                       timeout: float) -> tuple[str | None, str, str, str, str]:
    """可选 Wayback 回退：先用可用性 API 找快照，再用 safe_get 抓取（同样受 SSRF 防护）。"""
    headers = {"User-Agent": USER_AGENT}
    api = "https://archive.org/wayback/available?url=" + urllib.parse.quote(url, safe="")
    try:
        avail = safe_get(api, headers=headers, timeout=timeout,
                         max_bytes=256 * 1024, total_timeout=timeout)
        data = json.loads(avail.text or "{}")
        closest = ((data.get("archived_snapshots") or {}).get("closest") or {})
        snapshot = closest.get("url") or ""
        if not closest.get("available") or not snapshot.startswith(("http://", "https://")):
            return None, "", "wayback_unavailable", "custom", "custom"
        snapshot = snapshot.replace("http://web.archive.org/", "https://web.archive.org/", 1)
        resp = safe_get(snapshot, headers=headers, timeout=timeout,
                        max_bytes=MAX_RESPONSE_BYTES, total_timeout=timeout)
    except UnsafeURLError as e:
        return None, "", f"wayback_blocked:{e}", "custom", "custom"
    except Exception as e:
        return None, "", f"wayback_error:{type(e).__name__}", "custom", "custom"
    if "html" not in resp.header("content-type", "").lower():
        return None, "", "wayback_skipped_content_type", "custom", "custom"
    body, content_html, status, strategy, html_source = _extract_response(
        resp, snapshot, title, selector)
    if not body:
        return None, "", f"wayback_{status}", strategy, html_source
    return (body, content_html,
            "wayback_truncated" if resp.truncated else "wayback_ok",
            strategy, html_source)


def fetch_article_content(url: str, title: str = "", selector: str = ""
                          ) -> tuple[str | None, str, str, str, str]:
    timeout = _request_timeout()
    direct_status = ""
    try:
        resp = safe_get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout,
                        max_bytes=MAX_RESPONSE_BYTES, total_timeout=timeout)
    except UnsafeURLError as e:
        return None, "", f"blocked:{e}", "custom", "custom"
    except Exception as e:
        direct_status = f"error:{type(e).__name__}"
        resp = None
    if resp is not None:
        if "html" not in resp.header("content-type", "").lower():
            direct_status = "skipped_content_type"
        else:
            out = _extract_response(resp, url, title, selector)
            if out[0]:
                return out
            direct_status = out[2] or "too_short"
    if _wayback_enabled() and direct_status.split(":", 1)[0] in (
            "error", "skipped_content_type", "challenge_page", "too_short"):
        fb = _fetch_via_wayback(url, title, selector, timeout)
        if fb[0]:
            return fb
    return None, "", direct_status, "custom", "custom"


def _fetch_one(item: dict):
    selector = (item.get("source_flags") or {}).get("content_selector") or ""
    body, content_html, status, strategy, html_source = fetch_article_content(
        item.get("url", "") or "", item.get("title", "") or "", selector)
    return item, body, content_html, status, strategy, html_source


def run():
    if not PARSED_ITEMS_PATH.exists():
        raise FileNotFoundError(f"缺少阶段1产物 {PARSED_ITEMS_PATH}，无法提取全文")
    with open(PARSED_ITEMS_PATH, encoding="utf-8") as f:
        items = json.load(f)
    targets = []
    for item in items:
        summary = item.get("summary", "") or ""
        url = item.get("url", "") or ""
        if not url.startswith("http"):
            continue
        if (len(summary) >= SUMMARY_MIN_LENGTH
                and not _summary_looks_truncated(summary)):
            continue
        if item.get("full_body"):
            continue
        if (item.get("source_flags") or {}).get("fulltext") is False:
            item["summary_only"] = True
            item["fulltext_fetched"] = False
            continue
        targets.append(item)

    workers = _max_workers()
    print(f"[FULLTEXT] 需抓取全文: {len(targets)}/{len(items)} 条（并发 {workers}，"
          f"单请求≤{_request_timeout():.0f}s）")
    fetched_count = blocked_count = 0
    status_counter, strategy_counter = {}, {}
    if targets:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_fetch_one, item) for item in targets]
            for done, fut in enumerate(as_completed(futures), 1):
                item, body, content_html, status, strategy, html_source = fut.result()
                if body and not _should_replace_summary(
                        item.get("summary", "") or "", body):
                    item["fulltext_status"] = status
                    item["fulltext_replace_rejected"] = True
                    body, content_html = "", ""
                    status = "replace_rejected"
                key = status.split(":", 1)[0]
                status_counter[key] = status_counter.get(key, 0) + 1
                strategy_counter[strategy] = strategy_counter.get(strategy, 0) + 1
                if content_html:
                    name = "html:" + html_source
                    strategy_counter[name] = strategy_counter.get(name, 0) + 1
                if key == "blocked":
                    blocked_count += 1
                    print(f"  [FULLTEXT] 已拦截不安全链接: {item.get('url','')[:80]}"
                          f" ({status.split(':', 1)[1][:60]})")
                if body:
                    item["original_summary"] = item.get("summary", "")
                    item["summary"] = body
                    item["fulltext_fetched"] = True
                    item["extract_strategy"] = strategy
                    item["fulltext_status"] = status
                    if key.startswith("wayback"):
                        item["fulltext_via"] = "wayback"
                    if content_html:
                        item["content_html"] = content_html
                        item["content_html_source"] = html_source
                    fetched_count += 1
                else:
                    item["fulltext_fetched"] = False
                    if status != "replace_rejected":
                        item["fulltext_status"] = status
                if done % 20 == 0:
                    print(f"  [FULLTEXT] 进度: {done}/{len(targets)}")

    for item in items:
        if not item.get("item_id"):
            item["item_id"] = item_id(item.get("url", ""))
    atomic_write(PARSED_ITEMS_PATH, items, indent=2)

    detail = ", ".join(f"{k}={v}" for k, v in sorted(status_counter.items()))
    strategy_detail = ", ".join(f"{k}={v}" for k, v in sorted(strategy_counter.items()))
    print(f"[FULLTEXT] 全文提取完成: {fetched_count}/{len(targets)} 条获取到正文"
          + (f"（{detail}）" if detail else ""))
    if strategy_counter:
        print(f"[FULLTEXT] 抽取策略: {strategy_detail}")
    if blocked_count:
        print(f"[FULLTEXT] 其中 {blocked_count} 条链接指向内网/非法地址，已按安全策略拦截")
    return items


if __name__ == "__main__":
    run()
