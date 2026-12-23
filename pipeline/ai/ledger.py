"""AI 运行账本：把一次管道里各阶段的统计汇总成可查询的运行报告。

设计约束：
* 只读预算与任务统计，不改变任何计费、鉴权或报告行为；
* 所有写入失败都吞掉，账本永远不能拖垮日报；
* 记录里只有计数、费用、错误摘要与提示词版本，不含正文与密钥。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..utils import (AI_RUN_CURRENT_PATH, AI_RUN_LATEST_PATH, AI_RUNS_PATH,
                     atomic_write, atomic_write_text)
from .budget import usage_status
from .prompts import get_prompt_version

CST = timezone(timedelta(hours=8))
_LOCK = threading.Lock()
HISTORY_LIMIT = 90

TASK_ORDER = ("summary", "digest", "review", "category", "quality", "dedup")
TASK_LABELS = {
    "summary": "摘要重写",
    "digest": "日报综述",
    "review": "灰区二审",
    "category": "分类复核",
    "quality": "正文质检",
    "dedup": "同事件去重",
}
_STATUS_LABELS = {
    "ok": "完成",
    "warn": "有失败",
    "off": "已关闭",
    "skipped": "已跳过",
    "not_run": "未运行",
}
_SKIP_LABELS = {
    "ai_disabled": "AI 总开关关闭",
    "key_missing": "缺少 API 密钥",
    "all_tasks_off": "四项判断任务均为关闭",
}


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _snapshot() -> dict:
    """当日用量快照；阶段结束与开跑时的差值就是本轮花费。"""
    try:
        usage = usage_status()
        by_task = {}
        for name, row in (usage.get("by_task") or {}).items():
            if not isinstance(row, dict):
                continue
            by_task[str(name)] = {
                "calls": int(row.get("calls") or 0),
                "cost_yuan": float(row.get("cost_yuan") or 0),
            }
        return {
            "cost_yuan": float(usage.get("cost_yuan") or 0),
            "calls": int(usage.get("calls") or 0),
            "by_task": by_task,
            "budget_exhausted": bool(usage.get("budget_exhausted")),
        }
    except Exception:
        return {"cost_yuan": 0.0, "calls": 0, "by_task": {},
                "budget_exhausted": False}


def _ai_flags() -> dict:
    """记录开跑时的总开关与密钥状态，供收尾判定“未调用”的真实原因。"""
    try:
        from .config import load_ai_config
        cfg = load_ai_config()
        has_model_key = any(
            isinstance(m, dict) and m.get("has_own_key")
            for m in (cfg.get("models") or []))
        return {"ai_enabled": bool(cfg.get("enabled")),
                "key_present": bool(cfg.get("api_key")) or has_model_key}
    except Exception:
        return {"ai_enabled": None, "key_present": None}


def _task_model_map() -> dict:
    """记录每个任务本轮解析到的模型名（分任务路由）。"""
    try:
        from .config import load_ai_config, resolve_model
        cfg = load_ai_config()
        return {task: resolve_model(cfg, task) for task in TASK_ORDER}
    except Exception:
        return {}


def begin_run(run_id: str) -> None:
    """管道开始时建立本轮快照；失败静默（账本不能中断管道）。"""
    with _LOCK:
        try:
            atomic_write(AI_RUN_CURRENT_PATH, {
                "run_id": str(run_id or ""),
                "started_at": _now(),
                "stages": {},
                "usage_start": _snapshot(),
                **_ai_flags(),
            })
        except Exception:
            pass


def record_stage(name: str, stats: dict | None) -> None:
    """记录一个阶段的统计；stats 就是任务函数返回的原样字典。"""
    if not isinstance(stats, dict):
        return
    with _LOCK:
        try:
            data = _read_json(AI_RUN_CURRENT_PATH)
            if not data:
                data = {"run_id": "", "started_at": _now(),
                        "stages": {}, "usage_start": _snapshot()}
            stages = data.get("stages")
            if not isinstance(stages, dict):
                stages = {}
                data["stages"] = stages
            stages[str(name)] = {"recorded_at": _now(), **stats}
            atomic_write(AI_RUN_CURRENT_PATH, data)
        except Exception:
            pass


def _task_usage(start: dict, end: dict, task: str) -> dict:
    row_start = ((start or {}).get("by_task") or {}).get(task) or {}
    row_end = ((end or {}).get("by_task") or {}).get(task) or {}
    calls = max(0, int(row_end.get("calls") or 0)
                - int(row_start.get("calls") or 0))
    cost = max(0.0, float(row_end.get("cost_yuan") or 0)
               - float(row_start.get("cost_yuan") or 0))
    return {"api_calls": calls, "cost_yuan": round(cost, 6)}


def _stage_stats(current: dict, task: str) -> dict:
    stages = current.get("stages") or {}
    if task in ("summary", "digest"):
        stats = stages.get(task)
        return stats if isinstance(stats, dict) else {}
    sidecar = stages.get("sidecar")
    sidecar = sidecar if isinstance(sidecar, dict) else {}
    tasks = sidecar.get("tasks")
    tasks = tasks if isinstance(tasks, dict) else {}
    stats = tasks.get(task)
    if isinstance(stats, dict):
        return stats
    if sidecar.get("skipped"):
        return {"mode": "off", "skipped": sidecar.get("skipped")}
    return {}


def _error_text(row) -> str:
    if isinstance(row, dict):
        item_id = str(row.get("item_id") or row.get("id") or "")
        message = row.get("error") or row.get("message") \
            or json.dumps(row, ensure_ascii=False)
        text = f"{item_id}: {message}" if item_id else str(message)
        return text[:200]
    return str(row)[:200]


def _status(stats: dict) -> str:
    if not stats:
        return "not_run"
    mode = str(stats.get("mode") or "")
    failed = int(stats.get("failed") or 0)
    if failed:
        return "warn"
    if mode == "off":
        return "off"
    if stats.get("skipped") and not stats.get("called"):
        return "skipped"
    return "ok"


def _append_history(payload: dict) -> None:
    rows: list[str] = []
    try:
        rows = [line for line in AI_RUNS_PATH.read_text(
            encoding="utf-8").splitlines() if line.strip()]
    except Exception:
        rows = []
    rows.append(json.dumps(payload, ensure_ascii=False))
    rows = rows[-HISTORY_LIMIT:]
    atomic_write_text(AI_RUNS_PATH, "\n".join(rows) + "\n")


def finalize_run(record: dict | None = None) -> dict | None:
    """管道收尾：汇总各阶段，写最近一次与历史流水。失败静默。"""
    record = record or {}
    with _LOCK:
        try:
            current = _read_json(AI_RUN_CURRENT_PATH) or {}
            start = current.get("usage_start")
            start = start if isinstance(start, dict) else _snapshot()
            end = _snapshot()

            ai_enabled = current.get("ai_enabled")
            key_present = current.get("key_present")
            disabled_reason = ""
            if ai_enabled is False:
                disabled_reason = "ai_disabled"
            elif ai_enabled and key_present is False:
                disabled_reason = "key_missing"

            rows = []
            model_map = _task_model_map()
            for task in TASK_ORDER:
                stats = _stage_stats(current, task)
                usage = _task_usage(start, end, task)
                skip_reason = ""
                if disabled_reason and not stats.get("called"):
                    skip_reason = disabled_reason
                rows.append({
                    "task": task,
                    "label": TASK_LABELS[task],
                    "mode": ("off" if skip_reason
                             else str(stats.get("mode") or "off")),
                    "candidates": int(stats.get("candidates") or 0),
                    "called": int(stats.get("called") or 0),
                    "applied": int(stats.get("applied") or 0),
                    "changed": int(stats.get("changed") or 0),
                    "shadow": int(stats.get("shadow") or 0),
                    "failed": int(stats.get("failed") or 0),
                    "merged": int(stats.get("merged") or 0),
                    "api_calls": usage["api_calls"],
                    "cost_yuan": usage["cost_yuan"],
                    "model": model_map.get(task, ""),
                    "prompt_version": get_prompt_version(task),
                    "status": ("skipped" if skip_reason
                               else _status(stats)),
                    "skip_reason": skip_reason,
                    "errors": [_error_text(x)
                               for x in (stats.get("errors") or [])][:5],
                })

            totals = {
                key: sum(int(row[key]) for row in rows)
                for key in ("candidates", "called", "applied", "changed",
                            "shadow", "failed", "merged")
            }
            totals["cost_yuan"] = round(max(
                0.0,
                float(end.get("cost_yuan") or 0)
                - float(start.get("cost_yuan") or 0)), 6)
            totals["api_calls"] = max(
                0, int(end.get("calls") or 0) - int(start.get("calls") or 0))

            notes: list[str] = []
            if disabled_reason:
                notes.append("AI 总开关关闭，本轮未调用模型" if disabled_reason
                             == "ai_disabled" else "缺少 API 密钥，本轮未调用模型")
            if end.get("budget_exhausted") and not start.get("budget_exhausted"):
                notes.append("本轮触达日预算上限，后续任务已停止调用")
            sidecar = ((current.get("stages") or {}).get("sidecar") or {})
            if isinstance(sidecar, dict):
                if sidecar.get("skipped") and not disabled_reason:
                    notes.append("AI 判断层跳过：" + _SKIP_LABELS.get(
                        str(sidecar.get("skipped")),
                        str(sidecar.get("skipped"))))
                if sidecar.get("write_error"):
                    notes.append("判断层写回失败：" +
                                 str(sidecar.get("write_error"))[:160])
            run_status = str(record.get("status") or "")
            if run_status and run_status != "ok":
                notes.append("管道未完成，只统计已执行的阶段")

            payload = {
                "run_id": str(current.get("run_id")
                              or record.get("run_id") or ""),
                "edition": datetime.now(CST).strftime("%Y-%m-%d"),
                "started_at": str(current.get("started_at")
                                  or record.get("started_at") or ""),
                "finished_at": _now(),
                "elapsed": record.get("elapsed"),
                "pipeline_status": run_status or "unknown",
                "enabled": False if disabled_reason else any(
                    row["mode"] != "off" or row["called"] for row in rows),
                "tasks": rows,
                "totals": totals,
                "notes": notes,
            }
            atomic_write(AI_RUN_LATEST_PATH, payload)
            _append_history(payload)
            try:
                AI_RUN_CURRENT_PATH.unlink()
            except Exception:
                pass
            return payload
        except Exception:
            return None


def read_report(limit: int = 7) -> dict:
    """后台只读视图：最近一次、近 N 次流水、进行中的本轮快照。"""
    latest = _read_json(AI_RUN_LATEST_PATH)
    current = _read_json(AI_RUN_CURRENT_PATH)
    runs: list[dict] = []
    try:
        for line in AI_RUNS_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if isinstance(row, dict):
                runs.append(row)
    except Exception:
        runs = []
    if latest is None and runs:
        latest = runs[-1]
    limit = max(1, int(limit or 7))
    runs = runs[-limit:]
    runs.reverse()
    return {"latest": latest, "runs": runs, "current": current,
            "status_labels": _STATUS_LABELS}
