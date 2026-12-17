#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开 API 服务与配置后台的路由边界测试。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    import bs4  # noqa: F401 — 服务端收藏解析依赖；本地未装则跳过
except ModuleNotFoundError:
    bs4 = None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_http(port: int, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"服务未在 {timeout}s 内监听 {port}")


def _get(port: int, path: str) -> tuple[int, str]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


class _Server:
    def __init__(self, script: str, port: int):
        env = dict(os.environ)
        env.update({"CONFIG_USERNAME": "", "CONFIG_PASSWORD": ""})
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server" / script),
             "--project-dir", str(ROOT), "--host", "127.0.0.1", str(port)],
            cwd=str(ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait_http(port)

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


@unittest.skipUnless(bs4 is not None, "需要安装 requirements.txt 依赖")
class APIServerTest(unittest.TestCase):
    def test_public_server_only_exposes_favorites_and_annotations(self):
        port = _free_port()
        server = _Server("api_server.py", port)
        try:
            status, body = _get(port, "/bookmarks")
            self.assertEqual(status, 200)
            self.assertIn("我的收藏", body)

            status, _ = _get(port, "/api/favorites")
            self.assertEqual(status, 200)
            status, _ = _get(port, "/api/annotations")
            self.assertEqual(status, 200)
            status, _ = _get(port, "/api/ai_feedback")
            self.assertEqual(status, 200)

            for blocked in ("/api/config/sources", "/api/config/settings",
                            "/api/config/ai_compare", "/api/config/ai_review",
                            "/api/pipeline/status", "/config.html",
                            "/reports/Security_Reports.html"):
                status, _ = _get(port, blocked)
                self.assertEqual(status, 404, blocked)
        finally:
            server.close()

    def test_config_server_still_exposes_config(self):
        port = _free_port()
        server = _Server("config_server.py", port)
        try:
            status, body = _get(port, "/api/config/sources")
            self.assertEqual(status, 200)
            payload = json.loads(body)
            self.assertTrue(payload.get("ok"))
            self.assertIn("- name:", payload.get("yaml", ""))
        finally:
            server.close()


class AIFeedbackReadTest(unittest.TestCase):
    def test_latest_action_per_item(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "server"))
        import config_server
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "ai_feedback.jsonl"
            path.write_text("\n".join([
                json.dumps({"item_id": "a", "action": "accept"}),
                json.dumps({"item_id": "a", "action": "ignore"}),
                json.dumps({"item_id": "b", "action": "ignore"}),
                json.dumps({"item_id": "b", "action": "ai_better"}),
                "not-json",
            ]) + "\n", encoding="utf-8")
            got = config_server._ai_feedback_latest(path)
        self.assertEqual(got["a"]["action"], "ignore")
        self.assertEqual(got["b"]["action"], "ignore")
        self.assertNotIn("ai_better", {x["action"] for x in got.values()})

    def test_missing_file_is_empty(self):
        sys.path.insert(0, str(ROOT / "server"))
        import config_server
        self.assertEqual(config_server._ai_feedback_latest(Path("no-such-file.jsonl")), {})


if __name__ == "__main__":
    unittest.main()
