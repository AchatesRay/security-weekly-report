#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台 AI 摘要效果对比页的数据组装与反馈统计测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

import config_server as cs


class SummaryCompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.state = self.data / "state"
        self.state.mkdir(parents=True)
        self.patchers = [
            mock.patch.object(cs, "_DATA_DIR", self.data),
            mock.patch.object(cs, "_STATE_DIR", self.state),
        ]
        for patcher in self.patchers:
            patcher.start()

    def tearDown(self):
        for patcher in self.patchers:
            patcher.stop()
        self.tmp.cleanup()

    def _write_items(self, items):
        (self.data / "classified_items.json").write_text(
            json.dumps(items, ensure_ascii=False), encoding="utf-8")

    def _write_feedback(self, rows):
        (self.state / "ai_feedback.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
            encoding="utf-8")

    def test_shadow_and_on_modes_are_both_compared(self):
        self._write_items([
            {"item_id": "a", "title": "甲", "filter_decision": "accepted",
             "confidence_score": 90, "ai_summary": "规则摘要甲",
             "ai_summary_shadow": {"summary": "AI摘要甲", "confidence": 0.8,
                                   "evidence": [{"quote": "证据甲"}]}},
            {"item_id": "b", "title": "乙", "filter_decision": "review",
             "confidence_score": 70, "ai_summary_extractive": "规则摘要乙",
             "ai_summary_kind": "ai_rewrite", "ai_summary": "AI摘要乙",
             "ai_summary_confidence": 0.7,
             "ai_summary_evidence": [{"quote": "证据乙"}]},
            {"item_id": "c", "title": "丙", "filter_decision": "filtered",
             "ai_summary": "规则", "ai_summary_shadow": {"summary": "AI"}},
        ])
        payload = cs._summary_compare_payload()
        self.assertEqual(payload["count"], 2)
        by_id = {x["item_id"]: x for x in payload["items"]}
        self.assertEqual(by_id["a"]["mode"], "shadow")
        self.assertEqual(by_id["a"]["rule_summary"], "规则摘要甲")
        self.assertEqual(by_id["a"]["ai_summary"], "AI摘要甲")
        self.assertEqual(by_id["a"]["evidence"], ["证据甲"])
        self.assertEqual(by_id["b"]["mode"], "on")
        self.assertEqual(by_id["b"]["rule_summary"], "规则摘要乙")
        self.assertEqual(by_id["b"]["ai_summary"], "AI摘要乙")

    def test_feedback_stats_and_latest_choice(self):
        self._write_items([
            {"item_id": "a", "title": "甲", "filter_decision": "accepted",
             "ai_summary": "规则", "ai_summary_shadow": {"summary": "AI"}},
        ])
        self._write_feedback([
            {"item_id": "a", "action": "summary_ai", "ts": "2026-12-17T09:00:00"},
            {"item_id": "a", "action": "summary_fact", "ts": "2026-12-17T09:01:00"},
            {"item_id": "x", "action": "summary_rule", "ts": "2026-12-17T09:02:00"},
            {"item_id": "y", "action": "summary_same", "ts": "2026-12-17T09:03:00"},
            {"item_id": "z", "action": "accept", "ts": "2026-12-17T09:04:00"},
        ])
        payload = cs._summary_compare_payload()
        stats = payload["stats"]
        # 同一篇 a 先后选过 AI 更好、有事实错误，只按最新一次计数。
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["ai_better"], 0)
        self.assertEqual(stats["rule_better"], 1)
        self.assertEqual(stats["same"], 1)
        self.assertEqual(stats["factual_error"], 1)
        self.assertEqual(stats["ai_win_rate"], 0.0)
        self.assertEqual(stats["factual_error_rate"], round(1 / 3, 4))
        self.assertEqual(payload["items"][0]["feedback"]["choice"], "factual_error")
        self.assertEqual(stats["rated"], 1)

    def test_empty_when_no_classified_items(self):
        payload = cs._summary_compare_payload()
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["stats"]["candidates"], 0)

    def test_compare_page_and_public_route(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in ('data-tab="compare"', 'id="tab-compare"',
                      "/api/config/ai_compare", "aiCompareFeedback",
                      "compare-grid"):
            self.assertIn(token, html)
        handler = cs.ConfigHandler.__new__(cs.ConfigHandler)
        handler.public_only = True
        self.assertFalse(handler._public_route_allowed(
            "GET", "/api/config/ai_compare"))
        self.assertFalse(handler._public_route_allowed(
            "POST", "/api/config/ai_feedback"))


if __name__ == "__main__":
    unittest.main()
