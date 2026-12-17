#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 后台配置、报告综述与增强段行为测试。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

try:
    import config_server as cs
except Exception:  # pragma: no cover
    cs = None

from pipeline.ai import tasks
from pipeline.steps.report_generator import build_report_manifest


def _cfg(task, mode="on", shadow=False):
    return {"enabled": True, "api_key": "sk-test", "shadow_mode": shadow,
            "tasks": {task: mode}, "concurrency": 2,
            "max_input_chars": 8000,
            "thresholds": {"review_min": 50, "review_max": 85,
                           "dedup_auto_merge": 0.9, "dedup_max_pairs": 150,
                           "quality_mark_below": 70}}


@unittest.skipUnless(cs is not None, "需要后台依赖")
class BackendAIConfigTest(unittest.TestCase):
    def test_ai_section_survives_sanitize(self):
        cfg = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
        clean = cs.sanitize_settings(cfg)
        self.assertIn("ai", clean)
        self.assertFalse(clean["ai"]["enabled"])
        self.assertNotIn("api_key", clean["ai"])

    def test_bad_task_mode_rejected(self):
        cfg = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
        cfg["ai"]["tasks"]["summary"] = "sometimes"
        with self.assertRaises(cs.ConfigValidationError):
            cs.sanitize_settings(cfg)

    def test_html_has_ai_and_review_tabs(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in ('data-tab="ai"', 'data-tab="review"',
                      "/api/config/ai_status", "/api/config/ai_review",
                      "saveAISettings", "loadAIReview"):
            self.assertIn(token, html)


class DigestManifestTest(unittest.TestCase):
    def test_digest_is_published_only_when_present(self):
        items = [{"item_id": "a", "title": "甲", "category": "① AI/LLM 安全",
                  "source_name": "源", "url": "https://x"}]
        base = build_report_manifest(items, [], {items[0]["category"]: items},
                                     {items[0]["category"]: 0}, "2026-12-16",
                                     "2026-12-16 08:00:00")
        self.assertNotIn("digest", base)
        with_digest = build_report_manifest(
            items, [], {items[0]["category"]: items},
            {items[0]["category"]: 0}, "2026-12-16",
            "2026-12-16 08:00:00", {"headline": "标题", "bullets": []})
        self.assertIn("digest", with_digest)


class SidecarTaskTest(unittest.TestCase):
    def _item(self, iid="a"):
        return {"item_id": iid, "title": "测试 " + iid, "source_name": "源",
                "category": "② 威胁情报与攻防对抗", "filter_decision": "accepted",
                "confidence_score": 70, "summary": "摘要",
                "full_body": ("正文内容" * 120),
                "content_html": "<p>" + ("正文内容" * 200) + "</p>"}

    def test_review_category_quality_write_advice(self):
        item = self._item()
        with mock.patch.object(tasks, "chat_json", return_value={
                "verdict": "exclude", "confidence": 0.8,
                "reason": "内容过浅", "evidence": [], "risk": "可能误判"}):
            stats = tasks.run_reviews([item], _cfg("review"))
        self.assertEqual(stats["applied"], 1)
        self.assertEqual(item["ai_review"]["verdict"], "exclude")

        with mock.patch.object(tasks, "chat_json", return_value={
                "items": [{"id": "a", "category": "① AI/LLM 安全",
                           "confidence": 0.9, "reason": "明显是 AI"}]}):
            stats = tasks.run_categories([item], _cfg("category"))
        self.assertEqual(stats["applied"], 1)
        self.assertFalse(item["ai_category"]["agrees"])

        with mock.patch.object(tasks, "chat_json", return_value={
                "score": 92, "issues": [], "suggested_selector": ""}):
            stats = tasks.run_quality([item], _cfg("quality"))
        self.assertEqual(stats["applied"], 1)
        self.assertEqual(item["content_quality"]["score"], 92)

    def test_dedup_merges_only_when_on(self):
        a, b = self._item("a"), self._item("b")
        response = {"same_event": True, "confidence": 0.95,
                    "reason": "同一事件", "representative": "A"}
        with mock.patch.object(tasks, "_dedup_pairs",
                               return_value=[(a, b, 6)]), \
                mock.patch.object(tasks, "chat_json", return_value=response):
            stats = tasks.run_dedup([a, b], _cfg("dedup", shadow=True))
        self.assertEqual(stats["merged"], 0)
        self.assertEqual(len([a, b]), 2)
        self.assertTrue(a.get("dedup_ai"))

        a, b = self._item("a"), self._item("b")
        with mock.patch.object(tasks, "_dedup_pairs",
                               return_value=[(a, b, 6)]), \
                mock.patch.object(tasks, "chat_json", return_value=response):
            stats = tasks.run_dedup([a, b], _cfg("dedup", shadow=False))
        self.assertEqual(stats["merged"], 1)
        self.assertTrue(a.get("ai_merged") or b.get("ai_merged"))


if __name__ == "__main__":
    unittest.main()
