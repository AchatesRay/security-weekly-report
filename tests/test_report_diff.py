#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report_diff 的单元测试（不依赖生产数据/网络）。

运行::

    python -m unittest tests.test_report_diff -v
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import report_diff  # noqa: E402


def _base_manifest() -> dict:
    return {
        "version": 1,
        "edition": "2026-12-10",
        "html": {
            "all_items_sha": "a", "brief_sha": "b",
            "visible_text_sha": "c", "current_week": "2026-12-10",
        },
        "meta": {
            "edition": "2026-12-10", "total": 1, "review": 0, "sources": 1,
            "week": 50, "weekday": "周四", "year": 2026, "windowDays": 14,
            "updated": "08:00",
        },
        "categories": [
            {"i": 0, "prefix": "①", "name": "AI/LLM 安全", "count": 1}],
        "counts": {
            "all_items": 1, "unique_items": 1, "accepted": 1, "review": 0,
            "other": 0, "item_json": 1, "item_json_matched": 1,
            "item_json_missing_for_item": [],
        },
        "accepted_ids": ["abc"],
        "review_ids": [],
        "duplicate_ids": [],
        "items": {
            "abc": {
                "id": "abc", "title": "标题", "category": "① AI/LLM 安全",
                "category_idx": 0, "source": "源", "url": "https://example.com",
                "published_date": "2026-12-10", "first_seen": "2026-12-10",
                "raw_score": 100.0, "confidence_score": 100,
                "filter_decision": "accepted", "ai_sha": "x",
                "summary_sha": "y", "content_html_sha": "z",
                "content_html_len": 10, "content_html_text_sha": "z2",
                "content_html_text_len": 8, "ai_summary_sha": "w",
                "item_json_title": "标题", "item_json_category": "① AI/LLM 安全",
                "item_json_ai_summary_sha": "w",
            },
        },
        "artifacts": {"families": {"item": {"count": 1, "bytes": 100}}},
    }


class ReportDiffTest(unittest.TestCase):
    def test_self_compare_passes(self):
        m = _base_manifest()
        r = report_diff.compare_manifests(m, copy.deepcopy(m))
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["item_diff_count"], 0)

    def test_title_change_fails(self):
        a = _base_manifest()
        b = copy.deepcopy(a)
        b["items"]["abc"]["title"] = "改过的标题"
        r = report_diff.compare_manifests(a, b)
        self.assertFalse(r["ok"])
        self.assertTrue(any("title" in x for x in r["errors"]))

    def test_item_set_change_fails(self):
        a = _base_manifest()
        b = copy.deepcopy(a)
        b["accepted_ids"] = []
        b["counts"]["accepted"] = 0
        r = report_diff.compare_manifests(a, b)
        self.assertFalse(r["ok"])

    def test_artifact_change_warns_by_default(self):
        a = _base_manifest()
        b = copy.deepcopy(a)
        b["artifacts"]["families"]["item"]["bytes"] = 200
        r = report_diff.compare_manifests(a, b)
        self.assertTrue(r["ok"], r["errors"])
        self.assertTrue(any("产物族 item" in x for x in r["warnings"]))

    def test_artifact_change_fails_when_strict(self):
        a = _base_manifest()
        b = copy.deepcopy(a)
        b["artifacts"]["families"]["item"]["bytes"] = 200
        r = report_diff.compare_manifests(a, b, strict_artifacts=True)
        self.assertFalse(r["ok"])

    def test_image_only_change_warns_by_default(self):
        a = _base_manifest()
        b = copy.deepcopy(a)
        b["items"]["abc"]["content_html_sha"] = "new-img-hash"
        b["items"]["abc"]["content_html_len"] = 20
        r = report_diff.compare_manifests(a, b)
        self.assertTrue(r["ok"], r["errors"])
        self.assertTrue(any("正文 HTML 不同" in x for x in r["warnings"]))

    def test_image_only_change_fails_when_strict(self):
        a = _base_manifest()
        b = copy.deepcopy(a)
        b["items"]["abc"]["content_html_sha"] = "new-img-hash"
        b["items"]["abc"]["content_html_len"] = 20
        r = report_diff.compare_manifests(a, b, strict_images=True)
        self.assertFalse(r["ok"])

    def test_visible_text_ignores_render_time(self):
        t1 = report_diff._visible_text(
            "<html><body>正文 2026-12-10 08:00 更新</body></html>")
        t2 = report_diff._visible_text(
            "<html><body>正文 2026-12-11 09:30 更新</body></html>")
        self.assertEqual(t1, t2)
        self.assertIn("正文", t1)

    def test_inventory_counts_referenced_items_across_editions(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp)
            for name in ("data_2026-12-10_item_abc.json",
                         "data_2026-12-09_item_def.json",
                         "data_2026-12-08_item_old.json"):
                (reports / name).write_text("{}", encoding="utf-8")
            inv = report_diff._inventory(
                reports, "2026-12-10", include_assets=False,
                item_filenames={"data_2026-12-10_item_abc.json",
                                "data_2026-12-09_item_def.json"})
            self.assertEqual(inv["families"]["item"]["count"], 2)

    def test_build_manifest_synthetic_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp)
            item = {
                "id": "abc", "item_id": "abc", "title": "标题",
                "category": "① AI/LLM 安全", "cat": 0,
                "source_name": "源", "url": "https://example.com",
                "published_date": "2026-12-10", "first_seen": "2026-12-10",
                "raw_score": 100.0, "confidence_score": 100,
                "filter_decision": "accepted", "ai": "摘要", "summary": "摘要",
            }
            brief = {
                "categories": [{"i": 0, "prefix": "①", "name": "AI/LLM 安全",
                                "count": 1}],
                "lead": "abc",
                "meta": {"edition": "2026-12-10", "total": 1, "review": 0,
                         "sources": 1, "week": 50, "weekday": "周四",
                         "year": 2026, "windowDays": 14, "updated": "08:00"},
            }
            page = (
                '<html><body><script>'
                'var _currentWeek = "2026-12-10";'
                f'var _allItems = {json.dumps([item], ensure_ascii=False)};'
                f'var BRIEF = {json.dumps(brief, ensure_ascii=False)};'
                '</script>正文</body></html>')
            (reports / "Security_Reports.html").write_text(page, encoding="utf-8")
            (reports / "data_2026-12-10_item_abc.json").write_text(
                json.dumps({"item_id": "abc", "title": "标题",
                            "category": "① AI/LLM 安全",
                            "ai_summary": "摘要", "content_html": "<p>正文</p>",
                            "full_body": "正文"}, ensure_ascii=False),
                encoding="utf-8")
            m = report_diff.build_manifest(reports, include_assets=False)
            self.assertEqual(m["edition"], "2026-12-10")
            self.assertEqual(m["counts"]["accepted"], 1)
            self.assertIsNotNone(m["items"]["abc"]["content_html_sha"])
            self.assertIsNotNone(m["items"]["abc"]["content_html_text_sha"])
            self.assertEqual(m["html"]["current_week"], "2026-12-10")


if __name__ == "__main__":
    unittest.main()
