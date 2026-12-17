"""AI 调用审计：每次调用一行 JSONL，只追加。

记录模型、提示词版本、token、费用、耗时、是否缓存、错误原因。
审计文件位于 data/state/，不参与报告渲染，也不进 INTERMEDIATE_FILES。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..utils import AI_AUDIT_PATH

CST = timezone(timedelta(hours=8))
_lock = threading.Lock()
_MAX_BYTES = 5 * 1024 * 1024


def append(event: dict) -> None:
    row = {"ts": datetime.now(CST).isoformat(timespec="seconds")}
    row.update(event or {})
    path = Path(AI_AUDIT_PATH)
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.exists() and path.stat().st_size > _MAX_BYTES:
                backup = path.with_suffix(".jsonl.1")
                path.replace(backup)
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def recent(limit: int = 50) -> list[dict]:
    path = Path(AI_AUDIT_PATH)
    if not path.exists():
        return []
    rows = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()[-max(1, int(limit)):]
        for line in lines:
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except ValueError:
                continue
    except OSError:
        return []
    return rows
