"""正文文本与 HTML 共用一次解析的基本契约测试。"""

import unittest
from unittest import mock

try:
    from pipeline.steps import fulltext_extractor as ft
    HAS_DEPS = True
except Exception:  # pragma: no cover - 本地缺少 requirements.txt 依赖
    HAS_DEPS = False


HTML = """<!doctype html><html><body>
<nav>首页 产品 关于我们</nav>
<article>
  <h1>测试标题</h1>
  <p>这是第一段正文，用来验证正文容器定位与块级换行。它需要足够长，以便在清洗后仍然保留下来，并确认段落结构没有被破坏。</p>
  <p>这是第二段正文，包含 <strong>加粗</strong> 与 <a href="/x">链接</a>，内联标签不应拆行。</p>
</article>
<footer>版权所有 2026</footer>
</body></html>"""


COMMENT_NOISE_HTML = """<!doctype html><html><body>
<div id="main">
  <!-- <div id="location"><ul><li>首页</li><li>观点观察</li></ul></div> -->
  <div class="detail">
    <p>这是正文第一段，用来验证被注释掉的旧模板不会漏进正文。它需要写得足够长，才能在容器候选里通过最小文本量检查，并确认注释内容既不出现在纯文本里，也不出现在结构化 HTML 里。</p>
    <p>这是正文第二段，继续说明同一件事：注释是给开发者看的，读者不应该看到面包屑导航、阅读数之类的旧模板残留。这一段同样需要一定的长度，保证正文容器被正确识别。</p>
  </div>
</div>
</body></html>"""

DWCON_LIKE_HTML = """<!doctype html><html><body>
<div id="layout">
  <div id="main" class="container">
    <div id="left">
      <div id="detail">
        <h3 class="title">示例文章标题</h3>
        <dl class="tags"><dd><span>新闻</span></dd><dd><span>1天前</span></dd></dl>
        <div class="detail">
          <p>这是文章正文的第一段。站点右栏挂着其他文章列表，短正文时如果按文本量选容器，会把右栏一起吞进来，所以这里用信源级正文选择器精确圈定正文层。</p>
          <h2>小节标题</h2>
          <p>这是文章正文的第二段，需要足够长以通过最小文本量检查，并确认侧栏里的其他文章标题不会混进正文。正文里的表格应当保留，侧栏里的缩略图与阅读数应当全部消失。</p>
          <table><tr><th>维度</th><th>传统方式</th></tr><tr><td>周期</td><td>年度</td></tr></table>
        </div>
      </div>
    </div>
    <div id="right">
      <div class="floor">
        <h2 class="title">热门文章</h2>
        <ul class="list-sm">
          <li><a href="/post/1"><img src="/a.jpg" alt="一"/></a><dl><dd><span>28天前</span></dd></dl><h3>侧栏文章一</h3></li>
          <li><a href="/post/2"><img src="/b.jpg" alt="二"/></a><dl><dd><span>21天前</span></dd></dl><h3>侧栏文章二</h3></li>
          <li><a href="/post/3"><img src="/c.jpg" alt="三"/></a><dl><dd><span>18天前</span></dd></dl><h3>侧栏文章三</h3></li>
        </ul>
      </div>
    </div>
  </div>
</div>
</body></html>"""

# 看雪 293061 的真实密文（前 3 位是 salt，其余是编码后的 base64）
KX_CIPHER = (
    'b01K9s2c8@1M7s2y4Q4x3@1q4Q4x3V1k6Q4x3V1k6Y4K9i4c8Z5N6h3u0Q4x3X3g2U0L8$3#2'
    'Q4x3V1j5I4L8%4g2^5K9h3I4A6M7$3W2Q4x3V1k6S2K9g2)9J5k6s2y4W2j5%4g2J5K9i4c8&6i4K6u0V1'
    'j5h3N6W2L8Y4c8Q4x3X3c8H3L8r3q4@1k6X3!0J5L8i4j5@1y4g2)9J5k6e0l9`.'
)
KX_BODY = KX_CIPHER[3:]
KX_URL = 'https://github.com/1ouxilisi/ai-security-agent-platformv45.0'

KANXUE_HTML = f"""<!doctype html><html><body>
<main id="body">
  <div class="container">
    <ol class="breadcrumb"><li>社区</li><li>AI 助力安全</li></ol>
    <div class="row mx-0">
      <div class="col-12 col-lg-9">
        <div class="left_content">
          <div class="card message_card"><div class="card-body">
            <div class="d-none d-lg-block">[原创]测试帖子 发表于 2026-9-26 21:07</div>
            <div class="message message_rich_type">
              <h2>前言</h2>
              <p>这是一段足够长的真实正文，用来验证论坛帖子容器能够被正确识别，并且不会把右侧作者卡、相关文章、页脚和赞赏记录一起吞进正文。</p>
              <p>第二段继续说明问题：帖子尾部还有编辑备注、附件栏与站内推广链接，它们都属于站点模板，不应该出现在文章正文里。这段文字故意写长一些，确保正文容器达到最小文本量要求。</p>
              <p>项目开源地址：<a href="elink@915{KX_BODY}"><mark class="encrypted">05f{KX_BODY}</mark></a></p>
            </div>
          </div></div>
          <div class="card p-1">最新回复 ( 0 ) 游客 登录 | 注册 方可回帖</div>
          <a class="btn btn-secondary xn-back">返回</a>
        </div>
      </div>
      <div class="col-lg-3">
        <div class="right_content">
          wx_欧西 16 发帖 2 回帖 RANK 关注 私信
          <div class="card">他的文章 <a href="/t1">相关文章一</a><a href="/t2">相关文章二</a></div>
          <div class="card">关于我们 联系我们 企业服务 看雪公众号</div>
        </div>
      </div>
    </div>
  </div>
</main>
</body></html>"""

KANXUE_MARKDOWN_HTML = """<!doctype html><html><body>
<main><div class="container"><div class="message markdown-body">
  <textarea class="d-none js-message-markdown"># 标题

这是 markdown 源文里的正文段落，它不应该和渲染结果重复出现两遍。这段文字同样写长一些，确保渲染后的正文容器达到最小文本量要求。第二段继续说：论坛帖子同时保存 Markdown 源与渲染结果，抽取时只能取其中一份。第三段补充：正文长度需要达到抓取器的有效阈值，否则会被当成抽取失败。</textarea>
  <div class="js-message-html">
    <h1>标题</h1>
    <p>这是 markdown 源文里的正文段落，它不应该和渲染结果重复出现两遍。这段文字同样写长一些，确保渲染后的正文容器达到最小文本量要求。第二段继续说：论坛帖子同时保存 Markdown 源与渲染结果，抽取时只能取其中一份。第三段补充：正文长度需要达到抓取器的有效阈值，否则会被当成抽取失败。</p>
  </div>
  <div class="text-right text-muted small font-italic">最后于 2026-9-27 20:37 被wx_欧西编辑 ，原因：</div>
</div></div></main>
</body></html>"""

KX_CODE_CIPHER = (
    'f29K9s2c8@1M7q4)9K6b7g2)9J5c8W2)9J5c8U0p5J5y4#2)9J5k6e0m8Q4x3X3f1H3i4K6u0W2x3g2)9K6b7e0R3H3x3o6m8'
    'Q4x3V1k6$3x3g2)9J5c8X3y4Z5j5i4c8Q4x3V1k6U0L8$3#2H3L8r3g2@1K9h3!0F1M7H3`.`.'
)
KX_CODE_HTML = f"""<!doctype html><html><body>
<main><div class="message message_rich_type">
  <p>这是文章正文的第一段，用来验证代码块里的加密地址也能被还原，并且不影响普通段落。</p>
  <pre>[api] API端点：{KX_CODE_CIPHER}</pre>
</div></main>
</body></html>"""

INNER_BODY_HTML = """<!doctype html><html><body>
<main>
  <div class="article-body">
    <p>这是文章正文的第一段，内容需要足够长，才能在容器候选里通过最小文本量检查，并证明内层正文优先于外层 main。</p>
    <p>这是文章正文的第二段，评论区与侧栏应该被排除在外，不能混进文章正文里。</p>
  </div>
  <aside class="comments">
    <p>评论区内容一：这条评论很长，但它不是文章正文，不应该出现在抽取结果里。</p>
    <p>评论区内容二：这条评论也很长，同样不应该出现在抽取结果里。</p>
  </aside>
</main>
</body></html>"""


@unittest.skipUnless(HAS_DEPS, "需要安装 requirements.txt 依赖")
class FulltextPairTest(unittest.TestCase):
    def test_text_and_html_share_one_extraction(self):
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, text_source, content_html, html_source = (
                ft.extract_text_and_html_cascade(HTML, "https://example.com/a"))
            text_only, _ = ft.extract_text_cascade(HTML)
            html_only, _ = ft.extract_html_cascade(HTML, "https://example.com/a")

        self.assertIn("第一段正文", text)
        self.assertIn("加粗", text)
        self.assertNotIn("首页 产品", text)
        self.assertNotIn("版权所有", text)
        self.assertIn("<p>", content_html)
        self.assertIn("第一段正文", content_html)
        self.assertEqual(text_source, "custom")
        self.assertEqual(html_source, "custom")
        self.assertEqual(text, text_only)
        self.assertEqual(content_html, html_only)

    def test_kanxue_forum_chrome_and_encrypted_link(self):
        """看雪帖子：只留正文，解码 <mark class="encrypted"> 链接。"""
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, _, content_html, _ = ft.extract_text_and_html_cascade(
                KANXUE_HTML, "https://bbs.kanxue.com/thread-1.htm")

        self.assertIn("这是一段足够长的真实正文", text)
        self.assertIn(KX_URL, text)
        for noise in ("他的文章", "关于我们", "企业服务", "最新回复",
                      "最后于", "elink@", "K9s2c8"):
            self.assertNotIn(noise, text)
        self.assertIn(f'<a href="{KX_URL}"', content_html)
        self.assertNotIn("elink@", content_html)
        self.assertNotIn("K9s2c8", content_html)

    def test_kanxue_markdown_textarea_not_duplicated(self):
        """markdown 帖的隐藏 textarea 不应与渲染后的 div 重复。"""
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, _, content_html, _ = ft.extract_text_and_html_cascade(
                KANXUE_MARKDOWN_HTML, "https://bbs.kanxue.com/thread-2.htm")

        self.assertEqual(text.count("这是 markdown 源文里的正文段落"), 1)
        self.assertEqual(content_html.count("这是 markdown 源文里的正文段落"), 1)
        self.assertNotIn("最后于", text)
        self.assertNotIn("最后于", content_html)

    def test_kanxue_cipher_in_code_block(self):
        """<pre> 代码块里的密文也要还原为可读地址。"""
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, _, content_html, _ = ft.extract_text_and_html_cascade(
                KX_CODE_HTML, "https://bbs.kanxue.com/thread-3.htm")

        self.assertIn("http://127.0.0.1:8000/v1/chat/completions", text)
        self.assertIn("http://127.0.0.1:8000/v1/chat/completions", content_html)
        self.assertNotIn("K9s2c8", text)
        self.assertNotIn("K9s2c8", content_html)

    def test_inner_article_body_preferred_over_main(self):
        """<main> 同时包正文与评论时，正文占比够大就以内层为准。"""
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, _, _, _ = ft.extract_text_and_html_cascade(
                INNER_BODY_HTML, "https://example.com/post")

        self.assertIn("这是文章正文的第一段", text)
        self.assertNotIn("评论区内容一", text)

    def test_html_comments_never_reach_body(self):
        """被注释掉的旧模板（面包屑/阅读数）不应出现在文本与 HTML 里。"""
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, _, content_html, _ = ft.extract_text_and_html_cascade(
                COMMENT_NOISE_HTML, "https://example.com/a")

        self.assertIn("这是正文第一段", text)
        for noise in ("location", "观点观察", "首页", "&lt;"):
            self.assertNotIn(noise, text)
            self.assertNotIn(noise, content_html)

    def test_source_content_selector_excludes_sidebar(self):
        """信源指定正文选择器时，右栏热门文章与标题/标签栏都不进正文。"""
        with mock.patch.object(ft, "_fallback_enabled", return_value=False):
            text, _, content_html, _ = ft.extract_text_and_html_cascade(
                DWCON_LIKE_HTML, "https://www.dwcon.cn/post/1",
                "示例文章标题", "#detail > div.detail")

        self.assertIn("这是文章正文的第一段", text)
        self.assertIn("<table>", content_html)
        for noise in ("热门文章", "侧栏文章一", "示例文章标题", "1天前", "28天前"):
            self.assertNotIn(noise, text)
            self.assertNotIn(noise, content_html)


class FulltextGateTest(unittest.TestCase):
    def test_truncated_summary_tail_triggers_fetch(self):
        self.assertTrue(ft._summary_looks_truncated("很长的摘要" * 40 + "..."))
        self.assertTrue(ft._summary_looks_truncated("摘要内容" * 30 + "阅读原文"))
        self.assertTrue(ft._summary_looks_truncated("summary text " * 20 + "Read more"))
        self.assertFalse(ft._summary_looks_truncated("正常结尾的摘要。" * 40))
        self.assertFalse(ft._summary_looks_truncated("短"))

    def test_replace_guard_requires_clearly_longer_body(self):
        self.assertFalse(ft._should_replace_summary("旧摘要" * 100, "新正文" * 40))
        self.assertFalse(ft._should_replace_summary("旧摘要" * 60, "新正文" * 60))
        self.assertTrue(ft._should_replace_summary("旧摘要" * 40, "新正文" * 80))
        self.assertFalse(ft._should_replace_summary("", "短"))
        self.assertTrue(ft._should_replace_summary("", "正文" * 120))

    def test_challenge_page_is_rejected_even_with_html_marker(self):
        html = ("<html><head><title>Just a moment...</title></head>"
                "<body><script src='/cdn-cgi/challenge-platform/x.js'></script>"
                "<p>Checking your browser</p></body></html>")
        with mock.patch.object(ft, "_fallback_enabled", return_value=False), \
                mock.patch.object(ft, "safe_get") as get:
            get.return_value = mock.Mock(
                text=html, url="https://example.com/p", truncated=False,
                header=lambda name, default="": "text/html")
            body, _, status, _, _ = ft.fetch_article_content(
                "https://example.com/p", "t")
        self.assertIsNone(body)
        self.assertEqual(status, "challenge_page")

    def test_wayback_fallback_off_by_default(self):
        with mock.patch.object(ft, "_fallback_enabled", return_value=False), \
                mock.patch.object(ft, "_wayback_enabled", return_value=False), \
                mock.patch.object(ft, "safe_get", side_effect=TimeoutError("t")) as get:
            body, _, status, _, _ = ft.fetch_article_content(
                "https://example.com/p", "t")
        self.assertIsNone(body)
        self.assertEqual(status, "error:TimeoutError")
        self.assertEqual(get.call_count, 1)

    def test_wayback_fallback_extracts_snapshot(self):
        article = ("<html><body><article><h1>标题</h1>" +
                   "<p>" + "这是来自互联网档案馆快照的正文段落。" * 20 + "</p>" +
                   "</article></body></html>")
        avail = mock.Mock(text='{"archived_snapshots":{"closest":' +
                          '{"available":true,"url":' +
                          '"http://web.archive.org/web/2026/https://example.com/p"}}}')
        snap = mock.Mock(text=article, url="https://web.archive.org/web/2026/https://example.com/p",
                         truncated=False,
                         header=lambda name, default="": "text/html")
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            if url.startswith("https://archive.org/wayback/available"):
                return avail
            if url.startswith("https://web.archive.org/"):
                return snap
            raise TimeoutError("direct blocked")

        with mock.patch.object(ft, "_fallback_enabled", return_value=False), \
                mock.patch.object(ft, "_wayback_enabled", return_value=True), \
                mock.patch.object(ft, "safe_get", side_effect=fake_get):
            body, _, status, _, _ = ft.fetch_article_content(
                "https://example.com/p", "标题")
        self.assertTrue(body and "互联网档案馆快照" in body)
        self.assertEqual(status, "wayback_ok")
        self.assertEqual(len(calls), 3)
        self.assertIn("https%3A%2F%2Fexample.com%2Fp", calls[1])
        self.assertTrue(calls[2].startswith("https://web.archive.org/"))
