#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机配置只读校验的回归：真实配置通过，坏 YAML 必须报失败。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

try:
    import config_cli
except ImportError:  # pragma: no cover - 缺依赖时跳过
    config_cli = None


@unittest.skipUnless(config_cli is not None, "需要安装 requirements.txt 依赖")
class ConfigCLITest(unittest.TestCase):
    def test_check_reports_ok(self):
        self.assertEqual(config_cli.cmd_check(None), 0)

    def test_check_fails_on_broken_yaml(self):
        original = config_cli.SOURCES_PATH
        with tempfile.TemporaryDirectory() as td:
            broken = Path(td) / "sources.yaml"
            broken.write_text("sources: [", encoding="utf-8")
            config_cli.SOURCES_PATH = broken
            try:
                self.assertEqual(config_cli.cmd_check(None), 1)
            finally:
                config_cli.SOURCES_PATH = original


if __name__ == "__main__":
    unittest.main()
