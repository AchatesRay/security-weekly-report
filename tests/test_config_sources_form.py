#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台信源表单保存不能丢掉逐源扩展字段。

`server/config.html` 的表格只编辑 name/group/url/type/language/enabled，
但保存时会重建整份 YAML；`schedule` / `timeout` / `scraper_config` /
`title_exclude` / `note` 等字段必须原样保留。用 Node 执行页面里的
parseSources/buildSourcesYaml 做真实往返。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "需要 Node.js 验证前端表单脚本")
class ConfigSourcesFormTest(unittest.TestCase):
    def test_roundtrip_preserves_source_extras(self):
        html = (ROOT / "server/config.html").read_text(encoding="utf-8")
        start = html.find("var _sourcesHeader")
        end = html.find("var GROUP_ORDER")
        self.assertGreaterEqual(start, 0)
        self.assertGreater(end, start)
        js = r"""
const fs = require('fs');
const vm = require('vm');
const [htmlPath, yamlPath, outPath] = process.argv.slice(1);
const html = fs.readFileSync(htmlPath, 'utf8');
const start = html.indexOf('var _sourcesHeader');
const end = html.indexOf('var GROUP_ORDER');
const ctx = {};
vm.createContext(ctx);
vm.runInContext(html.slice(start, end), ctx);
const sources = ctx.parseSources(fs.readFileSync(yamlPath, 'utf8'));
const rebuilt = ctx.buildSourcesYaml(sources);
fs.writeFileSync(outPath, rebuilt, 'utf8');
process.stdout.write(JSON.stringify({
  sources: sources.length,
  schedule: (rebuilt.match(/^  schedule: weekly$/gm) || []).length,
  scraper_config: (rebuilt.match(/scraper_config:/g) || []).length,
  title_exclude: (rebuilt.match(/title_exclude:/g) || []).length,
  timeout: (rebuilt.match(/^  timeout: \d+$/gm) || []).length,
  header: rebuilt.startsWith('# 信源配置')
}));
"""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rebuilt.yaml"
            proc = subprocess.run(
                [NODE, "-e", js, str(ROOT / "server/config.html"),
                 str(ROOT / "config/source_config.yaml"), str(out)],
                capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            checks = json.loads(proc.stdout)
            data = yaml.safe_load(out.read_text(encoding="utf-8"))
        # 周更源数量随配置变动，不写死；按源文件实际值校验往返一致
        original = yaml.safe_load(
            (ROOT / "config/source_config.yaml").read_text(encoding="utf-8"))
        expected_weekly = sum(1 for s in original["sources"]
                              if s.get("schedule") == "weekly")
        self.assertEqual(checks["sources"], len(data["sources"]))
        self.assertEqual(checks["schedule"], expected_weekly)
        self.assertGreaterEqual(checks["scraper_config"], 1)
        self.assertGreaterEqual(checks["title_exclude"], 1)
        self.assertGreaterEqual(checks["timeout"], 1)
        self.assertTrue(checks["header"])
        self.assertEqual(sum(1 for s in data["sources"]
                             if s.get("schedule") == "weekly"), expected_weekly)


if __name__ == "__main__":
    unittest.main()
