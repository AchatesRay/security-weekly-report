#!/usr/bin/env python3
"""网络安全日报系统 — 管道编排器

用法:
    python app.py --run               # 执行完整管道
    python app.py --run --skip-fetch  # 跳过抓取，使用已有数据重新生成

2026-09-29 修复（“静默用旧数据重发报告”）：
  1. **开跑先清空中间产物**：此前只清理 translated/enhanced 两个文件，
     某一步失败时下游会读到上一轮遗留的 parsed_items.json，于是用旧内容
     重新生成一份报告，而信源告警已是本轮新数据。
  2. **任一步失败即中止**：此前除第 1 步外所有步骤都是 skip_ok=True，
     失败只打印一行并继续。现在步骤失败会中止整个运行，并且**不生成报告**
     （保留上一版报告），同时以非零退出码结束，便于管理后台如实显示。
  3. **步骤产物各自独立**：每个步骤只读写自己声明的文件，输入缺失时直接
     报错，不再“有就凑合用”。
  4. 每次运行写入 data/pipeline_run.json 记录各步骤状态，便于事后定位。
  5. 2026-12-10 增加 audit 段：记录运行 ID、输入/配置哈希、报告期间输入是否
     被改写、translated/report/rolling 的 item_id 对账。只写 pipeline_run.json，
     不改变报告产物与选文结果。
"""

import argparse
import asyncio
import hashlib
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

from .utils import (
    CONFIG_DIR,
    DATA_DIR,
    PROJECT_ROOT,
    REPORTS_DIR,
    PipelineLockedError,
    atomic_write,
    pipeline_lock,
)

# 每次运行前需要清除的中间产物（保证不会读到上一轮残留）
INTERMEDIATE_FILES = [
    "parsed_items.json",
    "deduped_items.json",
    "classified_items.json",
    "enhanced_items.json",
    "translated_items.json",
    "translation_status.json",
]
# 抓取产物只在真正执行抓取时清除
FETCH_OUTPUTS = ["raw_items.json"]

STEPS_TOTAL = 9


class PipelineAbort(RuntimeError):
    """管道中止（某一步失败）"""


def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR.parent / "reports").mkdir(parents=True, exist_ok=True)


def clean_intermediates(skip_fetch: bool) -> list[str]:
    """清理上次运行的中间数据，确保不引用过期文件"""
    removed = []
    names = list(INTERMEDIATE_FILES)
    if not skip_fetch:
        # 真正执行抓取时才清掉抓取产物；--skip-fetch 要复用它
        names += FETCH_OUTPUTS
    for name in names:
        path = DATA_DIR / name
        if path.exists():
            try:
                path.unlink()
                removed.append(name)
            except OSError as e:
                print(f"[CLEAN] 无法删除 {name}: {e}")
    return removed


_AUDIT_INPUTS = [
    DATA_DIR / "raw_items.json",
    DATA_DIR / "classified_items.json",
    DATA_DIR / "translated_items.json",
    DATA_DIR / "state" / "rolling_items.json",
    DATA_DIR / "state" / "published_ledger.json",
]
_AUDIT_CONFIGS = [
    CONFIG_DIR / "settings.json",
    CONFIG_DIR / "scoring_keywords.json",
    CONFIG_DIR / "source_config.yaml",
]


def _audit_key(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT)).replace("\\", "/")
    except ValueError:
        return path.name


def _file_fingerprint(path: Path) -> dict:
    """记录文件大小/哈希/修改时间；审计失败绝不能影响管道。"""
    try:
        st = path.stat()
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return {
            "bytes": st.st_size,
            "sha256": h.hexdigest(),
            "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        }
    except FileNotFoundError:
        return {"missing": True}
    except Exception as e:  # noqa: BLE001 — 审计不能拖垮主流程
        return {"error": f"{type(e).__name__}: {e}"}


def _fingerprints(paths: list[Path]) -> dict:
    return {_audit_key(path): _file_fingerprint(path) for path in paths}


def _capture_inputs(record: dict, phase: str) -> None:
    try:
        audit = record.setdefault("audit", {})
        audit[phase] = _fingerprints(_AUDIT_INPUTS + _AUDIT_CONFIGS)
    except Exception as e:  # noqa: BLE001
        record.setdefault("audit", {}).setdefault("warnings", []).append(
            f"capture_inputs({phase}) 失败: {type(e).__name__}: {e}")


def _collect_selection(record: dict) -> None:
    """记录“读了什么、选了什么”，用于解释线上报告与重放差异。"""
    try:
        from .steps.report_generator import get_edition

        edition = get_edition()
        manifest = _load_json(REPORTS_DIR / f"data_{edition}_manifest.json") or {}
        if isinstance(manifest, dict) and manifest.get("items"):
            rows = [x for x in manifest["items"] if isinstance(x, dict)]
            accepted = [x for x in rows if x.get("decision") == "accepted"]
            review = [x for x in rows if x.get("decision") == "review"]
        else:
            # 兼容旧版数据族（切换前生成的报告）
            accepted = _load_json(REPORTS_DIR / f"data_{edition}.json") or []
            review = _load_json(REPORTS_DIR / f"data_{edition}_review.json") or []
        translated = _load_json(DATA_DIR / "translated_items.json") or []
        rolling = _load_json(DATA_DIR / "state" / "rolling_items.json") or {}
        rolling_items = rolling.get("items", []) if isinstance(rolling, dict) else rolling

        def ids(items):
            return [str(x.get("item_id")) for x in items
                    if isinstance(x, dict) and x.get("item_id")]

        accepted_ids = ids(accepted)
        review_ids = ids(review)
        translated_accepted = ids(
            [x for x in translated
             if isinstance(x, dict) and x.get("filter_decision") != "review"])
        translated_review = ids(
            [x for x in translated
             if isinstance(x, dict) and x.get("filter_decision") == "review"])
        rolling_ids = ids(rolling_items)

        audit = record.setdefault("audit", {})
        audit["selection"] = {
            "edition": edition,
            "translated": {
                "count": len(translated),
                "accepted_ids": translated_accepted,
                "review_ids": translated_review,
            },
            "report": {
                "accepted_ids": accepted_ids,
                "review_ids": review_ids,
            },
            "rolling": {"count": len(rolling_items), "ids": rolling_ids},
            "checks": {
                "report_accepted_not_in_translated_or_rolling": sorted(
                    set(accepted_ids) - set(translated_accepted) - set(rolling_ids)),
                "report_review_not_in_translated_review": sorted(
                    set(review_ids) - set(translated_review)),
                "translated_accepted_not_in_report_or_rolling_count": len(
                    set(translated_accepted) - set(accepted_ids) - set(rolling_ids)),
            },
        }
    except Exception as e:  # noqa: BLE001
        record.setdefault("audit", {}).setdefault("warnings", []).append(
            f"collect_selection 失败: {type(e).__name__}: {e}")


def _capture_outputs(record: dict) -> None:
    try:
        from .steps.report_generator import get_edition

        edition = get_edition()
        manifest_path = REPORTS_DIR / f"data_{edition}_manifest.json"
        legacy_paths = [REPORTS_DIR / f"data_{edition}.json",
                        REPORTS_DIR / f"data_{edition}_review.json"]
        html_path = REPORTS_DIR / "Security_Reports.html"
        item_files = list(REPORTS_DIR.glob(f"data_{edition}_item_*.json"))
        cat_files = list(REPORTS_DIR.glob(f"data_{edition}_cat_*.json"))
        audit = record.setdefault("audit", {})
        audit["outputs"] = {
            "edition": edition,
            "files": _fingerprints(
                [manifest_path, html_path]
                + [p for p in legacy_paths if p.exists()]),
            "manifest": _file_fingerprint(manifest_path),
            "item_json_count": len(item_files),
            "cat_json_count": len(cat_files),
        }
    except Exception as e:  # noqa: BLE001
        record.setdefault("audit", {}).setdefault("warnings", []).append(
            f"capture_outputs 失败: {type(e).__name__}: {e}")


def run_step(step_num: int, name: str, fn, record: dict) -> None:
    """执行单个管道步骤。失败会抛出 PipelineAbort 中止整个运行。"""
    t0 = datetime.now()
    print(f"[{step_num}/{STEPS_TOTAL}] {datetime.now().strftime('%H:%M:%S')} 正在{name}...")
    try:
        fn()
    except Exception as e:
        elapsed = (datetime.now() - t0).total_seconds()
        msg = f"步骤{step_num}「{name}」失败: {type(e).__name__}: {e}"
        record["steps"].append({"step": step_num, "name": name,
                                "status": "failed", "error": msg,
                                "elapsed": round(elapsed, 1)})
        print(f"  [ERROR] {msg}")
        import traceback
        traceback.print_exc()
        raise PipelineAbort(msg) from e
    elapsed = (datetime.now() - t0).total_seconds()
    record["steps"].append({"step": step_num, "name": name,
                            "status": "ok", "elapsed": round(elapsed, 1)})
    print(f"[{step_num}/{STEPS_TOTAL}] {name}完成 ({elapsed:.1f}s)")
    print()


def run_phase(phase_key: str, name: str, fn, record: dict) -> None:
    """执行一个逻辑阶段。阶段只是 9 个原子步骤的分组，不改变步骤顺序与产物。"""
    t0 = datetime.now()
    print("=" * 60)
    print(f"[阶段] {name}")
    print("=" * 60)
    try:
        fn()
    except PipelineAbort:
        raise
    except Exception as e:  # noqa: BLE001 — 阶段内异常同样中止整个运行
        raise PipelineAbort(
            f"阶段「{name}」失败: {type(e).__name__}: {e}") from e
    elapsed = round((datetime.now() - t0).total_seconds(), 1)
    record.setdefault("phases", []).append({
        "phase": phase_key, "name": name,
        "status": "ok", "elapsed": elapsed,
    })
    print(f"[阶段] {name}完成 ({elapsed:.1f}s)\n")


def _checkpoint(name: str, required: list[str], record: dict) -> None:
    """阶段间硬检查点：确认上游产物存在且 JSON 可读。

    不改变任何产物；只把“步骤函数返回了但没写出文件”的隐含错误提前暴露，
    避免下游拿着缺文件继续跑并生成不完整报告。
    """
    missing = []
    details = {}
    for filename in required:
        path = DATA_DIR / filename
        if not path.exists():
            missing.append(filename)
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            details[filename] = len(payload) if isinstance(payload, list) else 1
        except (OSError, ValueError) as e:
            raise PipelineAbort(f"检查点「{name}」读取 {filename} 失败: {e}")
    if missing:
        raise PipelineAbort(
            f"检查点「{name}」缺少上游产物: {', '.join(missing)}")
    record.setdefault("audit", {}).setdefault("checkpoints", {})[name] = details
    print(f"[检查点] {name} 通过: {details}")


def _run_collect_phase(record: dict, skip_fetch: bool) -> None:
    """阶段一：抓取/解析/去重/快速预筛/全文提取。"""
    if skip_fetch:
        print("[SKIP] 跳过抓取阶段，使用已有 raw_items.json\n")
        if not (DATA_DIR / "raw_items.json").exists():
            raise PipelineAbort(
                "指定了 --skip-fetch，但 data/raw_items.json 不存在，无数据可用")
    else:
        from .steps.fetcher import fetch_all
        run_step(1, "抓取 RSS 信源", lambda: asyncio.run(fetch_all()), record)

    from .steps.parser import parse_all
    run_step(2, "解析 RSS 数据", parse_all, record)

    from .steps.deduplicator import run as run_dedup
    run_step(3, "去重与过期过滤", run_dedup, record)

    from .steps.keyword_filter import run_stage1
    run_step(4, "评分过滤（阶段1：快速预筛）", run_stage1, record)

    from .steps.fingerprint_dedup import run as run_fingerprint_dedup
    from .steps.fulltext_extractor import run as run_fulltext

    def _fulltext_and_dedup():
        run_fulltext()
        run_fingerprint_dedup()

    run_step(5, "提取全文并合并正文重复", _fulltext_and_dedup, record)


def _finalize_ai_ledger(record: dict) -> None:
    """把本轮 AI 统计落成运行账本；失败只告警，不影响日报。"""
    try:
        from .ai.ledger import finalize_run
        payload = finalize_run(record)
        if payload:
            total = (payload.get("totals") or {}).get("cost_yuan", 0)
            applied = (payload.get("totals") or {}).get("applied", 0)
            print(f"[AI-LEDGER] 已记录运行账本：生效 {applied} 项，花费 ¥{total:.3f}")
    except Exception as e:  # noqa: BLE001 — 账本永远不能影响日报
        print(f"  [WARN] AI 运行账本写入失败（不影响日报）: {type(e).__name__}: {e}")


def _run_ai_sidecar(record: dict) -> None:
    """AI 增强段（不编号、fail-open）：只写自有字段，失败不中止管道。"""
    try:
        from .ai.tasks import run_sidecar
        path = DATA_DIR / "classified_items.json"
        items = json.loads(path.read_text(encoding="utf-8"))
        stats = run_sidecar(items)
        record.setdefault("audit", {})["ai"] = stats
        try:
            from .ai.ledger import record_stage
            record_stage("sidecar", stats)
        except Exception:
            pass
        if stats.get("skipped"):
            print(f"[AI] 跳过增强段：{stats['skipped']}")
        else:
            merged = (stats.get("tasks", {}).get("dedup", {}) or {}).get("merged", 0)
            failed = sum(int((x or {}).get("failed", 0))
                         for x in (stats.get("tasks") or {}).values())
            print(f"[AI] 增强段完成（失败任务 {failed} 项，合并重复 {merged} 条）")
    except Exception as e:  # noqa: BLE001 — AI 永远不能拖垮日报
        record.setdefault("audit", {})["ai"] = {
            "enabled": False, "skipped": f"{type(e).__name__}: {e}"}
        try:
            from .ai.ledger import record_stage
            record_stage("sidecar", {"enabled": False,
                                    "skipped": f"{type(e).__name__}: {e}"})
        except Exception:
            pass
        print(f"[AI] 增强段异常，已回退规则结果：{type(e).__name__}: {e}")


def _run_analyze_phase(record: dict) -> None:
    """阶段二：完整评分/AI 增强/摘要/翻译。"""
    from .steps.keyword_filter import run_stage2
    run_step(6, "评分过滤（阶段2：完整评分与分类）", run_stage2, record)

    _run_ai_sidecar(record)

    from .steps.llm_processor import run as run_llm
    run_step(7, "生成摘要", run_llm, record)

    from .steps.translator import run as run_translate
    run_step(8, "翻译非中文内容", run_translate, record)


def _run_publish_phase(record: dict) -> None:
    """阶段三：生成 HTML 日报。"""
    from .steps.report_generator import generate_report
    run_step(9, "生成 HTML 日报", generate_report, record)


def run_pipeline(skip_fetch: bool = False) -> bool:
    """执行完整管道。成功返回 True，任一步失败返回 False（不生成报告）。

    入口先取跨进程运行锁：管道会清空并重写 data/ 中间文件，并发运行
    会互相覆盖。锁被占用时直接返回 False 并保留现有 pipeline_run.json，
    不写“失败”记录（避免覆盖正在运行那一轮的实时状态）。
    """
    try:
        with pipeline_lock():
            return _run_pipeline_locked(skip_fetch)
    except PipelineLockedError as exc:
        print("  [ERROR] 已有管道在运行，本次不启动：" + str(exc))
        print("          如果确认上一个进程已退出，请检查 data/state/pipeline.lock；"
              "正常退出时锁会自动释放。")
        return False


def _run_pipeline_locked(skip_fetch: bool = False) -> bool:
    """持有运行锁后执行完整管道。"""
    ensure_dirs()
    start = datetime.now()
    record = {
        "run_id": start.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8],
        "started_at": start.isoformat(),
        "skip_fetch": skip_fetch,
        "steps": [],
        "status": "running",
        "audit": {"warnings": []},
    }
    _capture_inputs(record, "start_inputs")
    try:
        from .ai.ledger import begin_run
        begin_run(record["run_id"])
    except Exception:
        pass

    print("=== 网络安全日报系统 ===")
    print(f"开始时间: {start.isoformat()}")
    print()

    removed = clean_intermediates(skip_fetch)
    if removed:
        print(f"[CLEAN] 已清理上一轮中间产物: {', '.join(removed)}")
    print()

    # 初始化关键字过滤（确认评分配置可用）
    from .steps.keyword_filter import init_default_keywords
    if not init_default_keywords():
        print("  [ERROR] 评分关键词配置不可用，管道无法继续")
        record["status"] = "failed"
        record["error"] = "评分配置缺失"
        _finalize_ai_ledger(record)
        atomic_write(DATA_DIR / "pipeline_run.json", record, indent=2)
        return False

    try:
        run_phase("collect", "采集与预处理",
                  lambda: _run_collect_phase(record, skip_fetch), record)
        _checkpoint("collect",
                    ["raw_items.json", "parsed_items.json", "deduped_items.json"],
                    record)

        run_phase("analyze", "评分、摘要与翻译",
                  lambda: _run_analyze_phase(record), record)
        _checkpoint("analyze",
                    ["classified_items.json", "enhanced_items.json",
                     "translated_items.json"], record)
        _capture_inputs(record, "before_report")

        run_phase("publish", "生成并发布报告",
                  lambda: _run_publish_phase(record), record)
        _capture_inputs(record, "after_report")
        _collect_selection(record)
        _capture_outputs(record)

        # 报告期间输入是否被另一个进程改写（O1 排查用）
        try:
            before = record.get("audit", {}).get("before_report", {})
            after = record.get("audit", {}).get("after_report", {})
            changed = [k for k in before
                       if k in after and before[k] != after[k]
                       and not k.endswith("rolling_items.json")]
            record["audit"]["input_changed_during_report"] = changed
        except Exception:
            pass

        # 只有报告成功生成后才更新发布台账；
        # 台账写入失败不反过来判定日报失败（次日可能重复，但不丢内容）。
        try:
            ledger_written = _record_published_ledger()
            record["ledger"] = {"written": ledger_written}
        except Exception as e:
            print(f"  [WARN] 发布台账写入失败（不影响本次日报）: {e}")
            record["ledger"] = {"error": str(e)}

    except PipelineAbort as e:
        print()
        print("=" * 60)
        print("⚠️  管道中止：后续步骤未执行，**报告未被更新**（保留上一版）")
        print(f"    原因: {e}")
        print("=" * 60)
        record["status"] = "failed"
        record["error"] = str(e)
        record["finished_at"] = datetime.now().isoformat()
        record["elapsed"] = round((datetime.now() - start).total_seconds(), 1)
        _finalize_ai_ledger(record)
        atomic_write(DATA_DIR / "pipeline_run.json", record, indent=2)
        return False

    elapsed = (datetime.now() - start).total_seconds()
    print(f"=== 完成! 耗时 {elapsed:.1f} 秒 ===")

    # ── 评分质量周对比 ──
    _print_scoring_comparison()

    record["status"] = "ok"
    record["finished_at"] = datetime.now().isoformat()
    record["elapsed"] = round(elapsed, 1)
    _finalize_ai_ledger(record)
    atomic_write(DATA_DIR / "pipeline_run.json", record, indent=2)

    print("报告: reports/Security_Reports.html")
    return True


def _record_published_ledger() -> int:
    """把本次实际发布的条目写入 data/state/published_ledger.json。

    两个日期口径必须分清（踩过坑）：
      * 数据文件名用 ``get_edition()`` → ``data_2026-11-11.json``（带连字符），
        必须与 report_generator 落盘的文件名逐字一致，否则永远 WARN 找不到；
      * 台账同日判定用 ``week_key()`` → ``20261111``（无连字符），与
        fingerprint_dedup 侧比对的口径一致。
    台账作用已从“跨周去重”变为“跨日去重”。
    """
    from .steps.report_generator import get_edition
    from .utils.fingerprint import record_published, week_key

    edition = get_edition()
    ledger_key = week_key()
    manifest_path = REPORTS_DIR / f"data_{edition}_manifest.json"
    if manifest_path.exists():
        manifest = _load_json(manifest_path) or {}
        rows = manifest.get("items") if isinstance(manifest, dict) else None
        rows = [r for r in (rows or [])
                if isinstance(r, dict) and r.get("decision") == "accepted"]
        if not rows:
            print(f"  [WARN] 报告清单为空 {manifest_path.name}，跳过发布台账")
            return 0
        items = []
        for row in rows:
            iid = str((row or {}).get("item_id") or "")
            item_path = REPORTS_DIR / f"data_{edition}_item_{iid}.json"
            item = _load_json(item_path) if iid else None
            items.append(item or row)
    else:
        # 兼容切换前生成的旧版 all-data
        data_path = REPORTS_DIR / f"data_{edition}.json"
        if not data_path.exists():
            print(f"  [WARN] 未找到本次报告数据 {manifest_path.name}，跳过发布台账")
            return 0
        with open(data_path, encoding="utf-8") as f:
            items = json.load(f)
    written = record_published(items, ledger_key)
    print(f"[LEDGER] 已记录 {written} 条本次发布内容（跨日去重台账）")
    return written


def _load_json(path: Path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _print_scoring_comparison():
    """对比本轮与上一份存档的评分统计，标注异常偏离（日更口径）"""
    stats_path = DATA_DIR / "scoring_stats.json"
    cur = _load_json(stats_path)
    if not cur:
        return

    day_str = datetime.now().strftime("%Y%m%d")
    archive_dir = DATA_DIR / "scoring_history"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"stats_{day_str}.json"

    # 上一份 = 除当日存档之外最新的一个（同日重跑不会把自己当“上一份”）
    prev = None
    archives = sorted(
        (p for p in archive_dir.glob("stats_*.json") if p.name != archive_path.name),
        reverse=True)
    if archives:
        prev = _load_json(archives[0])

    atomic_write(archive_path, cur, indent=2)

    if not prev:
        print(f"[MAIN] 评分质量: accepted={cur.get('total_accepted', 0)}, "
              f"review={cur.get('total_review', 0)}, "
              f"discarded={cur.get('total_discarded', 0)} （无历史可对比）")
        return

    def total(d):
        return (d.get("total_accepted", 0) + d.get("total_review", 0)
                + d.get("total_discarded", 0))

    cur_total, prev_total = total(cur), total(prev)
    changes = []
    for key, label in (("total_accepted", "收录"), ("total_review", "待复核"),
                       ("total_discarded", "丢弃")):
        cur_pct = cur.get(key, 0) / cur_total * 100 if cur_total else 0
        prev_pct = prev.get(key, 0) / prev_total * 100 if prev_total else 0
        diff = cur_pct - prev_pct
        if abs(diff) >= 5:
            direction = "↑" if diff > 0 else "↓"
            changes.append(f"  {label}: {cur.get(key, 0)} (占比 {direction}{abs(diff):.0f}%)")

    if changes:
        print("[MAIN] ⚠️ 评分分布日变化（偏离≥5%）：")
        for c in changes:
            print(c)
    else:
        print("[MAIN] 评分分布稳定（最大偏离<5%）")

    # 阈值变化提示：阈值一改，历史对比口径就变了
    cur_thr = cur.get("thresholds")
    prev_thr = prev.get("thresholds")
    if cur_thr and prev_thr and cur_thr != prev_thr:
        print(f"[MAIN] 注意: 评分阈值已变化 {prev_thr} → {cur_thr}，对比仅供参考")

    cur_buckets = cur.get("score_buckets", [])
    prev_buckets = prev.get("score_buckets", [])
    if cur_buckets and prev_buckets and len(cur_buckets) == len(prev_buckets):
        bucket_diffs = []
        for i in range(len(cur_buckets)):
            diff = cur_buckets[i] - prev_buckets[i]
            if abs(diff) >= 5:
                lo = i * 10
                hi = min(i * 10 + 9, 100)
                direction = "↑" if diff > 0 else "↓"
                bucket_diffs.append(
                    f"    {lo:3d}-{hi:3d}: {prev_buckets[i]}→{cur_buckets[i]} "
                    f"({direction}{abs(diff)})")
        if bucket_diffs:
            print("  [MAIN] 分数段周变化（差异≥5条）：")
            for d in bucket_diffs:
                print(d)


def main():
    parser = argparse.ArgumentParser(description="网络安全日报系统")
    parser.add_argument("--run", action="store_true", help="执行完整管道")
    parser.add_argument("--skip-fetch", action="store_true", help="跳过抓取阶段")
    args = parser.parse_args()

    if args.run:
        ok = run_pipeline(skip_fetch=args.skip_fetch)
        sys.exit(0 if ok else 1)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
