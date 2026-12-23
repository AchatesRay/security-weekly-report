#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台翻译页必须显示真实渠道，而不是写死的“腾讯云 TMT”。

2026-12-12 实测：settings.translate.provider 早已是 baidu，生产运行记录
也是“百度翻译”，但后台翻译页把“腾讯云 TMT”写死在 HTML 里，且没有渠道
开关。这里锁定三件事：页面读配置、页面可切换渠道、后端有只读运行状态接口。
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConfigTranslateTabTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        self.server = (ROOT / "server/config_server.py").read_text(encoding="utf-8")

    def test_translate_tab_reads_provider_from_settings(self):
        self.assertIn('id="translateProviderBadge"', self.html)
        self.assertIn("function renderTranslateProvider", self.html)
        self.assertIn("function providerLabel", self.html)

    def test_translate_tab_only_offers_baidu(self):
        self.assertIn('id="translateProvider"', self.html)
        self.assertIn('<option value="baidu">百度翻译</option>', self.html)
        self.assertNotIn('value="tencent"', self.html)
        self.assertNotIn("腾讯云 TMT</option>", self.html)
        self.assertIn("var provider = 'baidu';", self.html)

    def test_no_tencent_credential_fields_or_badge(self):
        self.assertNotIn("cred_tmt_secret_id", self.html)
        self.assertNotIn("cred_tmt_secret_key", self.html)
        self.assertNotIn(">腾讯云 TMT</span>", self.html)
        self.assertNotIn("tmt_secret_id", self.server)
        self.assertNotIn("tmt_secret_key", self.server)

    def test_legacy_tencent_provider_normalizes_to_baidu(self):
        import sys
        sys.path.insert(0, str(ROOT / "server"))
        import config_server as cs
        cfg = {"translate": {"provider": "tencent", "fields": ["title"]}}
        out = cs.sanitize_settings(cfg)
        self.assertEqual(out["translate"]["provider"], "baidu")
        with self.assertRaises(cs.ConfigValidationError):
            cs.sanitize_settings({"translate": {"provider": "other"}})

    def test_translator_only_supports_baidu(self):
        from pipeline.steps import translator
        self.assertEqual(set(translator.PROVIDERS), {"baidu"})
        self.assertEqual(translator.DEFAULT_PROVIDER, "baidu")
        self.assertFalse(hasattr(translator, "_call_tencent_translate"))

    def test_translation_status_endpoint_exists(self):
        self.assertIn('"/api/config/translation_status"', self.server)
        self.assertIn("def _get_translation_status", self.server)
        self.assertIn("translation_status.json", self.server)


if __name__ == "__main__":
    unittest.main()
