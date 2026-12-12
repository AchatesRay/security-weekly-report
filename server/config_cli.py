#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机配置只读校验（不依赖网页后台）。

用法：python server/config_cli.py check
只校验配置文件结构，不修改任何文件；信源启停与频率切换请用管理后台。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
for _p in (SERVER_DIR, ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import config_server as base  # noqa: E402

CONFIG_DIR = ROOT / "config"
SOURCES_PATH = CONFIG_DIR / "source_config.yaml"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
CATEGORIES_PATH = CONFIG_DIR / "categories.json"
SCORING_PATH = CONFIG_DIR / "scoring_keywords.json"


def cmd_check(_args) -> int:
    ok = True
    try:
        text = SOURCES_PATH.read_text(encoding="utf-8")
        base.validate_sources_yaml(text)
        sources = yaml.safe_load(text)["sources"]
        enabled = [s for s in sources if s.get("enabled", True)]
        weekly = sum(1 for s in enabled if s.get("schedule") == "weekly")
        print(f"[OK] source_config.yaml: {len(sources)} 条"
              f"（每日 {len(enabled) - weekly} / 每周 {weekly} / "
              f"停用 {len(sources) - len(enabled)}）")
    except Exception as e:
        ok = False
        print(f"[FAIL] source_config.yaml: {e}")

    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if base.sanitize_settings(settings) != settings:
            raise ValueError("settings.json 含未白名单字段，后台保存会被丢弃")
        print("[OK] settings.json")
    except Exception as e:
        ok = False
        print(f"[FAIL] settings.json: {e}")

    try:
        rows = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8")).get("categories")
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
        base.validate_scoring_config(json.loads(SCORING_PATH.read_text(encoding="utf-8")))
        print("[OK] scoring_keywords.json")
    except Exception as e:
        ok = False
        print(f"[FAIL] scoring_keywords.json: {e}")

    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="SecurityInfo 本机配置只读校验")
    parser.add_argument("cmd", choices=("check",), nargs="?", default="check")
    parser.parse_args()
    return cmd_check(None)


if __name__ == "__main__":
    sys.exit(main())
