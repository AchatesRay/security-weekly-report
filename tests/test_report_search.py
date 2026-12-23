"""报告页站内搜索的回归测试（模板控件 + 前端纯函数行为）。

无 Node.js 环境时跳过行为测试；模板标记断言始终执行。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "weekly_report.html"


def _render_report() -> str:
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(str(ROOT / "templates")), autoescape=True)
    return env.get_template("weekly_report.html").render(
        digest=None,
        brief_meta_json="{}",
        brief_items_json="[]",
        week_str="2026-12-22",
        window_days=14,
        date_range="",
        generate_time="",
        total_count=0,
        review_count=0,
        groups={},
        json_items=[],
        brief_items=[],
        brief_meta={"items": []},
        translation_warning="",
        cat_names=[],
        cat_counts=[],
    )


def _search_harness() -> str:
    text = TEMPLATE.read_text(encoding="utf-8")
    start = text.index("  var _SEARCH_QUAL_RE")
    end = text.index("  function applySearchInput(){", start)
    block = text[start:end]
    return (
        "var catBy = {\n"
        "  0: {name:'AI/LLM 安全', short:'AI安全', prefix:'①'},\n"
        "  1: {name:'威胁情报与攻防对抗', short:'威胁情报', prefix:'②'}\n"
        "};\n"
        "function catOf(i){ return catBy[i] || {name:'其他', short:'其他', prefix:'', i:i}; }\n"
        "var state = { search: '' };\n"
        + block
        + """
function assert(cond, msg){ if(!cond) throw new Error('ASSERT: ' + msg); }
var items = [
  {id:'a', title:'OpenAI 发布新模型', ai:'模型在攻击测试中表现突出', summary:'',
   source:'The Hacker News', cat:0, category:'① AI/LLM 安全', type:'News', date:'2026-12-20', raw:142, score:100},
  {id:'b', title:'某漏洞在野利用', ai:'攻击者利用漏洞', summary:'',
   source:'安全内参', cat:1, category:'② 威胁情报与攻防对抗', type:'分析', date:'2026-12-10', raw:88, score:88},
  {id:'c', title:'Phrase with Space 事件', ai:'短语测试', summary:'',
   source:'BleepingComputer', cat:1, category:'② 威胁情报与攻防对抗', type:'News', date:'2026-12-22', raw:60, score:60}
];
function run(q){ state.search = q; var c = _compileCurrentSearch(); return items.filter(function(x){ return _itemMatchesSearch(x, c); }).map(function(x){ return x.id; }).join(','); }
assert(run('OpenAI') === 'a', 'title match');
assert(run('攻击测试') === 'a', 'preview match');
assert(run('源:内参') === 'b', 'source qualifier');
assert(run('源:"The Hacker"') === 'a', 'quoted source qualifier');
assert(run('类:AI') === 'a', 'category qualifier');
assert(run('类:威胁') === 'b,c', 'category short qualifier');
assert(run('分:>100') === 'a', 'score gt raw');
assert(run('分:<=88') === 'b,c', 'score lte raw');
assert(run('after:2026-12-20') === 'a,c', 'after date');
assert(run('after:2026-12-10 before:2026-12-20') === 'a,b', 'date range');
assert(run('"Phrase with Space"') === 'c', 'quoted phrase');
assert(run('OpenAI -源:Hacker') === '', 'negated source');
assert(run('-类:AI') === 'b,c', 'negated category');
assert(run('OpenAI 攻击') === 'a', 'AND terms across fields');
assert(run('攻击 源:安全内参') === 'b', 'AND term plus source');
assert(run('事件 -攻击') === 'c', 'AND with negation');
assert(run('模型 -源:安全内参') === 'a', 'negation keeps others');
assert(run('不存在的词') === '', 'no match');
console.log('SEARCH_BEHAVIOR_OK');
"""
    )


class ReportSearchTemplateTest(unittest.TestCase):
    def test_template_exposes_search_controls_and_url_param(self):
        html = _render_report()
        self.assertIn('id="searchInput"', html)
        self.assertIn("data-search-clear", html)
        self.assertIn("q.get('q')", html)
        self.assertIn("q.set('q'", html)
        self.assertIn("e.key === '/'", html)
        self.assertIn("ctrlKey", html)
        self.assertIn("_SEARCH_QUAL_RE", html)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 才能执行前端脚本测试")
    def test_rendered_scripts_have_valid_syntax(self):
        html = _render_report()
        scripts = re.findall(r"<script(?![^>]*application/json)[^>]*>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 2)
        with tempfile.TemporaryDirectory() as tmp:
            for i, script in enumerate(scripts):
                path = Path(tmp) / f"s{i}.js"
                path.write_text(script, encoding="utf-8")
                proc = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 才能执行前端脚本测试")
    def test_search_matcher_behaviour(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "search_test.js"
            path.write_text(_search_harness(), encoding="utf-8")
            proc = subprocess.run(["node", str(path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("SEARCH_BEHAVIOR_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
