#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机配置 CLI（不依赖网页后台）。

用途：在本地直接检查配置、查看信源、启停信源或切换每日/每周抓取。
网页配置后台仍保留，二者修改的是同一份文件；本工具只改指定字段，
保留信源块里的注释、timeout、scraper_config、title_exclude 等扩展字段。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config_server as base  # noqa: E402

CONFIG_DIR = ROOT / "config"
SOURCES_PATH = CONFIG_DIR / "source_config.yaml"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
CATEGORIES_PATH = CONFIG_DIR / "categories.json"
SCORING_PATH = CONFIG_DIR / "scoring_keywords.json"


def _load_sources() -> list[dict]:
    return yaml.safe_load(SOURCES_PATH.read_text(encoding="utf-8"))["sources"]


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件 + os.replace；不依赖 pipeline 的抓取依赖。"""
    import os

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))
    os.replace(tmp, path)


def cmd_check(_args) -> int:
    ok = True
    try:
        base.validate_sources_yaml(SOURCES_PATH.read_text(encoding="utf-8"))
        sources = _load_sources()
        daily = sum(1 for s in sources
                    if s.get("enabled", True) and s.get("schedule") != "weekly")
        weekly = sum(1 for s in sources
                     if s.get("enabled", True) and s.get("schedule") == "weekly")
        disabled = sum(1 for s in sources if not s.get("enabled", True))
        print(f"[OK] source_config.yaml: {len(sources)} 条"
              f"（每日 {daily} / 每周 {weekly} / 停用 {disabled}）")
    except Exception as e:
        ok = False
        print(f"[FAIL] source_config.yaml: {e}")

    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        allowed = base.sanitize_settings(settings)
        if allowed != settings:
            raise ValueError("settings.json 含未白名单字段，后台保存会被丢弃")
        print("[OK] settings.json")
    except Exception as e:
        ok = False
        print(f"[FAIL] settings.json: {e}")

    try:
        cats = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8"))
        rows = cats.get("categories") if isinstance(cats, dict) else None
        if not isinstance(rows, list) or not rows:
            raise ValueError("categories 必须是非空数组")
        names = [r.get("name") for r in rows if isinstance(r, dict)]
        if not all(names) or len(names) != len(set(names)):
            raise ValueError("分类 name 不能为空或重复")
        print(f"[OK] categories.json: {len(rows)} 类")
    except Exception as e:
        ok = False
        print(f"[FAIL] categories.json: {e}")

    try:
        scoring = json.loads(SCORING_PATH.read_text(encoding="utf-8"))
        base.validate_scoring_config(scoring)
        print("[OK] scoring_keywords.json")
    except Exception as e:
        ok = False
        print(f"[FAIL] scoring_keywords.json: {e}")

    return 0 if ok else 1


def cmd_sources(args) -> int:
    sources = _load_sources()
    rows = sources
    if args.group:
        rows = [s for s in rows if s.get("group") == args.group]
    for s in rows:
        state = "on " if s.get("enabled", True) else "off"
        schedule = s.get("schedule", "daily")
        print(f"{state}\t{schedule:6}\t{s.get('group', ''):8}\t{s['name']}")
    print(f"\n共 {len(rows)} 条")
    return 0


def _find_block(lines: list[str], name: str) -> tuple[int, int]:
    starts = [i for i, ln in enumerate(lines)
              if re.match(r"^- name:\s*", ln)]
    for idx, start in enumerate(starts):
        found = re.match(r"^- name:\s*(.+?)\s*$", lines[start]).group(1)
        if found == name:
            return start, starts[idx + 1] if idx + 1 < len(starts) else len(lines)
    raise KeyError(name)


def _set_field(block: list[str], key: str, value: str | None) -> None:
    """设置或删除块内字段；value=None 表示删除。"""
    pat = re.compile(rf"^\s*{re.escape(key)}:\s*")
    hits = [i for i, ln in enumerate(block) if pat.match(ln)]
    if value is None:
        for i in reversed(hits):
            block.pop(i)
        return
    line = f"  {key}: {value}"
    if hits:
        block[hits[0]] = line
        for i in reversed(hits[1:]):
            block.pop(i)
        return
    # 插在块尾注释/空行之前
    at = len(block)
    for i in range(1, len(block)):
        if not block[i].strip() or block[i].lstrip().startswith("#"):
            at = i
            break
    block.insert(at, line)


def cmd_source(args) -> int:
    text = SOURCES_PATH.read_text(encoding="utf-8")
    lines = text.splitlines()
    start, end = _find_block(lines, args.name)
    block = lines[start:end]
    changed = False
    if args.enable:
        _set_field(block, "enabled", "true")
        changed = True
    if args.disable:
        _set_field(block, "enabled", "false")
        changed = True
    if args.schedule:
        if args.schedule == "daily":
            _set_field(block, "schedule", None)
        else:
            _set_field(block, "schedule", "weekly")
        changed = True
    if not changed:
        print("没有指定修改项；用 --enable/--disable/--schedule", file=sys.stderr)
        return 2
    new_text = "\n".join(lines[:start] + block + lines[end:]) + "\n"
    # 先校验、再写盘；任何语法或结构错误都不落盘
    base.validate_sources_yaml(new_text)
    _atomic_write_text(SOURCES_PATH, new_text)
    parsed = yaml.safe_load(new_text)["sources"]
    row = next(s for s in parsed if s["name"] == args.name)
    print(f"[OK] {args.name}: enabled={row.get('enabled', True)} "
          f"schedule={row.get('schedule', 'daily')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SecurityInfo 本机配置 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="校验全部配置文件")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("sources", help="列出信源")
    p.add_argument("--group", default="")
    p.set_defaults(func=cmd_sources)
    p = sub.add_parser("source", help="启停信源或切换每日/每周抓取")
    p.add_argument("name")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--enable", action="store_true")
    g.add_argument("--disable", action="store_true")
    p.add_argument("--schedule", choices=("daily", "weekly"))
    p.set_defaults(func=cmd_source)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
