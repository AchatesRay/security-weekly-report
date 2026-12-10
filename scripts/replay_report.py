#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从冻结快照确定性重放"报告生成 + 移动版"（阶段 0 安全网）。

只跑第 9/10 步，不抓取、不重新评分、不调用翻译 API，因此同一份快照每次得到
同一份内容。适合用来证明阶段 1/2 的"只删冗余、不改结果"。

前置：在项目的**隔离副本**里运行（脚本会写 data/ 与 reports/）。

用法::

    python scripts/replay_report.py \
      --snapshot Output/架构精简分析/fixtures/run_2026-12-10 \
      --manifest-out /tmp/replay_manifest.json \
      --compare-to tests/fixtures/prod_2026-12-10_manifest.json

若 reports/assets 已从生产硬链接/复制过来，图片会复用、不重新下载；没有资产时
仍可生成 HTML，但正文图片会保留外链，manifest 的 content_html 哈希会与生产不同。

退出码：0 = 重放成功且对比通过；1 = 对比失败；2 = 环境/快照错误。
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from pipeline.utils import DATA_DIR, REPORTS_DIR, STATE_DIR  # noqa: E402


def _restore_gz(src: Path, dest: Path, *, force: bool) -> None:
    if dest.exists() and not force:
        print(f"[SKIP] 已存在 {dest}（--force 可覆盖）")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(src, "rb") as f:
        dest.write_bytes(f.read())
    print(f"[RESTORE] {src.name} -> {dest}")


def _restore_copy(src: Path, dest: Path, *, force: bool) -> None:
    if dest.exists() and not force:
        print(f"[SKIP] 已存在 {dest}（--force 可覆盖）")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    print(f"[RESTORE] {src.name} -> {dest}")


def restore_snapshot(snapshot: Path, *, force: bool) -> None:
    required = {
        "translated_items.json.gz": DATA_DIR / "translated_items.json",
        "rolling_items.json.gz": STATE_DIR / "rolling_items.json",
    }
    for name, dest in required.items():
        src = snapshot / name
        if not src.exists():
            raise FileNotFoundError(f"快照缺少必需文件：{src}")
        _restore_gz(src, dest, force=force)

    optional = {
        "classified_items.json.gz": DATA_DIR / "classified_items.json",
    }
    for name, dest in optional.items():
        src = snapshot / name
        if src.exists():
            _restore_gz(src, dest, force=force)

    ledger = snapshot / "published_ledger.json"
    if ledger.exists():
        _restore_copy(ledger, STATE_DIR / "published_ledger.json", force=force)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从冻结快照重放报告（第 9/10 步）")
    ap.add_argument("--snapshot", required=True,
                    help="freeze_snapshot.py 产出的目录")
    ap.add_argument("--force", action="store_true",
                    help="覆盖 data/ 下已有文件（默认跳过）")
    ap.add_argument("--manifest-out", default=None,
                    help="重放后生成 manifest 的路径")
    ap.add_argument("--compare-to", default=None,
                    help="与期望 manifest 对比；有差异返回 1")
    ap.add_argument("--strict-artifacts", action="store_true")
    ap.add_argument("--strict-images", action="store_true")
    ap.add_argument("--allow-html-text-change", action="store_true")
    args = ap.parse_args(argv)

    snapshot = Path(args.snapshot)
    if not snapshot.exists():
        print(f"[ERROR] 找不到快照目录：{snapshot}")
        return 2
    if not (REPORTS_DIR / "assets").exists():
        print("[WARN] reports/assets 不存在：正文图片会保留外链，"
              "content_html 哈希可能与生产不同。")

    try:
        restore_snapshot(snapshot, force=args.force)
    except Exception as exc:
        print(f"[ERROR] 恢复快照失败：{exc}")
        return 2

    try:
        from pipeline.steps.report_generator import generate_report

        print("[REPLAY] 生成单份响应式报告...")
        generate_report()
    except Exception as exc:
        print(f"[ERROR] 重放失败：{type(exc).__name__}: {exc}")
        return 2

    if args.manifest_out:
        import report_diff
        manifest = report_diff.build_manifest(REPORTS_DIR)
        out = Path(args.manifest_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
                       encoding="utf-8", newline="\n")
        c = manifest["counts"]
        print(f"[OK] manifest -> {out}（accepted={c['accepted']} "
              f"review={c['review']} item_json={c['item_json']}）")

        if args.compare_to:
            import report_diff as rd
            old = json.loads(Path(args.compare_to).read_text(encoding="utf-8-sig"))
            result = rd.compare_manifests(
                old, manifest, strict_artifacts=args.strict_artifacts,
                strict_images=args.strict_images,
                allow_html_text_change=args.allow_html_text_change)
            rd._print_result(result)
            return 0 if result["ok"] else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
