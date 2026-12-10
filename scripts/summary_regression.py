#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""摘要回归：用冻结样本校验抽取式摘要是否逐条退化。

冻结样本来自 2026-12-10 生产 `classified_items.json`，期望摘要取自同次
`translated_items.json`（当前代码 75/75 一致）。只比较 `ai_summary` 与
`ai_summary_kind`，不要求摘要长度/格式之外的任何变化。

用法::

    python scripts/summary_regression.py
    python scripts/summary_regression.py --input tests/fixtures/summary_75.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "summary_75.json.gz"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="摘要抽取回归（冻结 75 条）")
    ap.add_argument("--input", default=str(DEFAULT_FIXTURE))
    ap.add_argument("--allow-missing", action="store_true",
                    help="允许样本缺失（仅调试用）")
    args = ap.parse_args(argv)

    path = Path(args.input)
    if not path.exists():
        print(f"[ERROR] 找不到摘要样本：{path}")
        return 2
    raw = (gzip.open(path, "rt", encoding="utf-8-sig").read()
           if path.suffix == ".gz" else path.read_text(encoding="utf-8-sig"))
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        print("[ERROR] 样本必须是非空 JSON 数组")
        return 2

    from pipeline.steps.llm_processor import process

    items = [dict(x) for x in rows]
    process(items)
    got = {x.get("item_id"): x for x in items}

    missing = []
    diffs = []
    for row in rows:
        item_id = row.get("item_id")
        out = got.get(item_id)
        if out is None:
            missing.append(item_id)
            continue
        exp_summary = row.get("golden_ai_summary", "")
        exp_kind = row.get("golden_ai_summary_kind", "")
        if out.get("ai_summary") != exp_summary or out.get("ai_summary_kind") != exp_kind:
            diffs.append({
                "item_id": item_id,
                "title": (row.get("title") or "")[:60],
                "expected_kind": exp_kind,
                "actual_kind": out.get("ai_summary_kind"),
                "expected_len": len(exp_summary),
                "actual_len": len(out.get("ai_summary") or ""),
            })

    ok_count = len(rows) - len(missing) - len(diffs)
    print("=" * 68)
    print(f"摘要回归：{ok_count}/{len(rows)} 一致"
          f"（缺失 {len(missing)}，差异 {len(diffs)}）")
    if missing:
        print(f"缺失 item_id：{missing[:10]}")
    for d in diffs:
        print(f"  [DIFF] {d['item_id']} {d['title']} | "
              f"kind {d['expected_kind']} -> {d['actual_kind']} | "
              f"len {d['expected_len']} -> {d['actual_len']}")
    ok = not missing and not diffs
    print("[PASS] 摘要逐条一致" if ok else "[FAIL] 摘要出现差异")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
