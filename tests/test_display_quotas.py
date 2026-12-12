#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上屏配额语义测试：0 = 不限（2026-12-12 放开上屏数量）。

运行::

    python -m unittest tests.test_display_quotas -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.steps.report_generator import _pick_with_quotas  # noqa: E402


def _item(i: int, source: str = "源A", series: bool = False) -> dict:
    return {
        "item_id": f"id-{i}",
        "title": f"条目 {i}",
        "source_name": source,
        "raw_score": 200 - i,
        "series_hit": series,
    }


class DisplayQuotaTest(unittest.TestCase):
    def test_zero_total_returns_everything(self):
        items = [_item(i) for i in range(10)]
        out = _pick_with_quotas(
            items, max_total=0, max_per_source=0,
            max_series_per_source=0, fresh_quota=0)
        self.assertEqual(len(out), 10)

    def test_zero_per_source_returns_everything(self):
        items = [_item(i, source="高产源") for i in range(10)]
        out = _pick_with_quotas(
            items, max_total=0, max_per_source=0,
            max_series_per_source=0, fresh_quota=0)
        self.assertEqual(len(out), 10)

    def test_zero_series_limit_keeps_series_items(self):
        items = [_item(i, series=True) for i in range(5)]
        out = _pick_with_quotas(
            items, max_total=0, max_per_source=0,
            max_series_per_source=0, fresh_quota=0)
        self.assertEqual(len(out), 5)

    def test_explicit_limits_still_apply(self):
        items = [_item(i, source="高产源") for i in range(10)]
        out = _pick_with_quotas(
            items, max_total=5, max_per_source=8,
            max_series_per_source=1, fresh_quota=0)
        self.assertEqual(len(out), 5)
        out = _pick_with_quotas(
            items, max_total=0, max_per_source=3,
            max_series_per_source=1, fresh_quota=0)
        self.assertEqual(len(out), 3)

    def test_series_limit_still_applies_when_set(self):
        items = [_item(i, series=True) for i in range(5)]
        out = _pick_with_quotas(
            items, max_total=0, max_per_source=0,
            max_series_per_source=1, fresh_quota=0)
        self.assertEqual(len(out), 1)


if __name__ == "__main__":
    unittest.main()
