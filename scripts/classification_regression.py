#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分类回归：用固定的人工标注样本校验文章主题分类是否退化。

背景：``scripts/scoring_golden_test.py`` 只校验分数与收录决策，**不校验分类**。
2026-11-16 排查"分类不准确"时发现 205 条里 66 条冠亚军票差 ≤2、16 条平票，
但一直没有回归手段，所以问题长期没被发现。

用法::

    python scripts/classification_regression.py
    python scripts/classification_regression.py --input data/translated_items.json
    python scripts/classification_regression.py --min-accuracy 0.85

样本是 2026-11-15 管道产物里的 50 条随机抽样（seed=42），人工标注主题分类。
默认读冻结样本 ``tests/fixtures/classification_50.json``（含 ``golden_expected``），
不再依赖“最新一轮 translated_items 恰好包含这 50 条”。只有显式传 ``--input``
才会改读运行产物；此时默认要求 50 条全部命中，缺一条即失败，避免在残缺样本上
算出假性 PASS。确需在部分样本上调试时加 ``--allow-missing``。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.steps.scorer import SecurityScorer  # noqa: E402

# item_id, 人工判定的分类前缀, 标题（仅用于报告可读性）
DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "classification_50.json"

GOLDEN: list[tuple[str, str, str]] = [
    ("afcc6182f0765042", "②", "出成绩了！Avaddon勒索病毒劣迹昭著，6月勒索病毒占比TOP 10榜上有名"),
    ("c16fd93cff1f7239", "②", "360CERT网络安全十月月报：十月全球新增7大活跃勒索病毒家族"),
    ("346c2e2054beaedb", "②", "开发人员警惕！勒索软件FreeFix投毒供应链 致软件生态安全告急"),
    ("afba312639e508a3", "①", "Evaluating Whether GPT-6 Astra Performs Non-Functional Supply Chain Attacks"),
    ("22f6fa9d724dadc5", "②", "Vanderbilt University Takes Systems Offline After Cyber Incident"),
    ("97850fa71d73c442", "②", "Rogue remote-access campaign spread through ScreenConnect add-on"),
    ("ab3795453c6710af", "①", "An AI kill switch isn't enough. Build a fallback plan"),
    ("ebaa7c7b210385e0", "②", "勒索攻击调查上升到恐怖主义优先位地，360周鸿祎谈如何应对勒索攻击“APT化”"),
    ("77e6646054523fde", "⑥", "Privacy-Preserving Spectrum Data Obfuscation in Next-Generation Spectrum Sharing"),
    ("233f9b367c26139c", "③", "Log4j2漏洞“疫苗”上线！360 Win7盾甲发布微补丁免疫"),
    ("30657a6d8ba3c724", "②", "ArcticRAT安卓恶意软件利用隐藏VNC控制手机，受害者仅可见黑屏"),
    ("4e21929d527d0e0e", "③", "Linux基金會調查揭軟體交付速度超過資安審查能力，近6成團隊跟不上"),
    ("5acfc474346ef209", "①", "[原创]我用自研AI安全平台，把Qwen2.5-7B按OWASP LLM Top 10扫了一遍"),
    ("b3cc45f1a2b83a0e", "②", "“验证器”（Validator）— 美国国家安全局NSA（APT—C—40）的木马尖兵"),
    ("21708fb63579fd3c", "①", "用状态化反馈欺骗把自主渗透智能体引进蜜罐"),
    ("fc5c8fefb3b1e3b6", "④", "工信厅信管〔2026〕42号文件，把智能体安全从“功能”变成了“要件”"),
    ("fed823347ffd4687", "②", "独家揭秘 | 仿冒网站超3000！DeepSeek爆火背后的暗流涌动"),
    ("b63807cdbf58391d", "③", "全年披露40000+漏洞，360发布2024《漏洞分析报告》解码漏洞风险"),
    ("4e789de9fc39f9ac", "④", "《Windows7操作系统安全加固指引》发布，360 Win7盾甲全力支持!"),
    ("02c5fa85c6d42b57", "①", "Amazon Threat Intelligence observes threat actors running cybercrime with ARTEX AI agents"),
    ("c09b8b8d36bcb40a", "②", "Hackers abuse SQL Server's weak passwords to drop crypto miners and Gh0s RAT"),
    ("1598d04deeec3c58", "①", "Pre-deployment evaluation of Anthropic's upgraded Claude 3.5 Sonnet"),
    ("903071ad79ba6919", "③", "凭证植入型供应链投毒成为攻击AI开发者的典型范式—Cursor恶意Claude Code扩展事件"),
    ("fa05c4ac005dc0d0", "③", "Fortinet揭露10月底修補的100個資安漏洞"),
    ("0fb3094469ea1b04", "①", "LLM红队实战：遗传算法进化24000种Prompt注入"),
    ("6c1b68379c19a63c", "②", "企业攻防实战的“逆袭奇兵”？一文看懂360攻击欺骗防御服务"),
    ("ce5ea4c26464151f", "①", "Testing Claude on real-world electronic design"),
    ("178bdf80a6ba4793", "⑥", "Muse sleep band users weren't told their brain data was training AI"),
    ("87d9d127260730f7", "①", "Chain of thought monitorability: A new and fragile opportunity for AI safety"),
    ("f06a401a0519df15", "⑦", "首批 | 绿盟科技正式获评首批国家人工智能安全漏洞库（AIVD）技术支撑单位"),
    ("174a234b36a27074", "②", "Thousands of GitHub repos hit with secret-stealing malware"),
    ("1d1b456da79c7432", "③", "CISA Warns of Check Point 0-Day Vulnerability Exploited to Gain Root Access"),
    ("8ea958a11d37eed5", "③", "N-able發布N-central重大安全更新，修補研究人員公布的部分零時差漏洞"),
    ("6f53a5046e147666", "③", "New Supply Chain Attack Compromises Tens of Thousands of GitHub Repositories"),
    ("a55a7c3eec434fd2", "①", "Cursor 披露安全事件调查结果，恶意 Claude Code 扩展波及最多 5000 用户"),
    ("b18f6bf3ded290cd", "②", "战火燃向拉美，国内首揭“情报刺客”APT-C-43搅动委内瑞拉军情内政"),
    ("7769a2539b45ef31", "①", "Measuring AI Agents' Progress on Multi-Step Cyber Attack Scenarios"),
    ("cdad653534778d69", "②", "每周高级威胁情报解读(2026.11.06~11.12)"),
    ("910f0437f0be8427", "①", "Emerging practices in frontier AI safety frameworks"),
    ("3190d4e5fb520e39", "②", "打响WannaRen勒索疫情“反击战”，360安全大脑独家揭秘攻击全链路"),
    ("f623359844b5c921", "⑥", "Privacy Leakage from Recurrent State in LLM Inference"),
    ("c63c548e67493847", "①", "【AI安全】Agent 写文件时，路径检查通过后为什么还会越界？"),
    ("63149416e64a528a", "④", "UK-Germany Joint Statement on advanced AI safety and security"),
    ("54118bb7ecf4dbbe", "⑦", "Deepening our partnership with the Australian AI Safety Institute"),
    ("ffadf18a9131a431", "②", "杀毒软件成了后门：cPGuard更新通道被投毒"),
    ("e574cd98397677ab", "⑤", "守护Win7，360一直在行动"),
    ("f23d98d630087364", "②", "国家级港口遭网络攻击：业务转人工操作 货物装卸延误"),
    ("c5f416eb2c1585b3", "②", "供应链安全威胁档案周报——W46"),
    ("fb69af8229aa38f3", "⑤", "Maturity$^2$: Assessing the Maturity of Crypto Agility Maturity Models"),
    ("175fa407da41d908", "②", "Maersk Reveals Data Breach as Extortion Group Demands $5m"),
]

CATEGORY_NAMES = {
    "①": "AI/LLM 安全",
    "②": "威胁情报与攻防对抗",
    "③": "漏洞态势与供应链安全",
    "④": "政策法规与标准框架",
    "⑤": "产业动态与技术趋势",
    "⑥": "数据安全与隐私保护",
    "⑦": "产业与商业动态",
    "未": "未分类",
}


def _short(cat: str) -> str:
    return (cat or "未分类")[:1]


def main() -> int:
    ap = argparse.ArgumentParser(description="分类回归（固定 50 条人工标注）")
    default_input = DEFAULT_FIXTURE if DEFAULT_FIXTURE.exists() else (
        ROOT / "data" / "translated_items.json")
    ap.add_argument("--input", default=str(default_input),
                    help="样本文件路径（默认 tests/fixtures/classification_50.json）")
    ap.add_argument("--min-accuracy", type=float, default=0.88,
                    help="低于该准确率时返回非 0（默认 0.88，即不得低于冻结基线 44/50）")
    ap.add_argument("--allow-missing", action="store_true",
                    help="允许样本缺失（仅调试用；默认缺一条即失败）")
    args = ap.parse_args()

    path = Path(args.input)
    if not path.exists():
        print(f"[ERROR] 找不到输入文件：{path}")
        return 2

    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    if isinstance(payload, dict):
        payload = payload.get("items", [])
    if not isinstance(payload, list):
        print("[ERROR] 样本文件必须是 JSON 数组，或含 items 数组的对象。")
        return 2
    items = {x.get("item_id"): x for x in payload if isinstance(x, dict)}
    fixture_rows = [x for x in payload
                    if isinstance(x, dict) and x.get("golden_expected")]
    if fixture_rows and len(fixture_rows) != len(GOLDEN):
        print(f"[ERROR] 冻结样本含 {len(fixture_rows)} 条 golden_expected，"
              f"期望恰好 {len(GOLDEN)} 条。")
        return 2

    scorer = SecurityScorer()
    rows = []
    missing = []
    golden_by_id = {item_id: (expected, title) for item_id, expected, title in GOLDEN}
    for item_id, expected, title in GOLDEN:
        item = items.get(item_id)
        if not item:
            missing.append((item_id, expected, title))
            continue
        # 冻结样本自带标注时以样本为准，并校验与脚本内清单一致，防止两边漂移。
        fixture_expected = item.get("golden_expected")
        fixture_title = item.get("golden_title")
        if fixture_expected:
            if fixture_expected != expected:
                print(f"[ERROR] 样本 {item_id} 的 golden_expected={fixture_expected!r} "
                      f"与脚本清单 {expected!r} 不一致，请先修正样本。")
                return 2
            if fixture_title and fixture_title != title:
                print(f"[ERROR] 样本 {item_id} 的 golden_title 与脚本清单不一致，请先修正样本。")
                return 2
        result = scorer.score(dict(item))
        predicted = _short(result.get("category"))
        rows.append({
            "item_id": item_id,
            "title": title,
            "expected": expected,
            "predicted": predicted,
            "category": result.get("category", "未分类"),
            "stored": _short(item.get("category")),
        })

    if not rows:
        print("[ERROR] 50 条标注样本一条都没匹配到，无法回归。")
        print(f"        当前输入：{path}")
        return 2
    if missing and not args.allow_missing:
        print(f"[ERROR] 缺失 {len(missing)} 条样本，已拒绝在残缺样本上计算准确率。")
        print("        默认输入应为 tests/fixtures/classification_50.json。")
        return 2

    correct = sum(1 for r in rows if r["expected"] == r["predicted"])
    accuracy = correct / len(rows)

    print("=" * 68)
    print(f"输入：{path}")
    print(f"分类回归：{correct}/{len(rows)} 正确，准确率 {accuracy:.1%}"
          f"（阈值 {args.min_accuracy:.0%}）")
    if missing:
        print(f"缺失样本 {len(missing)} 条（item_id 不在输入文件中）：")
        for item_id, expected, title in missing:
            print(f"  - {item_id} {expected} {title[:50]}")

    print("\n分类分布（本次预测）：")
    dist = Counter(r["predicted"] for r in rows)
    for prefix, name in CATEGORY_NAMES.items():
        if dist.get(prefix):
            print(f"  {prefix} {name}: {dist[prefix]}")

    print("\n混淆矩阵（行=人工标注，列=预测）：")
    prefixes = [p for p in CATEGORY_NAMES if p != "未"]
    matrix = defaultdict(Counter)
    for r in rows:
        matrix[r["expected"]][r["predicted"]] += 1
    header = "       " + " ".join(f"{p:>2}" for p in prefixes)
    print(header)
    for exp in prefixes:
        if not matrix.get(exp):
            continue
        line = f"  {exp}    " + " ".join(
            f"{matrix[exp].get(p, 0):>2}" for p in prefixes)
        print(line)

    print("\n分类与输入文件中的旧分类不一致的条目：")
    changed = [r for r in rows if r["stored"] and r["stored"] != r["predicted"]]
    if not changed:
        print("  （无）")
    for r in changed:
        print(f"  {r['stored']} → {r['predicted']} | {r['title'][:58]}")

    print("\n判错的条目：")
    wrong = [r for r in rows if r["expected"] != r["predicted"]]
    if not wrong:
        print("  （无）")
    for r in wrong:
        print(f"  标注 {r['expected']} / 预测 {r['predicted']} | {r['title'][:58]}")

    ok = accuracy >= args.min_accuracy
    print("\n" + ("[PASS] 分类准确率达到阈值" if ok
                  else f"[FAIL] 分类准确率低于 {args.min_accuracy:.0%}，请检查词表/分类器"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
