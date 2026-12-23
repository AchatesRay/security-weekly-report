#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台两个 AI 页面删除后的回归：页面、导航与只读接口不得复活。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

import config_server as cs


class RemovedAIPagesTest(unittest.TestCase):
    def test_admin_page_has_no_compare_or_review_tabs(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        for token in (
            'data-tab="compare"', 'id="tab-compare"',
            'data-tab="review"', 'id="tab-review"',
            "/api/config/ai_compare", "/api/config/ai_review",
            "aiCompareFeedback", "loadAICompare", "loadAIReview",
        ):
            self.assertNotIn(token, html, token)

    def test_backend_endpoints_are_gone(self):
        for name in ("_get_ai_compare", "_get_ai_review",
                     "_summary_compare_payload", "_summary_feedback_stats"):
            self.assertFalse(hasattr(cs, name), name)

    def test_public_routes_still_block_config_paths(self):
        handler = cs.ConfigHandler.__new__(cs.ConfigHandler)
        handler.public_only = True
        self.assertFalse(handler._public_route_allowed(
            "GET", "/api/config/ai_compare"))
        self.assertFalse(handler._public_route_allowed(
            "GET", "/api/config/ai_review"))
        self.assertFalse(handler._public_route_allowed(
            "POST", "/api/config/ai_feedback"))
        self.assertTrue(handler._public_route_allowed(
            "GET", "/api/ai_feedback"))
        self.assertTrue(handler._public_route_allowed(
            "POST", "/api/ai_feedback"))


if __name__ == "__main__":
    unittest.main()
