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
from pipeline.steps.report_generator import build_json_items, build_report_manifest


def _cfg(task, mode="on"):
    return {"enabled": True, "api_key": "sk-test",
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
        self.assertEqual(clean["ai"]["enabled"], bool(cfg["ai"].get("enabled")))
        self.assertNotIn("api_key", clean["ai"])
        self.assertNotIn("shadow_mode", clean["ai"])

    def test_bad_task_mode_rejected(self):
        cfg = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
        cfg["ai"]["tasks"]["summary"] = "sometimes"
        with self.assertRaises(cs.ConfigValidationError):
            cs.sanitize_settings(cfg)

    def test_task_models_validated_and_whitelisted(self):
        cfg = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
        cfg["ai"]["task_models"] = {
            "summary": " deepseek-strong ", "digest": "",
            "category": "deepseek-cheap", "bogus": "x",
        }
        clean = cs.sanitize_settings(cfg)
        self.assertEqual(clean["ai"]["task_models"], {
            "summary": "deepseek-strong", "category": "deepseek-cheap"})
        cfg["ai"]["task_models"] = {"summary": 123}
        with self.assertRaises(cs.ConfigValidationError):
            cs.sanitize_settings(cfg)
        cfg["ai"]["task_models"] = {"summary": "bad model"}
        with self.assertRaises(cs.ConfigValidationError):
            cs.sanitize_settings(cfg)

    def test_legacy_shadow_settings_are_normalized(self):
        cfg = json.loads((ROOT / "config/settings.json").read_text(encoding="utf-8"))
        cfg["ai"]["shadow_mode"] = True
        cfg["ai"]["tasks"]["summary"] = "shadow"
        clean = cs.sanitize_settings(cfg)
        self.assertNotIn("shadow_mode", clean["ai"])
        self.assertEqual(clean["ai"]["tasks"]["summary"], "on")

    def test_html_has_ai_tab_without_removed_pages(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in ('data-tab="ai"', "/api/config/ai_status",
                      "saveAISettings"):
            self.assertIn(token, html)
        for token in ('data-tab="review"', "/api/config/ai_review",
                      "loadAIReview"):
            self.assertNotIn(token, html)


class ReviewExposureTest(unittest.TestCase):
    def test_ai_review_only_for_review_items_and_compact(self):
        review = {
            "item_id": "r", "title": "待复核稿", "filter_decision": "review",
            "url": "https://example.com/r", "summary": "摘要",
            "ai_review": {"verdict": "exclude", "reason": "内容过浅",
                          "confidence": 0.82, "risk": "可能误判",
                          "evidence": [{"quote": "证据"}]},
        }
        accepted = {
            "item_id": "a", "title": "收录稿", "filter_decision": "accepted",
            "url": "https://example.com/a", "summary": "摘要",
            "ai_review": {"verdict": "include", "reason": "有价值",
                          "confidence": 0.9},
        }
        rows = {x["item_id"]: x for x in build_json_items([review, accepted])}
        self.assertEqual(rows["r"]["ai_review"], {
            "verdict": "exclude", "reason": "内容过浅", "confidence": 0.82})
        self.assertIsNone(rows["a"]["ai_review"])

    def test_report_template_has_feedback_controls(self):
        html = (ROOT / "templates" / "weekly_report.html").read_text(encoding="utf-8")
        for needle in ("/api/ai_feedback", "data-ai-fb=\"accept\"",
                       "data-ai-fb=\"ignore\"", "loadAiFeedback();",
                       "digest-swap", "digestPicksData", "digest-events",
                       "initDigestPicks"):
            self.assertIn(needle, html)

    def test_unknown_review_verdict_is_not_exposed(self):
        item = {"item_id": "x", "title": "待复核", "filter_decision": "review",
                "url": "https://example.com/x", "summary": "摘要",
                "ai_review": {"verdict": "maybe", "reason": "???"}}
        self.assertIsNone(build_json_items([item])[0]["ai_review"])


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
        self.assertTrue(item["ai_category"]["applied"])
        self.assertEqual(item["category"], "① AI/LLM 安全")
        self.assertEqual(item["category_before_ai"], "② 威胁情报与攻防对抗")
        self.assertEqual(stats["changed"], 1)

        with mock.patch.object(tasks, "chat_json", return_value={
                "score": 92, "issues": [], "suggested_selector": ""}) as chat:
            stats = tasks.run_quality([item], _cfg("quality"))
        self.assertEqual(stats["applied"], 1)
        self.assertEqual(item["content_quality"]["score"], 92)
        self.assertEqual(chat.call_args.kwargs.get("temperature"), 0)
        self.assertTrue(chat.call_args.args[1]["article_truncated"] is False)

    def test_category_low_confidence_keeps_rule_result(self):
        item = self._item()
        with mock.patch.object(tasks, "chat_json", return_value={
                "items": [{"id": "a", "category": "① AI/LLM 安全",
                           "confidence": 0.5, "reason": "不确定"}]}):
            stats = tasks.run_categories([item], _cfg("category"))
        self.assertEqual(stats["changed"], 0)
        self.assertEqual(item["category"], "② 威胁情报与攻防对抗")
        self.assertFalse(item["ai_category"]["applied"])
        self.assertNotIn("category_before_ai", item)

    def test_category_never_moves_into_hidden_category(self):
        item = self._item()
        with mock.patch.object(tasks, "chat_json", return_value={
                "items": [{"id": "a", "category": "⑦ 产业与商业动态",
                           "confidence": 0.99, "reason": "商业稿"}]}):
            stats = tasks.run_categories([item], _cfg("category"))
        self.assertEqual(stats["changed"], 0)
        self.assertEqual(item["category"], "② 威胁情报与攻防对抗")
        self.assertEqual(item["ai_category"]["blocked_reason"], "hidden_category")
        self.assertFalse(item["ai_category"]["applied"])

    def test_dedup_merges_only_when_on(self):
        a, b = self._item("a"), self._item("b")
        with mock.patch.object(tasks, "_dedup_pairs",
                               return_value=[(a, b, 6)]), \
                mock.patch.object(tasks, "chat_json") as chat:
            stats = tasks.run_dedup([a, b], _cfg("dedup", mode="off"))
        chat.assert_not_called()
        self.assertEqual(stats["merged"], 0)
        self.assertEqual(len([a, b]), 2)
        self.assertFalse(a.get("dedup_ai"))

        a, b = self._item("a"), self._item("b")
        response = {"same_event": True, "confidence": 0.95,
                    "reason": "同一事件", "representative": "A"}
        with mock.patch.object(tasks, "_dedup_pairs",
                               return_value=[(a, b, 6)]), \
                mock.patch.object(tasks, "chat_json", return_value=response):
            stats = tasks.run_dedup([a, b], _cfg("dedup"))
        self.assertEqual(stats["merged"], 1)
        self.assertTrue(a.get("ai_merged") or b.get("ai_merged"))


if __name__ == "__main__":
    unittest.main()
