#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 提示词后台编辑：版本递增、缓存失效与回滚。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.ai import client, prompts
from pipeline.ai.cache import cache_key


class PromptStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "ai_prompts.json"
        self.patcher = mock.patch.object(prompts, "PROMPT_STORE_PATH", self.path)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_default_prompt_and_version(self):
        default = prompts.DEFAULT_SYSTEM_PROMPTS["summary"]
        self.assertEqual(prompts.get_system_prompt("summary"), default)
        self.assertEqual(prompts.get_prompt_version("summary"),
                         prompts.PROMPT_VERSION)
        payload = prompts.prompt_admin_payload()
        row = next(x for x in payload["tasks"] if x["task"] == "summary")
        self.assertTrue(row["is_default"])
        self.assertEqual(row["version"], 0)
        self.assertFalse(row["has_previous"])

    def test_save_bumps_version_and_invalidates_cache(self):
        before = prompts.get_prompt_version("summary")
        default = prompts.get_system_prompt("summary")
        edited = default + "\n补充：优先说明受影响的产品与版本。"
        row = prompts.save_prompt("summary", edited)
        self.assertEqual(row["version"], 1)
        self.assertEqual(row["prompt"], edited)
        self.assertFalse(row["is_default"])
        self.assertTrue(row["has_previous"])
        after = prompts.get_prompt_version("summary")
        self.assertNotEqual(before, after)
        self.assertTrue(after.endswith("+summary.1"))
        self.assertNotEqual(
            cache_key("summary", before, "m", {"x": 1}),
            cache_key("summary", after, "m", {"x": 1}))
        # 其他任务仍用默认版本
        self.assertEqual(prompts.get_prompt_version("digest"),
                         prompts.PROMPT_VERSION)

    def test_saving_same_text_does_not_bump(self):
        prompt = prompts.get_system_prompt("review")
        row = prompts.save_prompt("review", prompt)
        self.assertEqual(row["version"], 0)
        self.assertFalse(self.path.exists())

    def test_rollback_restores_previous_and_bumps_again(self):
        original = prompts.get_system_prompt("quality")
        edited = original + "\n补充：先看页脚是否有备案信息。"
        prompts.save_prompt("quality", edited)
        row = prompts.rollback_prompt("quality")
        self.assertEqual(row["version"], 2)
        self.assertEqual(row["prompt"], original)
        self.assertTrue(row["is_default"])
        self.assertEqual(prompts.get_system_prompt("quality"), original)
        self.assertTrue(prompts.get_prompt_version("quality").endswith("+quality.2"))

    def test_summary_prompt_has_no_length_cap(self):
        prompt = prompts.DEFAULT_SYSTEM_PROMPTS["summary"]
        self.assertIn("不设字数上限", prompt)
        self.assertIn("不要写 URL", prompt)
        self.assertNotIn("150–280", prompt)

    def test_quality_prompt_defines_score_scale(self):
        prompt = prompts.DEFAULT_SYSTEM_PROMPTS["quality"]
        self.assertIn("100 表示正文干净完整", prompt)
        self.assertIn("article_truncated", prompt)

    def test_validation(self):
        with self.assertRaises(ValueError):
            prompts.save_prompt("summary", "太短")
        with self.assertRaises(ValueError):
            prompts.save_prompt("unknown", "x" * 50)
        with self.assertRaises(ValueError):
            prompts.rollback_prompt("summary")

    def test_client_uses_edited_prompt_immediately(self):
        original = prompts.get_system_prompt("summary")
        marker = "补充：优先说明受影响的产品与版本。"
        prompts.save_prompt("summary", original + "\n" + marker)
        captured = {}

        def fake_post(url, payload, headers, timeout):
            captured.update(payload)
            return {
                "choices": [{"message": {"content": '{"summary":"ok"}'},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }

        cfg = {"enabled": True, "api_key": "sk-test",
               "model": "deepseek-flash", "base_url": "https://example.com",
               "tasks": {"summary": "on"}, "daily_budget_yuan": 3,
               "max_input_chars": 8000, "timeout": 10}
        cache = mock.Mock()
        cache.get.return_value = None
        ledger = mock.Mock()
        ledger.reserve.return_value = True
        with mock.patch.object(client, "_post_json", side_effect=fake_post), \
                mock.patch.object(client.audit, "append") as audit_append:
            client.chat_json("summary", {"article": "正文"}, config=cfg,
                             cache=cache, ledger=ledger)
        self.assertIn(marker, captured["messages"][0]["content"])
        version = audit_append.call_args[0][0].get("prompt_version")
        self.assertTrue(str(version).endswith("+summary.1"))

    def test_admin_page_has_prompt_editor(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in ("aiPromptList", "loadAIPrompts()", "saveAIPrompt",
                      "rollbackAIPrompt", "/api/config/ai_prompts",
                      "/api/config/ai_prompts/rollback"):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()
