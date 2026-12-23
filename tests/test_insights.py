"""标注与 AI 反馈只读洞察聚合测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from pipeline.insights import build_insights

ROOT = Path(__file__).resolve().parents[1]


class InsightsAggregateTest(unittest.TestCase):
    def _write_jsonl(self, path: Path, rows: list[dict]):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                                for r in rows), encoding="utf-8")

    def _state(self, tmp: Path) -> Path:
        today = date.today().isoformat()
        state = tmp / "state"
        self._write_jsonl(state / "annotations" / "annotations-2026-12.jsonl", [
            {"v": 2, "id": "1", "annotator": "me", "item_id": "a",
             "verdict": "reject", "reason": "cve_noise", "baseline": "accepted",
             "ts": today + "T09:00:00+08:00",
             "snapshot": {"title": "甲", "source_name": "源A",
                          "category": "③ 漏洞与供应链"}},
            {"v": 2, "id": "2", "annotator": "me", "item_id": "a",
             "verdict": "clear", "reason": "", "ts": today + "T09:05:00+08:00",
             "snapshot": {}},
            {"v": 2, "id": "3", "annotator": "me", "item_id": "b",
             "verdict": "accept", "ts": today + "T10:00:00+08:00",
             "snapshot": {"title": "乙", "source_name": "源B",
                          "category": "① AI/LLM 安全"}},
            {"v": 2, "id": "4", "annotator": "me", "item_id": "c",
             "verdict": "reject", "reason": "other", "note": "标题党",
             "baseline": "review", "ts": today + "T11:00:00+08:00",
             "snapshot": {"title": "丙", "source_name": "源A",
                          "category": "③ 漏洞与供应链"}},
            {"v": 2, "id": "5", "annotator": "me", "item_id": "d",
             "verdict": "reject", "reason": "commercial",
             "ts": today + "T12:00:00+08:00",
             "snapshot": {"title": "丁", "source_name": "源C"}},
        ])
        self._write_jsonl(state / "ai_feedback.jsonl", [
            {"ts": today + "T10:00:00", "item_id": "b", "action": "accept",
             "ai_verdict": "exclude", "edition": "2026-12-22", "source": "report"},
            {"ts": today + "T10:05:00", "item_id": "c", "action": "ignore",
             "ai_verdict": "exclude", "edition": "2026-12-22", "source": "report"},
            {"ts": today + "T10:10:00", "item_id": "b", "action": "needs_fix",
             "ai_verdict": "include", "edition": "2026-12-22", "source": "report"},
        ])
        (state / "rolling_items.json").write_text(json.dumps([
            {"item_id": "b", "title": "乙", "source_name": "源B"},
        ], ensure_ascii=False), encoding="utf-8")
        run1 = {
            "run_id": "r1", "edition": "2026-12-21", "finished_at": "2026-12-21T08:01:00",
            "pipeline_status": "ok", "totals": {"applied": 2, "failed": 0,
                                                "api_calls": 2, "cost_yuan": 0.01},
            "notes": [], "tasks": [
                {"task": "summary", "label": "摘要重写", "mode": "on",
                 "called": 3, "applied": 2, "failed": 0, "cost_yuan": 0.005,
                 "model": "deepseek-flash", "status": "ok"}]}
        run2 = {
            "run_id": "r2", "edition": "2026-12-22", "finished_at": "2026-12-22T08:02:00",
            "pipeline_status": "ok", "totals": {"applied": 2, "failed": 1,
                                                "api_calls": 3, "cost_yuan": 0.02},
            "notes": ["示例提示"], "tasks": [
                {"task": "summary", "label": "摘要重写", "mode": "on",
                 "called": 2, "applied": 1, "failed": 1, "cost_yuan": 0.003,
                 "model": "deepseek-strong", "status": "warn"},
                {"task": "digest", "label": "今日要点", "mode": "on",
                 "called": 1, "applied": 1, "failed": 0, "cost_yuan": 0.01,
                 "model": "deepseek-flash", "status": "ok"}]}
        self._write_jsonl(state / "ai_runs.jsonl", [run1, run2])
        (state / "ai_run_latest.json").write_text(
            json.dumps(run2, ensure_ascii=False), encoding="utf-8")
        return state

    def test_aggregates_annotations_feedback_and_runs_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._state(Path(tmp))
            before = {p.name: p.stat().st_mtime_ns for p in state.iterdir()}
            data = build_insights(state)
            after = {p.name: p.stat().st_mtime_ns for p in state.iterdir()}
        self.assertEqual(before, after)
        self.assertTrue(data["ok"])
        self.assertTrue(data["read_only"])

        a = data["annotations"]
        self.assertEqual(a["total_events"], 5)
        self.assertEqual(a["live_total"], 3)
        self.assertEqual(a["accept"], 1)
        self.assertEqual(a["reject"], 2)
        self.assertEqual(a["clear_events"], 1)
        self.assertEqual(len(a["daily"]), 14)
        self.assertEqual(a["daily"][-1]["accept"], 1)
        self.assertEqual(a["daily"][-1]["reject"], 3)  # 含后来被撤销的那次 reject 事件
        self.assertEqual(a["daily"][-1]["clear"], 1)
        reasons = {r["code"]: r for r in a["by_reason"]}
        self.assertEqual(reasons["other"]["label"], "其他")
        self.assertEqual(reasons["commercial"]["label"], "商业/厂商宣传")
        self.assertTrue(reasons["other"]["rule"])
        sources = {s["source"]: s for s in a["by_source"]}
        self.assertEqual(sources["源A"]["reject"], 1)
        self.assertEqual(sources["源B"]["accept"], 1)
        self.assertNotIn("cve_noise", reasons)  # 已撤销的标注不计入有效统计
        self.assertEqual(len(a["other_notes"]), 1)
        self.assertEqual(a["other_notes"][0]["note"], "标题党")
        self.assertEqual(a["recent"][0]["item_id"], "d")

        f = data["ai_feedback"]
        self.assertEqual(f["total"], 3)
        actions = {x["action"]: x["count"] for x in f["by_action"]}
        self.assertEqual(actions, {"accept": 1, "ignore": 1, "needs_fix": 1})
        self.assertAlmostEqual(f["accept_rate"], 0.5)
        fv = {x["verdict"]: x for x in f["by_verdict"]}
        self.assertAlmostEqual(fv["exclude"]["accept_rate"], 0.5)
        self.assertIsNone(fv["include"]["accept_rate"])
        self.assertEqual(f["recent"][0]["action"], "needs_fix")
        enriched = {r["item_id"]: r for r in f["recent"]}
        self.assertEqual(enriched["b"]["title"], "乙")
        self.assertEqual(enriched["b"]["source_name"], "源B")

        r = data["ai_runs"]
        self.assertEqual(r["run_count"], 2)
        self.assertEqual(r["latest"]["run_id"], "r2")
        self.assertEqual(r["recent_runs"][0]["run_id"], "r2")
        tasks = {x["task"]: x for x in r["task_totals"]}
        self.assertEqual(tasks["summary"]["called"], 5)
        self.assertEqual(tasks["summary"]["applied"], 3)
        self.assertEqual(tasks["summary"]["failed"], 1)
        self.assertAlmostEqual(tasks["summary"]["cost_yuan"], 0.008)
        models = {x["model"]: x for x in r["model_totals"]}
        self.assertEqual(models["deepseek-strong"]["calls"], 2)
        self.assertEqual(models["deepseek-flash"]["calls"], 4)
        self.assertAlmostEqual(models["deepseek-flash"]["cost_yuan"], 0.015)

    def test_missing_state_dir_returns_empty_without_creating_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "not-there"
            data = build_insights(missing)
            self.assertFalse(missing.exists())
        self.assertEqual(data["annotations"]["live_total"], 0)
        self.assertEqual(data["ai_feedback"]["total"], 0)
        self.assertEqual(data["ai_runs"]["run_count"], 0)
        self.assertEqual(len(data["annotations"]["daily"]), 14)


class InsightsBackendSurfaceTest(unittest.TestCase):
    def test_config_page_has_readonly_insights_tab(self):
        html = (ROOT / "server" / "config.html").read_text(encoding="utf-8")
        for needle in ('data-tab="insights"', 'id="tab-insights"',
                       "loadInsights()", "/api/config/insights",
                       "只读", "insightStats", "insightModels"):
            self.assertIn(needle, html)
        self.assertNotIn("saveInsights", html)
        self.assertNotIn("POST', '/api/config/insights", html)

    def test_config_server_exposes_only_get_route(self):
        src = (ROOT / "server" / "config_server.py").read_text(encoding="utf-8")
        self.assertIn('elif path == "/api/config/insights":', src)
        self.assertIn("def _get_insights(self):", src)
        self.assertNotIn("def _post_insights", src)
        self.assertNotIn("def _put_insights", src)


if __name__ == "__main__":
    unittest.main()
