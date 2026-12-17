"""AI 结果缓存（落盘，跨轮复用）。

缓存键包含任务、提示词版本、模型和完整输入，因此提示词或模型升级后
不会误用旧结果。缓存只存通过结构校验的 JSON 对象。
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from pathlib import Path

from ..utils import AI_CACHE_PATH, atomic_write

_MAX_ENTRIES = 5000
_lock = threading.Lock()


def cache_key(task: str, prompt_version: str, model: str, payload: dict) -> str:
    raw = json.dumps(
        {"task": task, "prompt": prompt_version, "model": model, "input": payload},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AICache:
    def __init__(self, path: Path | str | None = None, max_entries: int = _MAX_ENTRIES):
        self.path = Path(path or AI_CACHE_PATH)
        self.max_entries = max_entries

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def get(self, key: str, ttl_days: int = 30):
        if int(ttl_days) <= 0:
            return None
        with _lock:
            data = self._load()
            entry = data.get(key)
            if not isinstance(entry, dict):
                return None
            try:
                age = time.time() - float(entry.get("ts", 0))
            except (TypeError, ValueError):
                return None
            if age > max(1, int(ttl_days)) * 86400:
                return None
            value = entry.get("value")
            return copy.deepcopy(value) if isinstance(value, (dict, list)) else None

    def set(self, key: str, value: dict) -> None:
        with _lock:
            data = self._load()
            data[key] = {"ts": time.time(), "value": value}
            if len(data) > self.max_entries:
                ordered = sorted(
                    data.items(),
                    key=lambda kv: float(kv[1].get("ts", 0))
                    if isinstance(kv[1], dict) else 0,
                )
                data = dict(ordered[-self.max_entries:])
            atomic_write(self.path, data)
