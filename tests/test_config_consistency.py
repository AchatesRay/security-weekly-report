#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台配置一致性回归（2026-12-12 第二轮）。

锁定三件容易被“顺手优化”改回去的事：
1. 评分配置滑块打开时必须同步文件里的真实阈值，且拖动滑块不能直接改内存配置；
2. 关键词管理保存时必须保留 type/note 等未展示字段，后端拒绝非法 type；
3. 管道入口必须持跨进程运行锁，锁冲突时不覆盖正在运行那一轮的状态文件。
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.utils import PipelineLockedError, pipeline_lock  # noqa: E402
from server.config_server import ConfigValidationError, validate_scoring_config  # noqa: E402


def _minimal_scoring_config(keyword=None):
    cfg = {
        tier: {"weight": w, "keywords": []}
        for tier, w in (("strong", 30), ("medium", 15), ("weak", 5))
    }
    cfg["thresholds"] = {"accept_threshold": 80, "review_threshold": 50}
    if keyword:
        cfg["medium"]["keywords"].append(keyword)
    return cfg


class ConfigConsistencyTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        self.orchestrator = (ROOT / "pipeline/orchestrator.py").read_text(encoding="utf-8")

    def test_threshold_slider_syncs_from_config(self):
        self.assertIn("function syncScoringControls", self.html)
        self.assertGreaterEqual(self.html.count("syncScoringControls(r.config)"), 2)
        # 拖滑块只更新提示，不得直接写 _scoringConfig.thresholds
        start = self.html.index("function updateThresholdHint")
        end = self.html.index("function syncScoringControls")
        self.assertNotIn("_scoringConfig.thresholds", self.html[start:end])

    def test_keyword_editor_keeps_type_and_note(self):
        self.assertIn('class="kw-type-select"', self.html)
        self.assertIn("Object.assign({}, oldObj)", self.html)
        self.assertIn("obj.type = newType", self.html)
        self.assertIn("note: kw.note || ''", self.html)

    def test_keyword_validation_accepts_type_note(self):
        cfg = _minimal_scoring_config(
            {"text": "Anthropic", "type": "core", "note": "核心实体",
             "categories": ["① AI/LLM 安全"]})
        validate_scoring_config(cfg)  # 不抛异常即通过

    def test_keyword_validation_rejects_bad_type(self):
        cfg = _minimal_scoring_config({"text": "Anthropic", "type": "Core"})
        with self.assertRaises(ConfigValidationError):
            validate_scoring_config(cfg)

    def test_keyword_validation_rejects_bad_categories(self):
        cfg = _minimal_scoring_config({"text": "Anthropic", "categories": "① AI/LLM 安全"})
        with self.assertRaises(ConfigValidationError):
            validate_scoring_config(cfg)

    def test_pipeline_lock_is_cross_process(self):
        holder = (
            "from pipeline.utils import pipeline_lock\n"
            "import time\n"
            "with pipeline_lock():\n"
            "    print('READY', flush=True)\n"
            "    time.sleep(30)\n"
        )
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-c", holder], cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            self.assertEqual(proc.stdout.readline().strip(), "READY")
            with self.assertRaises(PipelineLockedError):
                with pipeline_lock():
                    pass
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            if proc.stdout:
                proc.stdout.close()
        with pipeline_lock():
            pass  # 持有者退出后锁自动释放

    def test_lock_conflict_does_not_touch_run_state(self):
        from pipeline import orchestrator

        @contextmanager
        def blocked():
            raise PipelineLockedError("pid=test")
            yield  # pragma: no cover

        state = ROOT / "data/pipeline_run.json"
        before = state.stat().st_mtime_ns if state.exists() else None
        with mock.patch.object(orchestrator, "pipeline_lock", blocked):
            self.assertFalse(orchestrator.run_pipeline(skip_fetch=True))
        after = state.stat().st_mtime_ns if state.exists() else None
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
