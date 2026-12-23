"""RSS/Atom 容错解析工具测试：噪声修复、大源截断、回退全量、不改原输入。"""

import unittest
from unittest import mock

from pipeline.utils import feed_xml


def _rss(n, pad=""):
    items = "".join(
        f"<item><title>标题{i}</title><link>https://example.com/{i}?a=1&b=2</link>"
        f"<description><![CDATA[正文 {i} & 内容]]></description>"
        f"<pubDate>Mon, 22 Dec 2026 08:00:00 GMT</pubDate>"
        f"<extra>{pad}</extra></item>"
        for i in range(n))
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'
            f"<channel><title>测试源</title>{items}</channel></rss>")


class FeedXmlTest(unittest.TestCase):
    def test_repairs_bare_amp_and_unknown_entities_outside_cdata(self):
        raw = ("<rss><channel><item><title>A & B &nbsp; &bogus;</title>"
               "<description><![CDATA[x & y &nbsp;]]></description>"
               "<link>https://e.com/?a=1&b=2</link></item></channel></rss>")
        feed = feed_xml.parse_feed(raw)
        self.assertEqual(len(feed.entries), 1)
        title = feed.entries[0].title
        self.assertIn("A & B", title)
        self.assertIn("bogus", title)
        self.assertIn("x & y &nbsp;", feed.entries[0].description)

    def test_strips_leading_junk_control_chars_and_trailing_garbage(self):
        raw = ("\ufeff\nWarning: junk before xml\n"
               "<rss><channel><item><title>ok\x01title</title></item>"
               "</channel></rss>\nTRAILING GARBAGE <not-xml>")
        feed = feed_xml.parse_feed(raw)
        self.assertEqual(len(feed.entries), 1)
        self.assertIn("oktitle", feed.entries[0].title)

    def test_small_feed_is_not_truncated_and_input_unchanged(self):
        raw = _rss(5)
        before = raw
        feed = feed_xml.parse_feed(raw, truncate_bytes=10_000_000)
        self.assertEqual(len(feed.entries), 5)
        self.assertEqual(raw, before)

    def test_large_feed_truncates_to_first_n_complete_entries(self):
        raw = _rss(120, pad="x" * 60)
        before = raw
        feed = feed_xml.parse_feed(raw, truncate_bytes=2000, max_entries=12)
        self.assertEqual(len(feed.entries), 12)
        self.assertEqual(feed.entries[0].title, "标题0")
        self.assertEqual(feed.entries[-1].title, "标题11")
        self.assertEqual(raw, before)
        self.assertEqual(feed.get("_qagent_truncated_entries"), 12)

    def test_atom_feed_truncation_closes_feed_root(self):
        entries = "".join(
            f"<entry><title>T{i}</title><id>tag:e.com,{i}</id>"
            f"<updated>2026-12-22T00:00:00Z</updated>"
            f"<link href='https://example.com/{i}'/></entry>"
            for i in range(30))
        raw = f"<feed xmlns='http://www.w3.org/2005/Atom'>{entries}</feed>"
        feed = feed_xml.parse_feed(raw, truncate_bytes=1000, max_entries=5)
        self.assertEqual(len(feed.entries), 5)

    def test_fallback_to_full_when_truncated_parse_yields_nothing(self):
        raw = _rss(30, pad="x" * 80)
        with mock.patch.object(feed_xml, "truncate_feed_xml",
                               return_value=("<rss><channel></channel></rss>", 5)):
            feed = feed_xml.parse_feed(raw, truncate_bytes=1000, max_entries=5)
        self.assertEqual(len(feed.entries), 30)

    def test_empty_input_returns_empty_feed(self):
        feed = feed_xml.parse_feed("")
        self.assertEqual(len(feed.entries), 0)


if __name__ == "__main__":
    unittest.main()
