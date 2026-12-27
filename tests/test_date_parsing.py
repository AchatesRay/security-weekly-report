#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日期解析回归测试：看雪列表页「・2026-9-28 12:26」这一类文本。

运行::

    python -m unittest tests.test_date_parsing -v
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.utils import parse_datetime_utc  # noqa: E402
from pipeline.utils.scraper import _normalize_date_text, extract_articles  # noqa: E402


class ParseDatetimeUtcTest(unittest.TestCase):
    def test_kanxue_list_datetime_with_leading_mark(self):
        self.assertEqual(
            parse_datetime_utc("・2026-9-28 12:26"),
            datetime(2026, 9, 28, 12, 26),
        )

    def test_unpadded_datetime_without_mark(self):
        self.assertEqual(
            parse_datetime_utc("2026-9-28 12:26"),
            datetime(2026, 9, 28, 12, 26),
        )

    def test_unpadded_date_only(self):
        self.assertEqual(parse_datetime_utc("2026-9-28"), datetime(2026, 9, 28))

    def test_existing_formats_unchanged(self):
        self.assertEqual(
            parse_datetime_utc("2026-12-26T12:26:00Z"),
            datetime(2026, 12, 26, 12, 26),
        )
        self.assertEqual(
            parse_datetime_utc("2026年10月12日"),
            datetime(2026, 10, 12),
        )
        self.assertEqual(
            parse_datetime_utc("2026-06-22"),
            datetime(2026, 6, 22),
        )
        self.assertIsNone(parse_datetime_utc(""))
        self.assertIsNone(parse_datetime_utc("not a date"))


class ScraperDateTest(unittest.TestCase):
    HTML = """
    <table>
      <tr class="thread">
        <td class="td-subject">
          <div class="subject">
            <a href="user-home-1.htm">wx_欧西</a>
            <a href="thread-293082.htm">[原创]实战：我用AI安全平台对大模型做了一轮红队测试</a>
            <span class="date hidden-sm hidden-md">・2026-9-28 12:26</span>
          </div>
        </td>
      </tr>
    </table>
    """

    def test_normalize_strips_leading_mark(self):
        self.assertEqual(
            _normalize_date_text("・2026-9-28 12:26"), "2026-9-28 12:26"
        )

    def test_extract_articles_published_date_is_parseable(self):
        source = {
            "name": "看雪论坛 AI 安全",
            "url": "https://bbs.kanxue.com/forum-170.htm",
            "type": "scraper",
            "scraper_config": {
                "article_selector": "tr.thread",
                "title_selector": "td.td-subject div.subject > a:nth-of-type(2)",
                "summary_selector": "td.td-subject div.subject > a:nth-of-type(2)",
                "link_selector": "td.td-subject div.subject > a:nth-of-type(2)",
                "link_base": "https://bbs.kanxue.com/",
            },
        }
        items = extract_articles(source, self.HTML)
        self.assertEqual(len(items), 1)
        self.assertEqual(
            parse_datetime_utc(items[0]["published_date"]),
            datetime(2026, 9, 28, 12, 26),
        )


if __name__ == "__main__":
    unittest.main()
