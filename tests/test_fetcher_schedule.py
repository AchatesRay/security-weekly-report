#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""观察名单（schedule: weekly）到期判定单测。"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta

try:
    from pipeline.steps import fetcher
except ModuleNotFoundError:  # 本地未装运行依赖时跳过，远端 venv 会跑
    fetcher = None


@unittest.skipUnless(fetcher is not None, "需要安装 requirements.txt 依赖")
class FetcherScheduleTest(unittest.TestCase):
    def test_daily_source_is_always_due(self):
        self.assertEqual(fetcher._source_interval_days({}), 0)
        due, reason = fetcher._source_due({}, {"name": "daily"})
        self.assertTrue(due)
        self.assertEqual(reason, "")

    def test_weekly_without_last_success_is_due(self):
        due, _ = fetcher._source_due(
            {}, {"name": "weekly", "schedule": "weekly"})
        self.assertTrue(due)

    def test_weekly_recent_success_waits(self):
        now = datetime(2026, 12, 10, 8, 0, 0)
        health = {"weekly": {"last_success": (
            now - timedelta(days=6, hours=23)).isoformat()}}
        due, reason = fetcher._source_due(
            health, {"name": "weekly", "schedule": "weekly"}, now=now)
        self.assertFalse(due)
        self.assertIn("观察名单", reason)

    def test_weekly_old_success_is_due(self):
        now = datetime(2026, 12, 10, 8, 0, 0)
        health = {"weekly": {"last_success": (
            now - timedelta(days=7, seconds=1)).isoformat()}}
        due, _ = fetcher._source_due(
            health, {"name": "weekly", "schedule": "weekly"}, now=now)
        self.assertTrue(due)

    def test_invalid_last_success_does_not_block_forever(self):
        due, _ = fetcher._source_due(
            {"weekly": {"last_success": "not-a-date"}},
            {"name": "weekly", "schedule": "weekly"})
        self.assertTrue(due)


if __name__ == "__main__":
    unittest.main()
