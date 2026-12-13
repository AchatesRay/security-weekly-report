"""feed cache 的可选 gzip 与旧明文缓存兼容测试。"""

import tempfile
import unittest
from pathlib import Path

try:
    import httpx  # noqa: F401
    from pipeline.steps import fetcher
    HAS_DEPS = True
except Exception:  # pragma: no cover - 本地缺少 requirements.txt 依赖
    HAS_DEPS = False


@unittest.skipUnless(HAS_DEPS, "需要安装 requirements.txt 依赖")
class FeedCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = fetcher.FEED_CACHE_DIR
        self.old_gzip = fetcher.FEED_CACHE_GZIP
        fetcher.FEED_CACHE_DIR = Path(self.tmp.name)

    def tearDown(self):
        fetcher.FEED_CACHE_DIR = self.old_dir
        fetcher.FEED_CACHE_GZIP = self.old_gzip
        self.tmp.cleanup()

    def test_gzip_roundtrip_and_legacy_removed(self):
        fetcher.FEED_CACHE_GZIP = True
        text = "<rss><channel><title>中文缓存</title></channel></rss>"
        legacy = fetcher._legacy_feed_cache_path("示例源")
        legacy.write_text("old", encoding="utf-8")

        fetcher._write_feed_cache("示例源", text)

        self.assertEqual(fetcher._feed_cache_path("示例源").suffix, ".gz")
        self.assertTrue(fetcher._has_feed_cache("示例源"))
        self.assertEqual(fetcher._read_feed_cache("示例源"), text)
        self.assertFalse(legacy.exists())

    def test_reads_existing_plain_xml_cache(self):
        fetcher.FEED_CACHE_GZIP = True
        text = "<rss>legacy</rss>"
        fetcher._legacy_feed_cache_path("旧源").write_text(text, encoding="utf-8")
        self.assertEqual(fetcher._read_feed_cache("旧源"), text)

    def test_api_result_refreshes_existing_cache(self):
        fetcher.FEED_CACHE_GZIP = True
        fetcher._write_feed_cache("API 源", '{"old": 1}')
        self.assertTrue(fetcher._has_feed_cache("API 源"))

        result = {"type": "api", "xml_text": '{"new": 2}'}
        self.assertTrue(fetcher._should_write_feed_cache("API 源", result))
        if fetcher._should_write_feed_cache("API 源", result):
            fetcher._write_feed_cache("API 源", result["xml_text"])
        self.assertEqual(fetcher._read_feed_cache("API 源"), '{"new": 2}')

    def test_rss_result_keeps_existing_cache(self):
        fetcher.FEED_CACHE_GZIP = True
        fetcher._write_feed_cache("RSS 源", "<rss>old</rss>")
        result = {"type": "rss", "xml_text": "<rss>new</rss>"}
        self.assertFalse(fetcher._should_write_feed_cache("RSS 源", result))
        self.assertEqual(fetcher._read_feed_cache("RSS 源"), "<rss>old</rss>")

    def test_missing_cache_is_written_for_any_type(self):
        fetcher.FEED_CACHE_GZIP = True
        self.assertTrue(fetcher._should_write_feed_cache(
            "未缓存源", {"type": "rss", "xml_text": "<rss>first</rss>"}))

    def test_migrates_all_plain_caches(self):
        fetcher.FEED_CACHE_GZIP = True
        plain = fetcher._legacy_feed_cache_path("待迁移")
        plain.write_text("<rss>migrate</rss>", encoding="utf-8")
        self.assertEqual(fetcher._migrate_feed_cache_to_gzip(), 1)
        self.assertFalse(plain.exists())
        self.assertEqual(fetcher._read_feed_cache("待迁移"), "<rss>migrate</rss>")
