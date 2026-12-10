#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机配置 CLI：改字段时保留信源块扩展内容。"""

from __future__ import annotations

import argparse
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "server"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import config_cli
except ModuleNotFoundError:  # 本地缺运行依赖时跳过
    config_cli = None


@unittest.skipUnless(config_cli is not None, "需要安装 requirements.txt 依赖")
class ConfigCLITest(unittest.TestCase):
    def test_set_field_preserves_extras_and_comments(self):
        block = [
            "- name: Demo",
            "  group: 安全厂商",
            "  # 说明：保留这一行",
            "  url: https://example.com/feed",
            "  type: rss",
            "  language: en",
            "  enabled: true",
            "  timeout: 180",
            "  scraper_config:",
            "    article_selector: article",
            "",
        ]
        config_cli._set_field(block, "enabled", "false")
        config_cli._set_field(block, "schedule", "weekly")
        joined = "\n".join(block)
        self.assertIn("enabled: false", joined)
        self.assertIn("schedule: weekly", joined)
        self.assertIn("# 说明：保留这一行", joined)
        self.assertIn("timeout: 180", joined)
        self.assertIn("scraper_config:", joined)

    def test_source_command_preserves_schedule_and_extras(self):
        sample = """sources:
- name: Demo
  group: 安全厂商
  url: https://example.com/feed
  type: rss
  language: en
  enabled: true
  timeout: 180
  scraper_config:
    article_selector: article
- name: Other
  group: 安全媒体
  url: https://example.org/feed
  type: rss
  language: en
  enabled: true
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "source_config.yaml"
            path.write_text(sample, encoding="utf-8")
            old = config_cli.SOURCES_PATH
            config_cli.SOURCES_PATH = path
            try:
                args = argparse.Namespace(
                    name="Demo", enable=False, disable=False, schedule="weekly")
                self.assertEqual(config_cli.cmd_source(args), 0)
                text = path.read_text(encoding="utf-8")
                self.assertIn("schedule: weekly", text)
                self.assertIn("timeout: 180", text)
                self.assertIn("scraper_config:", text)
                self.assertIn("- name: Other", text)
                # 恢复 daily 应删除 schedule，但其他扩展字段仍在
                args = argparse.Namespace(
                    name="Demo", enable=False, disable=False, schedule="daily")
                self.assertEqual(config_cli.cmd_source(args), 0)
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("schedule: weekly", text)
                self.assertIn("timeout: 180", text)
            finally:
                config_cli.SOURCES_PATH = old


if __name__ == "__main__":
    unittest.main()
