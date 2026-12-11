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
