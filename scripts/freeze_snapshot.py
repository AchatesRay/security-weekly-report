#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""冻结一次真实运行的输入与期望输出（阶段 0 安全网）。

产物目录结构::

    <out>/
      manifest.json              # 文件哈希、配置哈希、git 版本、报告摘要
      report_manifest.json       # 页面/条目级期望输出（report_diff 口径）
      translated_items.json.gz   # 冻结输入（优先；没有则 classified_items.json.gz）
      classified_items.json.gz   # 可选
      rolling_items.json.gz      # 滚动库（报告生成输入）
      published_ledger.json      # 跨周台账（如存在）
      config/*.json              # 评分/设置/信源配置快照（不含密钥）

用法::

    python scripts/freeze_snapshot.py --out /tmp/run_2026-12-10
    python scripts/freeze_snapshot.py --data data --reports reports --out ...
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import report_diff  # noqa: E402


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _gzip_write(src: Path, dest: Path) -> dict:
    raw = src.read_bytes()
    # mtime=0 让同样的输入得到同样的 .gz，便于跨会话核对。
    with gzip.GzipFile(filename="", mode="wb", fileobj=dest.open("wb"), mtime=0) as gz:
        gz.write(raw)
    return {
        "source": str(src),
        "bytes": len(raw),
        "sha256": _sha_bytes(raw),
        "stored": dest.name,
        "stored_bytes": dest.stat().st_size,
        "stored_sha256": _sha_file(dest),
    }


def _copy(src: Path, dest: Path) -> dict:
    shutil.copyfile(src, dest)
    return {
        "source": str(src),
        "bytes": src.stat().st_size,
        "sha256": _sha_file(src),
        "stored": dest.name,
        "stored_bytes": dest.stat().st_size,
        "stored_sha256": _sha_file(dest),
    }


def _git_rev(project: Path = ROOT) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(project), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def freeze(data: Path, reports: Path, out: Path, *,
           project: Path = ROOT,
           include_translate_cache: bool = False,
           include_raw: bool = False,
           include_assets: bool = True) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}
    missing: list[str] = []

    raw = data / "raw_items.json"
    translated = data / "translated_items.json"
    classified = data / "classified_items.json"
    rolling = data / "state" / "rolling_items.json"
    ledger = data / "state" / "published_ledger.json"
    cache = data / "state" / "translate_cache.json"

    if include_raw and raw.exists():
        files["raw_items"] = _gzip_write(raw, out / "raw_items.json.gz")
    elif include_raw:
        missing.append("data/raw_items.json")

    if translated.exists():
        files["translated_items"] = _gzip_write(
            translated, out / "translated_items.json.gz")
    elif classified.exists():
        files["classified_items"] = _gzip_write(
            classified, out / "classified_items.json.gz")
    else:
        missing.append("data/translated_items.json 或 data/classified_items.json")

    # 冻结输入时 classified 也一并保留：摘要/分类回归会用到。
    if classified.exists() and "classified_items" not in files:
        files["classified_items"] = _gzip_write(
            classified, out / "classified_items.json.gz")

    if rolling.exists():
        files["rolling_items"] = _gzip_write(
            rolling, out / "rolling_items.json.gz")
    else:
        missing.append("data/state/rolling_items.json")

    if ledger.exists():
        files["published_ledger"] = _copy(ledger, out / "published_ledger.json")

    if include_translate_cache and cache.exists():
        files["translate_cache"] = _gzip_write(
            cache, out / "translate_cache.json.gz")

    config_dir = out / "config"
    config_dir.mkdir(exist_ok=True)
    config_hashes = {}
    for name in ("settings.json", "scoring_keywords.json", "favorite_tags.json"):
        src = project / "config" / name
        if src.exists():
            payload = src.read_bytes()
            config_hashes[name] = {
                "bytes": len(payload), "sha256": _sha_bytes(payload)}
            (config_dir / name).write_bytes(payload)
    source_cfg = project / "config" / "source_config.yaml"
    if source_cfg.exists():
        payload = source_cfg.read_bytes()
        config_hashes["source_config.yaml"] = {
            "bytes": len(payload), "sha256": _sha_bytes(payload)}
        (config_dir / "source_config.yaml").write_bytes(payload)

    report_manifest = report_diff.build_manifest(
        reports, include_assets=include_assets)
    (out / "report_manifest.json").write_text(
        json.dumps(report_manifest, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8", newline="\n")

    manifest = {
        "kind": "securityinfo-phase0-snapshot",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_head": _git_rev(project),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "edition": report_manifest.get("edition"),
        "files": files,
        "missing": missing,
        "config_hashes": config_hashes,
        "report": {
            "accepted": (report_manifest.get("counts") or {}).get("accepted"),
            "review": (report_manifest.get("counts") or {}).get("review"),
            "item_json": (report_manifest.get("counts") or {}).get("item_json"),
            "html_bytes": report_manifest.get("html_bytes"),
            "report_manifest_sha256": _sha_file(out / "report_manifest.json"),
        },
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8", newline="\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="冻结一次运行的输入/输出（阶段 0）")
    ap.add_argument("--project", default=str(ROOT),
                    help="项目根（配置快照与 git 版本从这里取）")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--reports", default=str(ROOT / "reports"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--include-translate-cache", action="store_true",
                    help="把翻译缓存也冻结（较大；默认不冻结）")
    ap.add_argument("--include-raw", action="store_true",
                    help="把 data/raw_items.json 也冻结（可完整重放；较大）")
    ap.add_argument("--skip-assets", action="store_true",
                    help="报告 manifest 不统计 assets/")
    ap.add_argument("--allow-nonempty", action="store_true",
                    help="允许输出目录已有文件（默认拒绝，避免混入旧快照）")
    args = ap.parse_args(argv)

    out = Path(args.out)
    if out.exists() and any(out.iterdir()) and not args.allow_nonempty:
        print(f"[ERROR] 输出目录非空：{out}（加 --allow-nonempty 覆盖）")
        return 2
    data = Path(args.data)
    reports = Path(args.reports)
    if not reports.exists():
        print(f"[ERROR] 找不到 reports：{reports}")
        return 2

    try:
        manifest = freeze(
            data, reports, out, project=Path(args.project),
            include_translate_cache=args.include_translate_cache,
            include_raw=args.include_raw,
            include_assets=not args.skip_assets)
    except Exception as exc:
        print(f"[ERROR] 冻结失败：{exc}")
        return 2

    print(f"[OK] 快照已写入 {out}")
    print(f"     edition={manifest['edition']} "
          f"accepted={manifest['report']['accepted']} "
          f"review={manifest['report']['review']} "
          f"item_json={manifest['report']['item_json']}")
    for key, info in manifest["files"].items():
        print(f"     {key}: {info['bytes']}B -> {info['stored']} "
              f"({info['stored_bytes']}B)")
    if manifest["missing"]:
        print(f"[WARN] 缺失：{', '.join(manifest['missing'])}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
