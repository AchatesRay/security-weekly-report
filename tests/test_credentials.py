#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台「接口与密钥」存储与优先级测试。"""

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
from pipeline.ai import config as ai_config


class CredentialStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.secrets = Path(self.tmp.name) / "secrets.json"
        self.patcher = mock.patch.object(cs, "_SECRETS_PATH", self.secrets)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_status_never_returns_plaintext(self):
        cs._write_credentials({"deepseek_api_key": "sk-very-secret"}, [])
        status = cs._credential_status()
        blob = json.dumps(status, ensure_ascii=False)
        self.assertTrue(status["fields"]["deepseek_api_key"]["configured"])
        self.assertNotIn("sk-very-secret", blob)
        self.assertEqual(status["fields"]["deepseek_api_key"]["source"], "secrets")

    def test_write_preserves_unknown_keys_and_clear_removes_only_target(self):
        self.secrets.write_text(json.dumps({
            "unrelated": "keep-me",
            "baidu_appid": "old-appid",
        }), encoding="utf-8")
        cs._write_credentials({"github_token": "ghp_test"}, ["baidu_appid"])
        data = json.loads(self.secrets.read_text(encoding="utf-8"))
        self.assertEqual(data["unrelated"], "keep-me")
        self.assertEqual(data["github_token"], "ghp_test")
        self.assertNotIn("baidu_appid", data)

    def test_unknown_or_invalid_field_rejected(self):
        with self.assertRaises(cs.ConfigValidationError):
            cs._write_credentials({"not_a_field": "x"}, [])
        with self.assertRaises(cs.ConfigValidationError):
            cs._write_credentials({"github_token": "bad\nvalue"}, [])
        with self.assertRaises(cs.ConfigValidationError):
            cs._write_credentials({"github_token": ""}, [])

    def test_malformed_file_refuses_write(self):
        self.secrets.write_text("{not json", encoding="utf-8")
        with self.assertRaises(cs.ConfigValidationError):
            cs._write_credentials({"github_token": "ghp_test"}, [])
        self.assertEqual(self.secrets.read_text(encoding="utf-8"), "{not json")

    def test_import_env_only_fills_missing(self):
        self.secrets.write_text(json.dumps({"baidu_appid": "already"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {
                "DEEPSEEK_API_KEY": "sk-env",
                "BAIDU_APPID": "env-appid",
                "GITHUB_TOKEN": "gh-env"}, clear=True):
            result = cs._import_env_credentials()
        data = json.loads(self.secrets.read_text(encoding="utf-8"))
        self.assertIn("deepseek_api_key", result["imported"])
        self.assertIn("github_token", result["imported"])
        self.assertNotIn("baidu_appid", result["imported"])
        self.assertEqual(data["baidu_appid"], "already")
        self.assertEqual(data["deepseek_api_key"], "sk-env")
        self.assertNotIn("sk-env", json.dumps(result, ensure_ascii=False))

    def test_env_fallback_reported_as_env(self):
        with mock.patch.dict(os.environ, {"SCHOLAR_API_KEY": "env-key"}, clear=True):
            status = cs._credential_status()
        meta = status["fields"]["scholar_api_key"]
        self.assertTrue(meta["configured"])
        self.assertEqual(meta["source"], "env")
        self.assertFalse(meta["secret_configured"])


class AIConfigPriorityTest(unittest.TestCase):
    def test_settings_base_url_and_secrets_key_win_over_env(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            settings = d / "settings.json"
            secrets = d / "secrets.json"
            settings.write_text(json.dumps({
                "ai": {"base_url": "https://from-settings.example"}
            }), encoding="utf-8")
            secrets.write_text(json.dumps({
                "deepseek_api_key": "sk-from-secrets"
            }), encoding="utf-8")
            with mock.patch.object(ai_config, "SECRETS_PATH", secrets), \
                    mock.patch.dict(os.environ, {
                        "DEEPSEEK_API_KEY": "sk-from-env",
                        "DEEPSEEK_BASE_URL": "https://from-env.example",
                    }, clear=True):
                cfg = ai_config.load_ai_config(settings)
        self.assertEqual(cfg["api_key"], "sk-from-secrets")
        self.assertEqual(cfg["base_url"], "https://from-settings.example")


class CredentialUIAndValidationTest(unittest.TestCase):
    def test_html_contains_credentials_tab_and_fields(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in ('data-tab="credentials"', 'id="tab-credentials"',
                      "/api/config/credentials", "saveCredentials",
                      "cred_deepseek_api_key", "cred_baidu_appid",
                      "cred_tmt_secret_id", "cred_github_token"):
            self.assertIn(token, html)

    def test_credentials_not_exposed_on_public_api(self):
        handler = cs.ConfigHandler.__new__(cs.ConfigHandler)
        handler.public_only = True
        self.assertFalse(handler._public_route_allowed(
            "GET", "/api/config/credentials"))
        self.assertFalse(handler._public_route_allowed(
            "PUT", "/api/config/credentials"))

    def test_bad_ai_base_url_rejected(self):
        with self.assertRaises(cs.ConfigValidationError):
            cs._sanitize_ai({"base_url": "ftp://bad"})
        clean = cs._sanitize_ai({"base_url": "https://api.example.com/"})
        self.assertEqual(clean["base_url"], "https://api.example.com")


if __name__ == "__main__":
    unittest.main()
