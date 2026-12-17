"""AI 用量与日预算。

费用按 DeepSeek 官方 2026-12-14 定价估算，统一乘 1.15 余量：
- 空闲时段：输入缓存命中 ¥0.02/M、未命中 ¥1/M、输出 ¥4/M
- 高峰时段：输入缓存命中 ¥0.04/M、未命中 ¥2/M、输出 ¥8/M
高峰为北京时间周一至周五 09:00–12:00、14:00–18:00。
"""

from __future__ import annotations

import json
import math
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..utils import AI_USAGE_PATH, atomic_write

CST = timezone(timedelta(hours=8))
MARGIN = 1.15

# (cache_hit, cache_miss, output) 元 / 百万 token
RATES_OFF_PEAK = (0.02, 1.0, 4.0)
RATES_PEAK = (0.04, 2.0, 8.0)

_lock = threading.RLock()


def now_cst() -> datetime:
    return datetime.now(CST)


def today_key() -> str:
    return now_cst().strftime("%Y-%m-%d")


def is_peak(dt: datetime | None = None) -> bool:
    dt = dt or now_cst()
    if dt.weekday() >= 5:
        return False
    minutes = dt.hour * 60 + dt.minute
    return (9 * 60 <= minutes < 12 * 60) or (14 * 60 <= minutes < 18 * 60)


def estimate_tokens(text: str) -> int:
    """中文场景保守估算：约 1.5 字符 / token。"""
    return max(1, math.ceil(len(text or "") / 1.5))


def cost_yuan(input_tokens: int, output_tokens: int,
              cache_hit_tokens: int = 0, peak: bool | None = None) -> float:
    hit_rate, miss_rate, out_rate = RATES_PEAK if (
        is_peak() if peak is None else peak) else RATES_OFF_PEAK
    miss_tokens = max(0, int(input_tokens) - int(cache_hit_tokens))
    cost = (
        int(cache_hit_tokens) * hit_rate
        + miss_tokens * miss_rate
        + int(output_tokens) * out_rate
    ) / 1_000_000
    return round(cost * MARGIN, 6)


def worst_case_cost(input_chars: int, max_output_tokens: int) -> float:
    """预算预检用高峰价、按缓存未命中估算，宁严勿松。"""
    return cost_yuan(estimate_tokens("x" * input_chars),
                     max_output_tokens, peak=True)


class BudgetLedger:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path or AI_USAGE_PATH)

    def _empty(self) -> dict:
        return {
            "date": today_key(), "cost_yuan": 0.0, "calls": 0,
            "input_tokens": 0, "output_tokens": 0,
            "cache_hit_tokens": 0, "by_task": {}, "budget_exhausted": False,
        }

    def load(self) -> dict:
        with _lock:
            data = {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
            if not isinstance(data, dict) or data.get("date") != today_key():
                data = self._empty()
            base = self._empty()
            base.update(data)
            base["by_task"] = data.get("by_task") if isinstance(
                data.get("by_task"), dict) else {}
            return base

    def remaining(self, limit_yuan: float) -> float:
        return max(0.0, float(limit_yuan) - float(self.load().get("cost_yuan", 0)))

    def can_spend(self, estimate_yuan: float, limit_yuan: float) -> bool:
        return estimate_yuan <= self.remaining(limit_yuan) + 1e-9

    def mark_exhausted(self) -> None:
        with _lock:
            data = self.load()
            data["budget_exhausted"] = True
            atomic_write(self.path, data)

    def reserve(self, estimate_yuan: float, limit_yuan: float) -> bool:
        """调用前先占住预估费用，避免并发调用一起越过硬上限。"""
        with _lock:
            data = self.load()
            spent = float(data.get("cost_yuan", 0))
            if spent + float(estimate_yuan) > float(limit_yuan) + 1e-9:
                data["budget_exhausted"] = True
                atomic_write(self.path, data)
                return False
            data["cost_yuan"] = round(spent + float(estimate_yuan), 6)
            data["reserved_yuan"] = round(
                float(data.get("reserved_yuan", 0)) + float(estimate_yuan), 6)
            atomic_write(self.path, data)
            return True

    def release(self, reserved_yuan: float) -> None:
        with _lock:
            data = self.load()
            data["cost_yuan"] = round(max(
                0.0, float(data.get("cost_yuan", 0)) - float(reserved_yuan)), 6)
            data["reserved_yuan"] = round(max(
                0.0, float(data.get("reserved_yuan", 0)) - float(reserved_yuan)), 6)
            atomic_write(self.path, data)

    def settle(self, task: str, reserved_yuan: float, usage: dict,
               cost: float) -> dict:
        """把预占金额替换成实际金额，并累计调用与 token。"""
        with _lock:
            data = self.load()
            data["cost_yuan"] = round(max(
                0.0, float(data.get("cost_yuan", 0))
                - float(reserved_yuan) + float(cost)), 6)
            data["reserved_yuan"] = round(max(
                0.0, float(data.get("reserved_yuan", 0)) - float(reserved_yuan)), 6)
            usage = usage if isinstance(usage, dict) else {}
            input_tokens = int(usage.get("prompt_tokens") or 0)
            output_tokens = int(usage.get("completion_tokens") or 0)
            hit_tokens = int(usage.get("prompt_cache_hit_tokens") or 0)
            data["calls"] = int(data.get("calls", 0)) + 1
            data["input_tokens"] = int(data.get("input_tokens", 0)) + input_tokens
            data["output_tokens"] = int(data.get("output_tokens", 0)) + output_tokens
            data["cache_hit_tokens"] = int(
                data.get("cache_hit_tokens", 0)) + hit_tokens
            by_task = data.setdefault("by_task", {})
            row = by_task.setdefault(task, {"calls": 0, "cost_yuan": 0.0,
                                            "input_tokens": 0, "output_tokens": 0})
            row["calls"] = int(row.get("calls", 0)) + 1
            row["cost_yuan"] = round(float(row.get("cost_yuan", 0)) + cost, 6)
            row["input_tokens"] = int(row.get("input_tokens", 0)) + input_tokens
            row["output_tokens"] = int(row.get("output_tokens", 0)) + output_tokens
            atomic_write(self.path, data)
            return data

    def record(self, task: str, usage: dict, cost: float) -> dict:
        with _lock:
            data = self.load()
            usage = usage if isinstance(usage, dict) else {}
            input_tokens = int(usage.get("prompt_tokens") or 0)
            output_tokens = int(usage.get("completion_tokens") or 0)
            hit_tokens = int(usage.get("prompt_cache_hit_tokens") or 0)
            data["calls"] = int(data.get("calls", 0)) + 1
            data["input_tokens"] = int(data.get("input_tokens", 0)) + input_tokens
            data["output_tokens"] = int(data.get("output_tokens", 0)) + output_tokens
            data["cache_hit_tokens"] = int(
                data.get("cache_hit_tokens", 0)) + hit_tokens
            data["cost_yuan"] = round(
                float(data.get("cost_yuan", 0)) + float(cost), 6)
            by_task = data.setdefault("by_task", {})
            row = by_task.setdefault(task, {"calls": 0, "cost_yuan": 0.0,
                                            "input_tokens": 0, "output_tokens": 0})
            row["calls"] = int(row.get("calls", 0)) + 1
            row["cost_yuan"] = round(float(row.get("cost_yuan", 0)) + cost, 6)
            row["input_tokens"] = int(row.get("input_tokens", 0)) + input_tokens
            row["output_tokens"] = int(row.get("output_tokens", 0)) + output_tokens
            atomic_write(self.path, data)
            return data


def usage_status(limit_yuan: float | None = None) -> dict:
    data = BudgetLedger().load()
    if limit_yuan is not None:
        data["limit_yuan"] = float(limit_yuan)
        data["remaining_yuan"] = round(
            max(0.0, float(limit_yuan) - float(data.get("cost_yuan", 0))), 6)
        data["used_ratio"] = round(
            min(1.0, float(data.get("cost_yuan", 0)) / float(limit_yuan)), 4
        ) if limit_yuan else 0.0
    return data
