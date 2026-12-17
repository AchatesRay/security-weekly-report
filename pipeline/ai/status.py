"""AI 增强段的运行状态与后台只读视图。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..utils import AI_STATUS_PATH, atomic_write
from . import audit
from .budget import usage_status
from .config import load_ai_config, public_config

CST = timezone(timedelta(hours=8))


def read_status() -> dict:
    try:
        data = json.loads(Path(AI_STATUS_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_status(patch: dict) -> dict:
    data = read_status()
    data.update(patch or {})
    data["updated_at"] = datetime.now(CST).isoformat(timespec="seconds")
    atomic_write(AI_STATUS_PATH, data)
    return data


def public_status() -> dict:
    cfg = load_ai_config()
    status = read_status()
    usage = usage_status(float(cfg.get("daily_budget_yuan", 3.0)))
    errors = [x for x in audit.recent(40) if x.get("event") == "error"][-8:]
    return {
        "config": public_config(cfg),
        "usage": usage,
        "last_run": status,
        "recent_errors": errors,
    }
