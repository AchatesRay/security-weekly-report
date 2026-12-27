#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 模型清单、每模型接口/密钥与后台校验测试。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

import config_server as cs
from pipeline.ai import client
from pipeline.ai import config as ai_config
from pipeline.ai.budget import BudgetLedger
from pipeline.ai.cache import AICache


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class ModelRegistryConfigTest(unittest.TestCase):
    def test_models_resolve_runtime_endpoint_and_key_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            settings = tmp_path / "settings.json"
            secrets = tmp_path / "secrets.json"
            _write_json(settings, {"ai": {
                "enabled": True,
                "model": "deepseek-flash",
                "base_url": "https://api.deepseek.com",
                "models": [
                    {"name": "deepseek-flash", "label": "Flash"},
                    {"name": "qwen-plus", "label": "Qwen",
                     "provider": "openai",
                     "base_url": "https://dashscope.example/compatible-mode/v1/"},
                ],
                "task_models": {"summary": "qwen-plus"},
            }})
            _write_json(secrets, {
                "deepseek_api_key": "sk-global",
                "ai_model_keys": {"qwen-plus": "sk-qwen"},
            })
            with mock.patch.object(ai_config, "SECRETS_PATH", secrets), \
                    mock.patch.dict(os.environ, {}, clear=True):
                cfg = ai_config.load_ai_config(settings)
            qwen = ai_config.resolve_model_runtime(cfg, task="summary")
            self.assertEqual(qwen["model"], "qwen-plus")
            self.assertEqual(qwen["provider"], "openai")
            self.assertEqual(qwen["base_url"],
                             "https://dashscope.example/compatible-mode/v1")
            self.assertEqual(qwen["api_key"], "sk-qwen")
            self.assertTrue(qwen["has_own_key"])

            flash = ai_config.resolve_model_runtime(cfg, task="digest")
            self.assertEqual(flash["model"], "deepseek-flash")
            self.assertEqual(flash["provider"], "deepseek")
            self.assertEqual(flash["base_url"], "https://api.deepseek.com")
            self.assertEqual(flash["api_key"], "sk-global")
            self.assertFalse(flash["has_own_key"])

            # 不在清单里的任务模型名：沿用全局接口与密钥，不丢配置。
            cfg["task_models"]["category"] = "legacy-model"
            legacy = ai_config.resolve_model_runtime(cfg, task="category")
            self.assertEqual(legacy["model"], "legacy-model")
            self.assertEqual(legacy["base_url"], "https://api.deepseek.com")
            self.assertEqual(legacy["api_key"], "sk-global")

            pub = ai_config.public_config(cfg)
            blob = json.dumps(pub, ensure_ascii=False)
            self.assertNotIn("sk-global", blob)
            self.assertNotIn("sk-qwen", blob)
            by_name = {m["name"]: m for m in pub["models"]}
            self.assertTrue(by_name["qwen-plus"]["has_own_key"])
            self.assertFalse(by_name["deepseek-flash"]["has_own_key"])
            self.assertEqual(pub["task_labels"]["review"], "待复核建议")

    def test_model_own_key_counts_as_key_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            settings = tmp_path / "settings.json"
            secrets = tmp_path / "secrets.json"
            _write_json(settings, {"ai": {
                "enabled": True,
                "model": "qwen-plus",
                "models": [{"name": "qwen-plus", "provider": "openai",
                             "base_url": "https://x.example/v1"}],
                "task_models": {"summary": "qwen-plus"},
            }})
            _write_json(secrets, {"ai_model_keys": {"qwen-plus": "sk-qwen"}})
            with mock.patch.object(ai_config, "SECRETS_PATH", secrets), \
                    mock.patch.dict(os.environ, {}, clear=True):
                cfg = ai_config.load_ai_config(settings)
            self.assertEqual(cfg["api_key"], "")
            self.assertTrue(cfg["key_present"])
            self.assertTrue(ai_config.public_config(cfg)["key_present"])
            self.assertEqual(
                ai_config.resolve_model_runtime(cfg, task="summary")["api_key"],
                "sk-qwen")

    def test_missing_models_synthesizes_global_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            _write_json(settings, {"ai": {"model": "deepseek-flash"}})
            with mock.patch.object(ai_config, "SECRETS_PATH",
                                   Path(tmp) / "none.json"), \
                    mock.patch.dict(os.environ, {}, clear=True):
                cfg = ai_config.load_ai_config(settings)
        self.assertEqual([m["name"] for m in cfg["models"]], ["deepseek-flash"])
        self.assertEqual(cfg["models"][0]["api_key"], "")


class ClientModelRoutingTest(unittest.TestCase):
    def setUp(self):
        # chat_json 会调用 audit.append 写真实 data/state/ai_audit.jsonl；
        # 单测必须隔离，避免污染运行账本。
        patcher = mock.patch.object(client.audit, "append")
        self.audit_append = patcher.start()
        self.addCleanup(patcher.stop)

    def _cfg(self, tmp: Path, base_url: str = "https://dashscope.example/v1"):
        settings = tmp / "settings.json"
        secrets = tmp / "secrets.json"
        _write_json(settings, {"ai": {
            "enabled": True,
            "model": "deepseek-flash",
            "base_url": "https://api.deepseek.com",
            "tasks": {"summary": "on", "digest": "on"},
            "models": [
                {"name": "deepseek-flash"},
                {"name": "qwen-plus", "provider": "openai",
                 "base_url": base_url},
            ],
            "task_models": {"summary": "qwen-plus"},
            "daily_budget_yuan": 3.0,
        }})
        _write_json(secrets, {
            "deepseek_api_key": "sk-global",
            "ai_model_keys": {"qwen-plus": "sk-qwen"},
        })
        with mock.patch.object(ai_config, "SECRETS_PATH", secrets), \
                mock.patch.dict(os.environ, {}, clear=True):
            return ai_config.load_ai_config(settings)

    def test_chat_uses_model_base_url_key_and_generic_provider(self):
        response = {
            "model": "qwen-plus",
            "choices": [{"message": {"content": '{"ok": true}'},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = self._cfg(tmp_path)
            cache = AICache(tmp_path / "cache.json")
            ledger = BudgetLedger(tmp_path / "usage.json")
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post:
                got = client.chat_json("summary", {"x": 1}, config=cfg,
                                       cache=cache, ledger=ledger)
            self.assertEqual(got, {"ok": True})
            url, body, headers, _timeout = post.call_args.args
            self.assertEqual(
                url, "https://dashscope.example/v1/chat/completions")
            self.assertEqual(body["model"], "qwen-plus")
            self.assertNotIn("thinking", body)
            self.assertEqual(headers["Authorization"], "Bearer sk-qwen")

    def test_deepseek_provider_keeps_thinking_disabled(self):
        response = {
            "model": "deepseek-flash",
            "choices": [{"message": {"content": '{"ok": true}'},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = self._cfg(tmp_path)
            cache = AICache(tmp_path / "cache.json")
            ledger = BudgetLedger(tmp_path / "usage.json")
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post:
                client.chat_json("digest", {"x": 1}, config=cfg,
                                 cache=cache, ledger=ledger)
            url, body, headers, _timeout = post.call_args.args
            self.assertEqual(url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(body["model"], "deepseek-flash")
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.assertEqual(headers["Authorization"], "Bearer sk-global")

    def test_custom_base_url_changes_cache_key(self):
        response = {
            "model": "qwen-plus",
            "choices": [{"message": {"content": '{"ok": true}'},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = self._cfg(tmp_path, "https://endpoint-a.example/v1")
            cache = AICache(tmp_path / "cache.json")
            ledger = BudgetLedger(tmp_path / "usage.json")
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post:
                client.chat_json("summary", {"x": 1}, config=cfg,
                                 cache=cache, ledger=ledger)
                cfg2 = self._cfg(tmp_path, "https://endpoint-b.example/v1")
                client.chat_json("summary", {"x": 1}, config=cfg2,
                                 cache=cache, ledger=ledger)
            self.assertEqual(post.call_count, 2)

    def test_connection_uses_selected_model_endpoint(self):
        response = {
            "choices": [{"message": {"content": '{"ok": true}'},
                         "finish_reason": "stop"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            with mock.patch.object(client, "_post_json",
                                   return_value=response) as post:
                ok, message = client.test_connection(cfg, model="qwen-plus")
            self.assertTrue(ok)
            self.assertIn("qwen-plus", message)
            url, body, headers, _timeout = post.call_args.args
            self.assertEqual(
                url, "https://dashscope.example/v1/chat/completions")
            self.assertEqual(headers["Authorization"], "Bearer sk-qwen")
            self.assertNotIn("thinking", body)


class BackendModelValidationTest(unittest.TestCase):
    def test_models_sanitized_and_unknown_provider_rejected(self):
        clean = cs._sanitize_ai({"models": [
            {"name": " qwen-plus ", "label": " Qwen ",
             "provider": " OpenAI ", "base_url": "https://x.example/v1/"},
            {"name": "deepseek-flash"},
        ]})
        self.assertEqual(clean["models"], [
            {"name": "qwen-plus", "label": "Qwen", "provider": "openai",
             "base_url": "https://x.example/v1"},
            {"name": "deepseek-flash"},
        ])
        for bad in (
            {"models": "x"},
            {"models": [{"name": ""}]},
            {"models": [{"name": "bad name"}]},
            {"models": [{"name": "a"}, {"name": "a"}]},
            {"models": [{"name": "a", "provider": "anthropic"}]},
            {"models": [{"name": "a", "base_url": "ftp://x"}]},
        ):
            with self.assertRaises(cs.ConfigValidationError, msg=str(bad)):
                cs._sanitize_ai(bad)

    def test_global_provider_accepts_openai_compatible(self):
        clean = cs._sanitize_ai({"provider": "openai"})
        self.assertEqual(clean["provider"], "openai")
        with self.assertRaises(cs.ConfigValidationError):
            cs._sanitize_ai({"provider": "other"})


class ModelKeyStorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.secrets = Path(self.tmp.name) / "secrets.json"
        self.patcher = mock.patch.object(cs, "_SECRETS_PATH", self.secrets)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_model_keys_saved_status_and_clear(self):
        self.secrets.write_text(json.dumps({"unrelated": "keep"}),
                                encoding="utf-8")
        result = cs._write_credentials(
            {}, [], ai_model_keys={"qwen-plus": "sk-qwen-secret"})
        self.assertEqual(result["updated_model_keys"], ["qwen-plus"])
        blob = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("sk-qwen-secret", blob)
        self.assertTrue(result["ai_model_keys"]["qwen-plus"]["configured"])
        data = json.loads(self.secrets.read_text(encoding="utf-8"))
        self.assertEqual(data["unrelated"], "keep")
        self.assertEqual(data["ai_model_keys"]["qwen-plus"], "sk-qwen-secret")

        cleared = cs._write_credentials(
            {}, [], clear_ai_model_keys=["qwen-plus"])
        self.assertIn("qwen-plus", cleared["cleared_model_keys"])
        data = json.loads(self.secrets.read_text(encoding="utf-8"))
        self.assertNotIn("ai_model_keys", data)
        self.assertEqual(data["unrelated"], "keep")

    def test_invalid_model_key_input_rejected(self):
        with self.assertRaises(cs.ConfigValidationError):
            cs._write_credentials({}, [], ai_model_keys={"bad name": "sk-x"})
        with self.assertRaises(cs.ConfigValidationError):
            cs._write_credentials({}, [], ai_model_keys={"qwen": "sk\nbad"})

    def test_model_keys_loaded_by_ai_config(self):
        self.secrets.write_text(json.dumps({
            "deepseek_api_key": "sk-global",
            "ai_model_keys": {"qwen-plus": "sk-qwen"},
        }), encoding="utf-8")
        settings = Path(self.tmp.name) / "settings.json"
        _write_json(settings, {"ai": {
            "model": "deepseek-flash",
            "models": [{"name": "qwen-plus", "provider": "openai"}],
        }})
        with mock.patch.object(ai_config, "SECRETS_PATH", self.secrets), \
                mock.patch.dict(os.environ, {}, clear=True):
            cfg = ai_config.load_ai_config(settings)
        qwen = ai_config.resolve_model_runtime(cfg, model="qwen-plus")
        self.assertEqual(qwen["api_key"], "sk-qwen")
        self.assertTrue(qwen["has_own_key"])


class ModelUIStaticTest(unittest.TestCase):
    def test_config_html_has_model_management_controls(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in ("aiModelBody", "saveAISettings", "addAIModelRow",
                      "ai-model-name", "ai-model-advanced-toggle",
                      "ai-model-provider", "ai-model-base", "ai-model-key",
                      "testAIModel", "markAIModelKeyClear", "aiTaskModel_",
                      "ai_model_keys", "clear_ai_model_keys",
                      "/api/config/ai_test", "aiTestAfterSave",
                      "cred_deepseek_api_key"):
            self.assertIn(token, html)
        self.assertNotIn("saveAIModels", html)


if __name__ == "__main__":
    unittest.main()
