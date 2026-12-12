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
        self.assertIn("provider === 'tencent'", self.html)

    def test_translate_tab_can_switch_provider(self):
        self.assertIn('id="translateProvider"', self.html)
        self.assertIn('<option value="baidu">百度翻译</option>', self.html)
        self.assertIn('<option value="tencent">腾讯云 TMT</option>', self.html)
        self.assertIn("provider: provider", self.html)

    def test_no_hardcoded_tencent_badge(self):
        self.assertNotIn(">腾讯云 TMT</span>", self.html)

    def test_translation_status_endpoint_exists(self):
        self.assertIn('"/api/config/translation_status"', self.server)
        self.assertIn("def _get_translation_status", self.server)
        self.assertIn("translation_status.json", self.server)


if __name__ == "__main__":
    unittest.main()
