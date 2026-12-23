"""标注、AI 反馈与 AI 运行账本的只读洞察聚合。

约束：
- **只读**：不写任何文件，不提供写接口，不参与管道，不影响配置。
- 数据来源全部在 ``data/state/``：
  - ``annotations/annotations-YYYY-MM.jsonl``（选文标注，含 clear 撤销事件）
  - ``ai_feedback.jsonl``（报告页 AI 建议反馈）
  - ``ai_run_latest.json`` / ``ai_runs.jsonl``（AI 运行账本）
  - ``rolling_items.json``（只用于给反馈补标题/来源，读不到就留空）
- 缺失/损坏文件按空数据处理，不抛异常到后台接口。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from .annotations import AnnotationStore, LEGACY_REASON_LABELS, REASONS
from .utils import STATE_DIR

FEEDBACK_LIMIT = 20000
RUNS_LIMIT = 2000
DAILY_DAYS = 14
RECENT_LIMIT = 20


def _read_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
        return value
    except (OSError, ValueError):
        return default


def _read_jsonl(path: Path, max_lines: int = FEEDBACK_LIMIT) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for line in lines[-max_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _day(ts) -> str:
    text = str(ts or "")
    return text[:10] if len(text) >= 10 and text[4:5] == "-" else ""


def _last_days(days: int = DAILY_DAYS) -> list[str]:
    today = date.today()
    return [(today - timedelta(days=i)).isoformat()
            for i in range(days - 1, -1, -1)]


def _reason_labels() -> tuple[dict[str, str], dict[str, str]]:
    labels = {r["code"]: r["label"] for r in REASONS}
    rules = {r["code"]: r.get("rule", "") for r in REASONS}
    labels.update(LEGACY_REASON_LABELS)
    return labels, rules


def _annotation_summary(store_dir: Path) -> dict:
    store = AnnotationStore(store_dir)
    events = store.iter_events()
    live = store.latest()
    labels, rules = _reason_labels()

    accept = sum(1 for r in live if r.get("verdict") == "accept")
    reject = sum(1 for r in live if r.get("verdict") == "reject")
    clear_events = sum(1 for r in events if r.get("verdict") == "clear")

    def snap(r: dict) -> dict:
        value = r.get("snapshot")
        return value if isinstance(value, dict) else {}

    reason_counts = Counter(
        str(r.get("reason") or "unspecified") for r in live
        if r.get("verdict") == "reject")
    by_reason = [{
        "code": code, "label": labels.get(code, code),
        "rule": rules.get(code, ""), "count": count,
    } for code, count in reason_counts.most_common()]

    src_stats: dict[str, Counter] = defaultdict(Counter)
    for r in live:
        s = snap(r)
        source = str(s.get("source_name") or "未知来源").strip() or "未知来源"
        src_stats[source][str(r.get("verdict") or "other")] += 1
    by_source = [{
        "source": name, "accept": c.get("accept", 0),
        "reject": c.get("reject", 0), "total": c.get("accept", 0) + c.get("reject", 0),
    } for name, c in src_stats.items()]
    by_source.sort(key=lambda x: (-x["total"], -x["reject"], x["source"]))

    cat_stats: dict[str, Counter] = defaultdict(Counter)
    for r in live:
        s = snap(r)
        cat = str(s.get("category") or "未分类").strip() or "未分类"
        cat_stats[cat][str(r.get("verdict") or "other")] += 1
    by_category = [{
        "category": name, "accept": c.get("accept", 0),
        "reject": c.get("reject", 0), "total": c.get("accept", 0) + c.get("reject", 0),
    } for name, c in cat_stats.items()]
    by_category.sort(key=lambda x: (-x["total"], -x["reject"], x["category"]))

    baseline_stats: dict[str, Counter] = defaultdict(Counter)
    for r in live:
        baseline = str(r.get("baseline") or "未标注").strip() or "未标注"
        baseline_stats[baseline][str(r.get("verdict") or "other")] += 1
    by_baseline = [{
        "baseline": name, "accept": c.get("accept", 0),
        "reject": c.get("reject", 0), "total": c.get("accept", 0) + c.get("reject", 0),
    } for name, c in baseline_stats.items()]
    by_baseline.sort(key=lambda x: -x["total"])

    annotator_counts = Counter(str(r.get("annotator") or "未知") for r in live)
    by_annotator = [{"annotator": k, "count": v}
                    for k, v in annotator_counts.most_common()]

    day_counts: dict[str, Counter] = defaultdict(Counter)
    for r in events:
        d = _day(r.get("ts"))
        if d:
            day_counts[d][str(r.get("verdict") or "other")] += 1
    daily = [{
        "date": d, "accept": day_counts[d].get("accept", 0),
        "reject": day_counts[d].get("reject", 0),
        "clear": day_counts[d].get("clear", 0),
    } for d in _last_days()]

    recent = []
    for r in live[:RECENT_LIMIT]:
        s = snap(r)
        reason = str(r.get("reason") or "")
        recent.append({
            "ts": str(r.get("ts") or ""),
            "item_id": str(r.get("item_id") or ""),
            "verdict": str(r.get("verdict") or ""),
            "reason": reason,
            "reason_label": labels.get(reason, reason),
            "note": str(r.get("note") or ""),
            "title": str(s.get("title") or ""),
            "source": str(s.get("source_name") or ""),
            "category": str(s.get("category") or ""),
            "baseline": str(r.get("baseline") or ""),
            "raw_score": s.get("raw_score"),
            "confidence_score": s.get("confidence_score"),
        })

    other_notes = []
    for r in live:
        if r.get("verdict") != "reject" or r.get("reason") != "other":
            continue
        s = snap(r)
        note = str(r.get("note") or "").strip()
        if not note:
            continue
        other_notes.append({
            "ts": str(r.get("ts") or ""), "item_id": str(r.get("item_id") or ""),
            "title": str(s.get("title") or ""),
            "source": str(s.get("source_name") or ""),
            "note": note,
        })
        if len(other_notes) >= 15:
            break

    return {
        "total_events": len(events),
        "live_total": len(live),
        "accept": accept,
        "reject": reject,
        "clear_events": clear_events,
        "last_event_at": max((str(r.get("ts") or "") for r in events), default=""),
        "by_reason": by_reason,
        "by_source": by_source[:20],
        "by_category": by_category[:15],
        "by_baseline": by_baseline,
        "by_annotator": by_annotator,
        "daily": daily,
        "other_notes": other_notes,
        "recent": recent,
    }


def _rolling_lookup(rolling_path: Path) -> dict[str, dict]:
    data = _read_json(rolling_path, [])
    if isinstance(data, dict):
        data = data.get("items") or []
    if not isinstance(data, list):
        return {}
    out: dict[str, dict] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or row.get("id") or "")
        if iid:
            out[iid] = row
    return out


def _feedback_summary(feedback_path: Path, rolling_path: Path) -> dict:
    rows = _read_jsonl(feedback_path)
    rolling = _rolling_lookup(rolling_path)
    by_action = Counter(str(r.get("action") or "unknown") for r in rows)
    by_verdict: dict[str, Counter] = defaultdict(Counter)
    day_counts: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        action = str(r.get("action") or "unknown")
        verdict = str(r.get("ai_verdict") or "").strip()
        if verdict in ("include", "exclude", "uncertain"):
            by_verdict[verdict][action] += 1
        d = _day(r.get("ts"))
        if d:
            day_counts[d][action] += 1
    verdict_rows = []
    for verdict in ("include", "exclude", "uncertain"):
        c = by_verdict.get(verdict, Counter())
        accept_n = c.get("accept", 0)
        ignore_n = c.get("ignore", 0)
        verdict_rows.append({
            "verdict": verdict, "accept": accept_n, "ignore": ignore_n,
            "needs_fix": c.get("needs_fix", 0),
            "total": accept_n + ignore_n + c.get("needs_fix", 0),
            "accept_rate": round(accept_n / (accept_n + ignore_n), 4)
            if (accept_n + ignore_n) else None,
        })
    daily = [{
        "date": d,
        "accept": day_counts[d].get("accept", 0),
        "ignore": day_counts[d].get("ignore", 0),
        "needs_fix": day_counts[d].get("needs_fix", 0),
    } for d in _last_days()]
    recent = []
    for r in reversed(rows[-RECENT_LIMIT:]):
        iid = str(r.get("item_id") or "")
        item = rolling.get(iid) or {}
        recent.append({
            "ts": str(r.get("ts") or ""),
            "item_id": iid,
            "action": str(r.get("action") or ""),
            "ai_verdict": str(r.get("ai_verdict") or ""),
            "note": str(r.get("note") or ""),
            "edition": str(r.get("edition") or ""),
            "source": str(r.get("source") or ""),
            "title": str(item.get("title") or ""),
            "source_name": str(item.get("source_name") or ""),
        })
    report_accept = by_action.get("accept", 0)
    report_ignore = by_action.get("ignore", 0)
    return {
        "total": len(rows),
        "by_action": [{"action": k, "count": v}
                      for k, v in by_action.most_common()],
        "by_verdict": verdict_rows,
        "accept_rate": round(report_accept / (report_accept + report_ignore), 4)
        if (report_accept + report_ignore) else None,
        "daily": daily,
        "recent": recent,
    }


def _run_summary(latest_path: Path, runs_path: Path) -> dict:
    latest = _read_json(latest_path, None)
    runs = _read_jsonl(runs_path, max_lines=RUNS_LIMIT)
    if not isinstance(latest, dict):
        latest = runs[-1] if runs else None
    if latest is not None and not runs:
        runs = [latest]
    if runs and latest and runs[-1].get("run_id") != latest.get("run_id"):
        # 账本最新记录可能比历史流水更新（或历史被手工截断）
        runs = runs + [latest]

    task_totals: dict[str, dict] = {}
    model_totals: dict[str, dict] = {}
    for run in runs[-60:]:
        for row in (run.get("tasks") or []):
            if not isinstance(row, dict):
                continue
            task = str(row.get("task") or "")
            if task:
                agg = task_totals.setdefault(task, {
                    "task": task, "label": str(row.get("label") or task),
                    "candidates": 0, "called": 0, "applied": 0,
                    "failed": 0, "merged": 0, "cost_yuan": 0.0,
                    "models": [],
                })
                for key in ("candidates", "called", "applied", "failed", "merged"):
                    try:
                        agg[key] += int(row.get(key) or 0)
                    except (TypeError, ValueError):
                        pass
                try:
                    agg["cost_yuan"] += float(row.get("cost_yuan") or 0)
                except (TypeError, ValueError):
                    pass
                model = str(row.get("model") or "").strip()
                if model and model not in agg["models"]:
                    agg["models"].append(model)
            model = str(row.get("model") or "").strip()
            if model:
                mg = model_totals.setdefault(model, {
                    "model": model, "calls": 0, "applied": 0,
                    "failed": 0, "cost_yuan": 0.0, "tasks": [],
                })
                try:
                    mg["calls"] += int(row.get("called") or 0)
                    mg["applied"] += int(row.get("applied") or 0)
                    mg["failed"] += int(row.get("failed") or 0)
                    mg["cost_yuan"] += float(row.get("cost_yuan") or 0)
                except (TypeError, ValueError):
                    pass
                if task and task not in mg["tasks"]:
                    mg["tasks"].append(task)
    for agg in task_totals.values():
        agg["cost_yuan"] = round(agg["cost_yuan"], 6)
    for mg in model_totals.values():
        mg["cost_yuan"] = round(mg["cost_yuan"], 6)
    recent_runs = []
    for run in reversed(runs[-12:]):
        totals = run.get("totals") or {}
        recent_runs.append({
            "run_id": str(run.get("run_id") or ""),
            "edition": str(run.get("edition") or ""),
            "started_at": str(run.get("started_at") or ""),
            "finished_at": str(run.get("finished_at") or ""),
            "elapsed": run.get("elapsed"),
            "pipeline_status": str(run.get("pipeline_status") or ""),
            "applied": int(totals.get("applied") or 0),
            "failed": int(totals.get("failed") or 0),
            "api_calls": int(totals.get("api_calls") or 0),
            "cost_yuan": round(float(totals.get("cost_yuan") or 0), 6),
            "notes": list(run.get("notes") or [])[:5],
        })
    latest_view = None
    if latest:
        totals = latest.get("totals") or {}
        latest_view = {
            "run_id": str(latest.get("run_id") or ""),
            "edition": str(latest.get("edition") or ""),
            "started_at": str(latest.get("started_at") or ""),
            "finished_at": str(latest.get("finished_at") or ""),
            "elapsed": latest.get("elapsed"),
            "pipeline_status": str(latest.get("pipeline_status") or ""),
            "enabled": bool(latest.get("enabled")),
            "totals": {
                "applied": int(totals.get("applied") or 0),
                "failed": int(totals.get("failed") or 0),
                "api_calls": int(totals.get("api_calls") or 0),
                "cost_yuan": round(float(totals.get("cost_yuan") or 0), 6),
            },
            "notes": list(latest.get("notes") or [])[:8],
            "tasks": [{
                "task": str(x.get("task") or ""),
                "label": str(x.get("label") or ""),
                "mode": str(x.get("mode") or ""),
                "called": int(x.get("called") or 0),
                "applied": int(x.get("applied") or 0),
                "failed": int(x.get("failed") or 0),
                "cost_yuan": round(float(x.get("cost_yuan") or 0), 6),
                "model": str(x.get("model") or ""),
                "status": str(x.get("status") or ""),
            } for x in (latest.get("tasks") or []) if isinstance(x, dict)],
        }
    return {
        "run_count": len(runs),
        "latest": latest_view,
        "recent_runs": recent_runs,
        "task_totals": sorted(task_totals.values(),
                              key=lambda x: x["task"]),
        "model_totals": sorted(model_totals.values(),
                               key=lambda x: (-x["cost_yuan"], x["model"])),
    }


def build_insights(state_dir: Path | None = None) -> dict:
    """聚合只读洞察数据；不写文件、不改配置。"""
    base = Path(state_dir) if state_dir else STATE_DIR
    annotations = _annotation_summary(base / "annotations")
    feedback = _feedback_summary(base / "ai_feedback.jsonl",
                                 base / "rolling_items.json")
    runs = _run_summary(base / "ai_run_latest.json", base / "ai_runs.jsonl")
    return {
        "ok": True,
        "read_only": True,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "annotations": annotations,
        "ai_feedback": feedback,
        "ai_runs": runs,
    }
