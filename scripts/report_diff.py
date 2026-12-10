#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告产物旧/新对比工具（阶段 0 安全网）。

用途：把一次真实运行的 ``reports/`` 冻结成 manifest，重构后用同一口径再取一份
manifest 做逐项对比。对比的是"读者最终看到的内容"，不是文件字节：

* 上屏 / 待复核 item_id 集合
* 每条的标题、分类、来源、URL、日期、分数、收录决策
* 摘要、正文 HTML、分类元数据
* 页面内嵌数据与可见文本
* 产物族清单（单篇 / 分类 / review / all / HTML / assets 的数量与字节）

用法::

    # 1) 冻结一次运行（只读，不写 reports/）
    python scripts/report_diff.py write --reports reports --out /tmp/before.json

    # 2) 重构后再取一份
    python scripts/report_diff.py write --reports reports --out /tmp/after.json

    # 3) 对比
    python scripts/report_diff.py compare --old /tmp/before.json --new /tmp/after.json

退出码：0 = 无差异；1 = 有差异；2 = 参数/读取错误。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_VERSION = 1

_ITEM_RE = re.compile(r"^data_(?P<edition>.+?)_item_(?P<id>[0-9a-zA-Z_-]+)\.json$")
_CAT_RE = re.compile(r"^data_(?P<edition>.+?)_cat_(?P<idx>\d+)\.json$")
_REVIEW_RE = re.compile(r"^data_(?P<edition>.+?)_review\.json$")
_ALL_RE = re.compile(r"^data_(?P<edition>\d{4}-\d{2}-\d{2})\.json$")
_MANIFEST_RE = re.compile(r"^data_(?P<edition>\d{4}-\d{2}-\d{2})_manifest\.json$")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _strip_img_tags(html_text: str) -> str:
    """去掉图片标签后比较正文文字；图片下载成败不应掩盖文字变化。"""
    return re.sub(r"<img\b[^>]*>", "", html_text or "", flags=re.I)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _extract_json_after(text: str, marker_re: str, opener: str) -> object:
    m = re.search(marker_re, text)
    if not m:
        raise ValueError(f"页面里找不到 {marker_re!r}")
    start = text.find(opener, m.end())
    if start < 0:
        raise ValueError(f"{marker_re!r} 后找不到 {opener!r}")
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    return value


def _visible_text(page: str) -> str:
    page = re.sub(r"<script\b.*?</script>", " ", page, flags=re.S | re.I)
    page = re.sub(r"<style\b.*?</style>", " ", page, flags=re.S | re.I)
    page = re.sub(r"<[^>]+>", " ", page)
    page = html.unescape(page)
    # 渲染时间 / 日期每天都可能变，比较前归一化；正文里的日期也会被抹掉，
    # 但两边同样处理，不影响"内容是否被改"的判断。
    page = re.sub(
        r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?",
        " ", page)
    page = re.sub(r"\b\d{1,2}:\d{2}\b", " ", page)
    page = re.sub(r"\s+", " ", page).strip()
    return page


def _score(value) -> float:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return 0.0


def _item_row(raw: dict) -> dict:
    return {
        "id": raw.get("id") or raw.get("item_id") or "",
        "title": raw.get("title", ""),
        "category": raw.get("category", ""),
        "category_idx": raw.get("cat"),
        "source": raw.get("source_name") or raw.get("source", ""),
        "url": raw.get("url", ""),
        "published_date": raw.get("published_date") or raw.get("date", ""),
        "first_seen": raw.get("first_seen", ""),
        "raw_score": _score(raw.get("raw_score")),
        "confidence_score": raw.get("confidence_score"),
        "filter_decision": raw.get("filter_decision") or raw.get("dec", ""),
        "ai_sha": _sha(raw.get("ai", "")),
        "summary_sha": _sha(raw.get("summary", "")),
        "content_html_sha": None,
        "content_html_len": None,
        "content_html_text_sha": None,
        "content_html_text_len": None,
        "ai_summary_sha": None,
        "full_body_len": None,
    }


def _attach_item_json(row: dict, path: Path) -> None:
    payload = json.loads(_read(path))
    if not isinstance(payload, dict):
        return
    content_html = payload.get("content_html") or ""
    ai_summary = payload.get("ai_summary") or ""
    full_body = payload.get("full_body") or ""
    row["content_html_sha"] = _sha(content_html)
    row["content_html_len"] = len(content_html)
    text_only = _strip_img_tags(content_html)
    row["content_html_text_sha"] = _sha(text_only)
    row["content_html_text_len"] = len(text_only)
    row["ai_summary_sha"] = _sha(ai_summary)
    row["full_body_len"] = len(full_body)
    # 单篇 JSON 是前端实际加载的正文，标题/摘要若与列表不一致也要能看出来。
    row["item_json_title"] = payload.get("title", "")
    row["item_json_category"] = payload.get("category", "")
    row["item_json_ai_summary_sha"] = _sha(ai_summary)


def _inventory(reports: Path, edition: str, include_assets: bool = True,
               asset_ids: set[str] | None = None,
               item_filenames: set[str] | None = None) -> dict:
    """只统计**本版**产物，避免 reports/ 里历史版本把数量对比搅乱。

    单篇 JSON 从阶段 1 起按 ``item.ed`` 分散在多个版本目录，不能只看当前 edition。
    传入 ``item_filenames`` 时按页面实际引用的文件统计；否则退回“当前 edition”口径。
    """
    families: dict[str, dict] = {}

    def add(name: str, path: Path) -> None:
        fam = families.setdefault(name, {"count": 0, "bytes": 0})
        fam["count"] += 1
        try:
            fam["bytes"] += path.stat().st_size
        except OSError:
            pass

    for path in reports.iterdir():
        if not path.is_file():
            continue
        name = path.name
        m = _ITEM_RE.match(name)
        if m:
            if item_filenames is not None:
                if name in item_filenames:
                    add("item", path)
            elif m.group("edition") == edition:
                add("item", path)
            continue
        m = _CAT_RE.match(name)
        if m:
            if m.group("edition") == edition:
                add("cat", path)
            continue
        m = _REVIEW_RE.match(name)
        if m:
            if m.group("edition") == edition:
                add("review", path)
            continue
        m = _ALL_RE.match(name)
        if m:
            if m.group("edition") == edition:
                add("all", path)
            continue
        m = _MANIFEST_RE.match(name)
        if m:
            if m.group("edition") == edition:
                add("manifest", path)
            continue
        if name.startswith(f"data_{edition}"):
            add("data_other", path)
        elif name.endswith(".html"):
            add("html", path)
        elif name.endswith(".gz"):
            add("gz", path)
        else:
            add("other", path)

    if include_assets:
        asset_root = reports / "assets"
        if asset_root.exists():
            for path in asset_root.rglob("*"):
                if not path.is_file():
                    continue
                if asset_ids:
                    rel = path.relative_to(asset_root).parts
                    # 只统计本版条目目录：assets/img/<item_id>/...
                    if len(rel) < 3 or rel[0] != "img" or rel[1] not in asset_ids:
                        continue
                add("assets", path)

    return {
        "families": dict(sorted(families.items())),
        "total_count": sum(x["count"] for x in families.values()),
        "total_bytes": sum(x["bytes"] for x in families.values()),
    }


def build_manifest(reports: Path, edition: str | None = None,
                   include_assets: bool = True) -> dict:
    reports = reports.resolve()
    html_path = reports / "Security_Reports.html"
    if not html_path.exists():
        raise FileNotFoundError(f"找不到 {html_path}")
    page = _read(html_path)

    all_items = _extract_json_after(page, r"var\s+_allItems\s*=\s*", "[")
    brief = _extract_json_after(page, r"var\s+BRIEF\s*=\s*", "{")
    if not isinstance(all_items, list) or not isinstance(brief, dict):
        raise ValueError("页面内嵌 _allItems / BRIEF 结构异常")

    meta = brief.get("meta") or {}
    edition = edition or meta.get("edition") or ""
    if not edition:
        raise ValueError("无法确定 edition：页面 meta 里没有 edition，请用 --edition 指定")

    items: dict[str, dict] = {}
    item_editions: dict[str, str] = {}
    duplicates = []
    for raw in all_items:
        if not isinstance(raw, dict):
            continue
        row = _item_row(raw)
        item_id = row["id"]
        if not item_id:
            continue
        if item_id in items:
            duplicates.append(item_id)
            continue
        items[item_id] = row
        # 单篇 JSON 存在各自日期版本；老报告没有 ed，按当前版兜底
        item_editions[item_id] = str(
            raw.get("data_edition") or raw.get("ed") or edition)

    item_json_ids = set()
    for item_id in items:
        ed = item_editions.get(item_id) or edition
        path = reports / f"data_{ed}_item_{item_id}.json"
        if path.exists():
            item_json_ids.add(item_id)
            _attach_item_json(items[item_id], path)

    accepted = sorted(i for i, r in items.items()
                      if r.get("filter_decision") == "accepted")
    review = sorted(i for i, r in items.items()
                    if r.get("filter_decision") == "review")
    other = sorted(set(items) - set(accepted) - set(review))

    visible = _visible_text(page)
    # BRIEF 里带 meta.updated（重渲染时间），对比时不能让它单独造成失败。
    brief_for_hash = json.loads(json.dumps(brief, ensure_ascii=False))
    if isinstance(brief_for_hash.get("meta"), dict):
        brief_for_hash["meta"].pop("updated", None)
    brief_sha = _sha(json.dumps(brief_for_hash, ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":")))
    manifest = {
        "version": MANIFEST_VERSION,
        "edition": edition,
        "source": str(reports),
        "html_file": "Security_Reports.html",
        "html_bytes": html_path.stat().st_size,
        "html": {
            "all_items_sha": _sha(json.dumps(
                [{k: v for k, v in x.items() if k not in ("ed", "data_edition")}
                 for x in all_items if isinstance(x, dict)],
                ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
            "brief_sha": brief_sha,
            "visible_text_sha": _sha(visible),
            "visible_text_len": len(visible),
            "current_week": _extract_current_week(page),
        },
        "meta": {
            k: meta.get(k) for k in (
                "edition", "total", "review", "sources", "week", "weekday",
                "year", "windowDays", "updated")
        },
        "categories": brief.get("categories") or [],
        "lead": brief.get("lead", ""),
        "counts": {
            "all_items": len(all_items),
            "unique_items": len(items),
            "accepted": len(accepted),
            "review": len(review),
            "other": len(other),
            "item_json": len(item_json_ids),
            "item_json_matched": len(item_json_ids & set(items)),
            "item_json_missing_for_item": sorted(set(accepted) - item_json_ids),
        },
        "accepted_ids": accepted,
        "review_ids": review,
        "other_ids": other,
        "duplicate_ids": sorted(set(duplicates)),
        "items": dict(sorted(items.items())),
        "artifacts": _inventory(
            reports, edition, include_assets=include_assets,
            asset_ids=set(items),
            item_filenames={f"data_{item_editions.get(i) or edition}_item_{i}.json"
                            for i in items}),
    }
    return manifest


def _extract_current_week(page: str) -> str:
    m = re.search(r'var\s+_currentWeek\s*=\s*"([^"]*)"', page)
    return m.group(1) if m else ""


def _cmp_value(diffs: list, item_id: str, field: str, old, new) -> None:
    if old != new:
        diffs.append({"item": item_id, "field": field, "old": old, "new": new})


def compare_manifests(old: dict, new: dict, *,
                      strict_artifacts: bool = False,
                      strict_images: bool = False,
                      allow_html_text_change: bool = False) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    item_diffs: list[dict] = []

    if old.get("edition") != new.get("edition"):
        errors.append(f"edition 不同：{old.get('edition')} != {new.get('edition')}")

    meta_keys = ("edition", "total", "review", "sources", "week", "weekday",
                 "year", "windowDays")
    for key in meta_keys:
        if (old.get("meta") or {}).get(key) != (new.get("meta") or {}).get(key):
            errors.append(
                f"meta.{key} 不同：{(old.get('meta') or {}).get(key)!r} "
                f"!= {(new.get('meta') or {}).get(key)!r}")
    if (old.get("meta") or {}).get("updated") != (new.get("meta") or {}).get("updated"):
        warnings.append("meta.updated 不同（重渲染时间，允许）")

    old_cats = [(c.get("i"), c.get("prefix"), c.get("name"), c.get("count"))
                for c in old.get("categories") or []]
    new_cats = [(c.get("i"), c.get("prefix"), c.get("name"), c.get("count"))
                for c in new.get("categories") or []]
    if old_cats != new_cats:
        errors.append(f"分类栏不同：old={old_cats} new={new_cats}")

    for key in ("accepted_ids", "review_ids"):
        old_set = set(old.get(key) or [])
        new_set = set(new.get(key) or [])
        missing = sorted(old_set - new_set)
        extra = sorted(new_set - old_set)
        if missing:
            errors.append(f"{key} 少了 {len(missing)} 条：{missing[:10]}")
        if extra:
            errors.append(f"{key} 多了 {len(extra)} 条：{extra[:10]}")

    old_counts = old.get("counts") or {}
    new_counts = new.get("counts") or {}
    for key in ("all_items", "unique_items", "item_json", "item_json_matched"):
        if old_counts.get(key) != new_counts.get(key):
            errors.append(f"counts.{key} 不同：{old_counts.get(key)} != "
                          f"{new_counts.get(key)}")
    if sorted(old.get("duplicate_ids") or []) != sorted(new.get("duplicate_ids") or []):
        errors.append("_allItems 重复 item_id 集合不同")
    if sorted(old_counts.get("item_json_missing_for_item") or []) != sorted(
            new_counts.get("item_json_missing_for_item") or []):
        errors.append("缺失单篇 JSON 的条目集合不同")

    old_items = old.get("items") or {}
    new_items = new.get("items") or {}
    all_ids = sorted(set(old_items) | set(new_items))
    exact_fields = (
        "title", "category", "category_idx", "source", "url", "published_date",
        "first_seen", "filter_decision", "ai_sha", "summary_sha",
        "content_html_text_sha", "ai_summary_sha", "item_json_title",
        "item_json_category", "item_json_ai_summary_sha",
    )
    for item_id in all_ids:
        a = old_items.get(item_id)
        b = new_items.get(item_id)
        if a is None:
            errors.append(f"条目 {item_id} 只出现在 new")
            continue
        if b is None:
            errors.append(f"条目 {item_id} 只出现在 old")
            continue
        for field in exact_fields:
            _cmp_value(item_diffs, item_id, field, a.get(field), b.get(field))
        if abs(_score(a.get("raw_score")) - _score(b.get("raw_score"))) > 0.01:
            item_diffs.append({
                "item": item_id, "field": "raw_score",
                "old": a.get("raw_score"), "new": b.get("raw_score")})
        if a.get("confidence_score") != b.get("confidence_score"):
            item_diffs.append({
                "item": item_id, "field": "confidence_score",
                "old": a.get("confidence_score"), "new": b.get("confidence_score")})
        if a.get("content_html_text_len") != b.get("content_html_text_len"):
            item_diffs.append({
                "item": item_id, "field": "content_html_text_len",
                "old": a.get("content_html_text_len"),
                "new": b.get("content_html_text_len")})
        if a.get("content_html_sha") != b.get("content_html_sha"):
            msg = (f"条目 {item_id} 正文 HTML 不同（图片/标签变化）："
                   f"{a.get('content_html_len')}B -> {b.get('content_html_len')}B")
            (errors if strict_images else warnings).append(msg)

    if item_diffs:
        errors.append(f"条目字段差异 {len(item_diffs)} 处")
        for d in item_diffs[:20]:
            errors.append(
                f"  {d['item']} {d['field']}: "
                f"{str(d['old'])[:80]!r} -> {str(d['new'])[:80]!r}")

    old_html = old.get("html") or {}
    new_html = new.get("html") or {}
    if old_html.get("all_items_sha") != new_html.get("all_items_sha"):
        errors.append("页面内嵌 _allItems 不同（列表内容/顺序有变）")
    if old_html.get("brief_sha") != new_html.get("brief_sha"):
        errors.append("页面内嵌 BRIEF 不同（meta/分类/首条有变）")
    if old_html.get("visible_text_sha") != new_html.get("visible_text_sha"):
        if allow_html_text_change:
            warnings.append("页面可见文本不同（--allow-html-text-change 已放行）")
        else:
            errors.append("页面可见文本不同（模板或内容有变）")
    if old_html.get("current_week") != new_html.get("current_week"):
        warnings.append(
            f"_currentWeek 不同：{old_html.get('current_week')} -> "
            f"{new_html.get('current_week')}")

    old_art = (old.get("artifacts") or {}).get("families") or {}
    new_art = (new.get("artifacts") or {}).get("families") or {}
    for family in sorted(set(old_art) | set(new_art)):
        a = old_art.get(family, {"count": 0, "bytes": 0})
        b = new_art.get(family, {"count": 0, "bytes": 0})
        if a != b:
            msg = (f"产物族 {family} 变化：count {a.get('count')} -> "
                   f"{b.get('count')}, bytes {a.get('bytes')} -> {b.get('bytes')}")
            (errors if strict_artifacts else warnings).append(msg)

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "item_diff_count": len(item_diffs),
        "old_edition": old.get("edition"),
        "new_edition": new.get("edition"),
    }


def _print_result(result: dict) -> None:
    print("=" * 72)
    print(f"报告对比：{result['old_edition']} -> {result['new_edition']}")
    print(f"结果：{'PASS（无差异）' if result['ok'] else 'FAIL'}"
          f"；条目字段差异 {result['item_diff_count']} 处")
    if result["warnings"]:
        print(f"\n警告 {len(result['warnings'])} 条：")
        for msg in result["warnings"]:
            print(f"  [WARN] {msg}")
    if result["errors"]:
        print(f"\n错误 {len(result['errors'])} 条：")
        for msg in result["errors"]:
            print(f"  [ERROR] {msg}")
    print("=" * 72)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="报告产物旧/新对比（内容级）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    wp = sub.add_parser("write", help="把 reports/ 冻结成 manifest")
    wp.add_argument("--reports", default=str(ROOT / "reports"))
    wp.add_argument("--edition", default=None,
                    help="默认从页面 meta.edition 读取")
    wp.add_argument("--out", required=True)
    wp.add_argument("--skip-assets", action="store_true",
                    help="不统计 assets/（大目录可加速）")

    cp = sub.add_parser("compare", help="对比两份 manifest")
    cp.add_argument("--old", required=True)
    cp.add_argument("--new", required=True)
    cp.add_argument("--strict-artifacts", action="store_true",
                    help="产物族数量/字节变化也算错误（默认只告警）")
    cp.add_argument("--strict-images", action="store_true",
                    help="正文 HTML 的图片标签变化也算错误（默认只比较去掉图片后的文字）")
    cp.add_argument("--allow-html-text-change", action="store_true",
                    help="允许页面可见文本变化（仅模板调整时使用）")
    cp.add_argument("--json-out", default=None,
                    help="把结构化对比结果写到该路径")

    args = ap.parse_args(argv)

    if args.cmd == "write":
        try:
            manifest = build_manifest(
                Path(args.reports), edition=args.edition,
                include_assets=not args.skip_assets)
        except Exception as exc:
            print(f"[ERROR] 生成 manifest 失败：{exc}")
            return 2
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
                       encoding="utf-8", newline="\n")
        c = manifest["counts"]
        print(f"[OK] 已写入 {out}")
        print(f"     edition={manifest['edition']} accepted={c['accepted']} "
              f"review={c['review']} item_json={c['item_json']} "
              f"html={manifest['html_bytes']}B")
        return 0

    try:
        old = json.loads(_read(Path(args.old)))
        new = json.loads(_read(Path(args.new)))
    except Exception as exc:
        print(f"[ERROR] 读取 manifest 失败：{exc}")
        return 2

    result = compare_manifests(
        old, new, strict_artifacts=args.strict_artifacts,
        strict_images=args.strict_images,
        allow_html_text_change=args.allow_html_text_change)
    _print_result(result)
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                       encoding="utf-8", newline="\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
