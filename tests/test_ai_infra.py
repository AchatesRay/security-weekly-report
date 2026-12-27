#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 基础设施单测：配置、缓存、预算、结构校验、客户端与摘要接入。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline.ai import client, schemas, tasks
from pipeline.ai.budget import BudgetLedger, cost_yuan
from pipeline.ai.cache import AICache
from pipeline.ai.config import (effective_mode, load_ai_config,
                                public_config, resolve_model)

ROOT = Path(__file__).resolve().parents[1]


def _write_settings(path: Path, *, enabled=True, task="on"):
    payload = {
        "ai": {
            "enabled": enabled,
            "model": "deepseek-flash",
            "base_url": "https://api.deepseek.com",
            "tasks": {"summary": task},
            "daily_budget_yuan": 3.0,
        }
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class ConfigTest(unittest.TestCase):
    def test_env_key_and_task_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            _write_settings(path)
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
                cfg = load_ai_config(path)
            self.assertTrue(cfg["enabled"])
            self.assertTrue(cfg["key_present"])
            self.assertEqual(effective_mode(cfg, "summary"), "on")
            cfg["tasks"]["summary"] = "off"
            self.assertEqual(effective_mode(cfg, "summary"), "off")

    def test_legacy_shadow_mode_migrates_to_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            _write_settings(path, task="shadow")
            cfg = load_ai_config(path)
            self.assertEqual(cfg["tasks"]["summary"], "on")
            self.assertEqual(effective_mode(cfg, "summary"), "on")
            self.assertNotIn("shadow_mode", cfg)

    def test_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text("{}", encoding="utf-8")
            cfg = load_ai_config(path)
        self.assertFalse(cfg["enabled"])
        self.assertIn("summary", cfg["tasks"])


class TaskModelRoutingTest(unittest.TestCase):
    def test_resolve_model_and_public_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            payload = {"ai": {
                "enabled": True, "model": "deepseek-flash",
                "task_models": {"summary": "deepseek-strong",
                                "category": "deepseek-cheap"},
            }}
            path.write_text(json.dumps(payload), encoding="utf-8")
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
                cfg = load_ai_config(path)
        self.assertEqual(resolve_model(cfg, "summary"), "deepseek-strong")
        self.assertEqual(resolve_model(cfg, "category"), "deepseek-cheap")
        self.assertEqual(resolve_model(cfg, "digest"), "deepseek-flash")
        pub = public_config(cfg)
        self.assertEqual(pub["task_models"]["summary"], "deepseek-strong")
        self.assertNotIn("api_key", pub)


class CacheTest(unittest.TestCase):
    def test_roundtrip_and_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = AICache(Path(tmp) / "cache.json")
            self.assertIsNone(cache.get("k"))
            cache.set("k", {"v": 1})
            self.assertEqual(cache.get("k"), {"v": 1})
            self.assertIsNone(cache.get("k", ttl_days=0))


class BudgetTest(unittest.TestCase):
    def test_cost_and_ledger(self):
        self.assertAlmostEqual(cost_yuan(1_000_000, 0, peak=False), 1.15, places=6)
        self.assertAlmostEqual(cost_yuan(1_000_000, 0, peak=True), 2.3, places=6)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BudgetLedger(Path(tmp) / "usage.json")
            self.assertTrue(ledger.can_spend(0.5, 3.0))
            self.assertTrue(ledger.reserve(0.001, 3.0))
            ledger.settle("summary", 0.001,
                          {"prompt_tokens": 1000, "completion_tokens": 100},
                          0.001)
            self.assertEqual(ledger.load()["calls"], 1)
            self.assertFalse(ledger.can_spend(99, 3.0))


class SchemaTest(unittest.TestCase):
    def setUp(self):
        self.source = ("2026年12月，研究人员披露 CVE-2026-1234，"
                       "影响约30%的部署，预计2027年修复。") * 6
        self.summary = ("2026年12月，研究人员披露 CVE-2026-1234，影响约30%的部署，"
                        "预计2027年修复。该问题涉及广泛使用的组件，建议尽快排查。") * 4
        self.summary = self.summary[:200]
        self.summary = self.summary[:self.summary.rfind("。") + 1]

    def test_summary_accepts_supported_numbers(self):
        got = schemas.validate_summary({
            "summary": self.summary,
            "evidence": [{"quote": "研究人员披露 CVE-2026-1234"}],
            "confidence": 0.8,
        }, self.source)
        self.assertIn("CVE-2026-1234", got["summary"])
        self.assertTrue(got["evidence"])

    def test_summary_has_no_length_limit(self):
        long_summary = self.summary * 6
        got = schemas.validate_summary({
            "summary": long_summary,
            "evidence": [{"quote": "研究人员披露 CVE-2026-1234"}],
            "confidence": 0.8,
        }, self.source)
        self.assertEqual(got["summary"], long_summary)

    def test_summary_accepts_localized_date_money_percent(self):
        source = ("On December 16, the company reported $58 million in losses; "
                  "Seventy-three percent of deployments were affected. "
                  "Britain's regulator fined Marriott £18.4 million in 2020.")
        summary = ("12月16日，该公司报告损失5800万美元；73%的部署受影响。"
                   "英国监管机构2020年对其罚款1840万英镑。")
        got = schemas.validate_summary({
            "summary": summary,
            "evidence": [{"quote": "On December 16, the company reported"}],
            "confidence": 0.9,
        }, source)
        self.assertEqual(got["summary"], summary)

    def test_summary_rejects_unsupported_number(self):
        with self.assertRaises(ValueError):
            schemas.validate_summary({
                "summary": self.summary.replace("30%", "99%"),
                "evidence": [{"quote": "研究人员披露 CVE-2026-1234"}],
                "confidence": 0.8,
            }, self.source)

    def _digest_items(self, n=13):
        cats = ["① AI/LLM 安全", "② 威胁情报与攻防对抗", "③ 漏洞与供应链",
                "④ 政策法规与标准", "⑤ 技术架构"]
        return [{"item_id": f"i{i}", "title": f"事件{i}：30% 部署受影响",
                 "source_name": f"源{i}", "category": cats[i % 5],
                 "ai_summary": "相关摘要", "filter_decision": "accepted"}
                for i in range(n)]

    def _digest_payload(self, items):
        picks = [{"item_id": f"i{i}", "reason": f"理由：事件{i}影响 30% 部署"}
                 for i in range(3)]
        events = [{"title": f"事件{i}进展", "text": f"事件{i}影响 30% 部署",
                   "item_ids": [f"i{i}"]} for i in range(3, 13)]
        return {"headline": "今日要点", "picks": picks, "events": events,
                "trend": "趋势", "watchlist": ["继续观察"]}

    def test_digest_v2_enriches_picks_and_events(self):
        items = self._digest_items()
        got = schemas.validate_digest(self._digest_payload(items), items)
        self.assertEqual(got["version"], 2)
        self.assertEqual(len(got["picks"]), 3)
        self.assertEqual(len(got["events"]), 10)
        self.assertEqual(len(got["bullets"]), 10)
        for pick in got["picks"]:
            self.assertTrue(pick["title"].startswith("事件"))
            self.assertTrue(pick["source"])
            self.assertTrue(pick["category"])
            self.assertIn("alternates", pick)
            for alt in pick["alternates"]:
                self.assertNotEqual(alt["item_id"], pick["item_id"])
                self.assertNotEqual(alt["source"], pick["source"])
        self.assertEqual(got["events"][0]["refs"][0]["item_id"], "i3")

    def test_digest_requires_real_ids(self):
        items = self._digest_items()
        payload = self._digest_payload(items)
        payload["events"][0]["item_ids"] = ["不存在"]
        with self.assertRaises(ValueError):
            schemas.validate_digest(payload, items)
        payload = self._digest_payload(items)
        payload["picks"][0]["item_id"] = "不存在"
        with self.assertRaises(ValueError):
            schemas.validate_digest(payload, items)

    def test_digest_accepts_localized_numbers(self):
        items = self._digest_items()
        items[0].update({
            "title": "December 16 attack costs $58 million",
            "ai_summary": "Seventy-three percent of servers were hit"})
        payload = self._digest_payload(items)
        payload["picks"][0]["reason"] = "12月16日攻击造成5800万美元损失，73%服务器受影响"
        got = schemas.validate_digest(payload, items)
        self.assertIn("5800万美元", got["picks"][0]["reason"])

    def test_digest_allows_source_name_numbers(self):
        items = self._digest_items()
        items[0]["source_name"] = "Unit 42"
        payload = self._digest_payload(items)
        payload["picks"][0]["reason"] = "Unit 42 拆解代理攻击框架，战术防御思路清晰"
        got = schemas.validate_digest(payload, items)
        self.assertIn("Unit 42", got["picks"][0]["reason"])

    def test_digest_rejects_duplicate_pick_sources(self):
        items = self._digest_items()
        for i in range(3):
            items[i]["source_name"] = "同一来源"
        with self.assertRaises(ValueError):
            schemas.validate_digest(self._digest_payload(items), items)

    def test_digest_rejects_too_few_events(self):
        items = self._digest_items()
        payload = self._digest_payload(items)
        payload["events"] = payload["events"][:8]
        with self.assertRaises(ValueError):
            schemas.validate_digest(payload, items)

    def test_digest_legacy_bullets_still_supported(self):
        items = [{"item_id": "a", "title": "甲", "ai_summary": "30% 的部署受影响"},
                 {"item_id": "b", "title": "乙", "ai_summary": ""},
                 {"item_id": "c", "title": "丙", "ai_summary": ""}]
        got = schemas.validate_digest({
            "headline": "今日要点",
            "bullets": [
                {"text": "30% 的部署受影响", "item_ids": ["a"]},
                {"text": "乙有更新", "item_ids": ["b"]},
                {"text": "丙有更新", "item_ids": ["c"]},
            ],
            "trend": "趋势", "watchlist": [],
        }, items)
        self.assertEqual(got["version"], 1)
        self.assertEqual(len(got["bullets"]), 3)
        self.assertEqual(got["picks"], [])


class ClientTest(unittest.TestCase):
    def setUp(self):
        # chat_json 会调用 audit.append 写真实 data/state/ai_audit.jsonl；
        # 单测必须隔离，避免污染运行账本。
        patcher = mock.patch.object(client.audit, "append")
        self.audit_append = patcher.start()
        self.addCleanup(patcher.stop)

    def test_call_then_cache_hit(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            _write_settings(settings)
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
                cfg = load_ai_config(settings)
            cache = AICache(Path(tmp) / "cache.json")
            ledger = BudgetLedger(Path(tmp) / "usage.json")
            response = {
                "model": "deepseek-flash",
                "choices": [{"message": {"content": '{"ok": true}'},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            }
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post:
                first = client.chat_json("summary", {"x": 1}, config=cfg,
                                         cache=cache, ledger=ledger)
                second = client.chat_json("summary", {"x": 1}, config=cfg,
                                          cache=cache, ledger=ledger)
            self.assertEqual(first, {"ok": True})
            self.assertEqual(second, {"ok": True})
            self.assertEqual(post.call_count, 1)

    def test_task_model_used_in_request_and_cache_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            payload = {"ai": {
                "enabled": True, "model": "deepseek-flash",
                "base_url": "https://api.deepseek.com",
                "tasks": {"summary": "on"},
                "task_models": {"summary": "deepseek-strong"},
                "daily_budget_yuan": 3.0,
            }}
            settings.write_text(json.dumps(payload), encoding="utf-8")
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
                cfg = load_ai_config(settings)
            cache = AICache(Path(tmp) / "cache.json")
            ledger = BudgetLedger(Path(tmp) / "usage.json")
            response = {
                "model": "deepseek-strong",
                "choices": [{"message": {"content": '{"ok": true}'},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            }
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post:
                client.chat_json("summary", {"x": 1}, config=cfg,
                                 cache=cache, ledger=ledger)
                client.chat_json("summary", {"x": 1}, config=cfg,
                                 cache=cache, ledger=ledger)
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.args[1]["model"],
                             "deepseek-strong")
            # 同一份缓存下换任务模型：缓存键必须不同，会再次请求。
            cfg2 = dict(cfg)
            cfg2["task_models"] = {"summary": "deepseek-cheap"}
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post2:
                client.chat_json("summary", {"x": 1}, config=cfg2,
                                 cache=cache, ledger=ledger)
            self.assertEqual(post2.call_count, 1)
            self.assertEqual(post2.call_args.args[1]["model"],
                             "deepseek-cheap")

    def test_truncated_output_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            _write_settings(settings)
            with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
                cfg = load_ai_config(settings)
            cache = AICache(Path(tmp) / "cache.json")
            ledger = BudgetLedger(Path(tmp) / "usage.json")
            response = {
                "model": "deepseek-flash",
                "choices": [{"message": {"content": '{"summary": "写到一半'},
                             "finish_reason": "length"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 900},
            }
            with mock.patch.object(client, "_post_json", return_value=response):
                with self.assertRaises(client.AIError) as ctx:
                    client.chat_json("summary", {"x": 1}, config=cfg,
                                     cache=cache, ledger=ledger)
            self.assertIn("max_tokens", str(ctx.exception))


class SummaryTaskTest(unittest.TestCase):
    def _item(self):
        body = ("2026年12月，研究人员披露 CVE-2026-1234，影响约30%的部署，"
                "预计2027年修复。") * 12
        return {"item_id": "i1", "title": "测试", "source_name": "源",
                "category": "② 威胁情报与攻防对抗", "filter_decision": "accepted",
                "summary": "短摘要", "full_body": body, "ai_summary": "旧摘要",
                "ai_summary_kind": "extractive"}

    def _cfg(self, task="on"):
        return {"enabled": True, "api_key": "sk-test",
                "tasks": {"summary": task}, "max_input_chars": 8000,
                "concurrency": 2, "thresholds": {}}

    def test_on_changes_summary_and_keeps_extractive(self):
        item = self._item()
        summary = ("2026年12月，研究人员披露 CVE-2026-1234，影响约30%的部署，"
                   "预计2027年修复。建议尽快排查。") * 5
        summary = summary[:200]
        summary = summary[:summary.rfind("。") + 1]
        with mock.patch.object(tasks, "_rolling_first_seen", return_value={}), \
                mock.patch.object(tasks, "chat_json", return_value={
                    "summary": summary,
                    "evidence": [{"quote": "研究人员披露 CVE-2026-1234"}],
                    "confidence": 0.8}), \
                mock.patch.object(tasks, "write_status", return_value={}):
            stats = tasks.rewrite_summaries([item], self._cfg())
        self.assertEqual(item["ai_summary"], summary)
        self.assertEqual(item["ai_summary_kind"], "ai_rewrite")
        self.assertEqual(item["ai_summary_extractive"], "旧摘要")
        self.assertEqual(stats["applied"], 1)


class DigestTaskTest(unittest.TestCase):
    def _items(self):
        cats = ["① AI/LLM 安全", "② 威胁情报与攻防对抗", "③ 漏洞与供应链",
                "④ 政策法规与标准", "⑤ 技术架构"]
        return [{"item_id": f"i{i}", "title": f"事件{i}：30% 部署受影响",
                 "source_name": f"源{i}", "category": cats[i % 5],
                 "filter_decision": "accepted", "ai_summary": "相关摘要"}
                for i in range(13)]

    def _payload(self):
        return {
            "headline": "今日要点",
            "picks": [{"item_id": f"i{i}", "reason": f"事件{i}影响 30% 部署"}
                      for i in range(3)],
            "events": [{"title": f"事件{i}进展", "text": f"事件{i}影响 30% 部署",
                        "item_ids": [f"i{i}"]} for i in range(3, 13)],
            "trend": "趋势", "watchlist": [],
        }

    def test_build_digest_uses_v2_schema_and_records_counts(self):
        cfg = {"enabled": True, "api_key": "sk-test",
               "tasks": {"digest": "on"}}
        stats = {}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tasks, "AI_DIR", Path(tmp)), \
                mock.patch.object(tasks, "write_status", return_value={}), \
                mock.patch.object(tasks, "chat_json",
                                  return_value=self._payload()) as chat:
            result = tasks.build_digest(self._items(), "2026-12-22", cfg, stats)
        self.assertEqual(result["version"], 2)
        self.assertEqual(len(result["picks"]), 3)
        self.assertEqual(len(result["events"]), 10)
        self.assertEqual(stats.get("picks"), 3)
        self.assertEqual(stats.get("events"), 10)
        self.assertEqual(stats.get("applied"), 1)
        self.assertEqual(chat.call_args.kwargs.get("max_tokens"), 1800)
        self.assertEqual(chat.call_args.args[0], "digest")

    def test_build_digest_is_fail_open_on_invalid_structure(self):
        cfg = {"enabled": True, "api_key": "sk-test",
               "tasks": {"digest": "on"}}
        stats = {}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tasks, "AI_DIR", Path(tmp)), \
                mock.patch.object(tasks, "write_status", return_value={}) as status, \
                mock.patch.object(tasks, "chat_json",
                                  return_value={"headline": "只有标题"}):
            result = tasks.build_digest(self._items(), "2026-12-22", cfg, stats)
        self.assertIsNone(result)
        self.assertEqual(stats.get("failed"), 1)
        self.assertEqual(status.call_count, 1)


if __name__ == "__main__":
    unittest.main()
