"""网络安全内容评分引擎 — 评分 + 分类统一

基于「词级加权 + 位置加成 + 分类梯度」的累加评分机制。
关键词同时携带分类和内容类型元数据，评分与分类共用同一套关键词。

2026-09-29 修复：
  1. **同一关键词被重复计分**：关键词若标注了多个分类，原实现在每个分类下
     各累加一次（`total += cat_total`），导致同一个词贡献 2 倍分数，把分数
     推向 100 分上限。现在每个关键词只计一次，取其所属分类中最高的梯度系数；
     分类明细仍按分类归因（仅供展示，可能重叠）。
  2. **阶段1 与阶段2 口径不一致**：阶段1（quick_score）此前用“无梯度、按段
     重复累加”的独立算法，同一条目阶段1 得 22 分而阶段2 得 0 分，使
     “<30 分提前丢弃”这个阈值与阶段2 的分值毫无可比性。现在两阶段共用同一套
     计算与阈值口径，阶段1 只是把可匹配文本缩小为“标题+前200字”。
  3. **并列判定不确定**：分类与内容类型在分数并列时按字典插入顺序取第一个，
     结果对词表顺序敏感。现在统一按 (分数降序, 名称升序) 取确定值。
  4. **死代码/失效配置**：site_demotion 读的是 `item["source"]`（数据结构里
     不存在此键，实际为 `source_name`），该功能从未生效；`_has_negative_filter`
     的 source 参数在函数体内从未使用。现已修正为读取 source_name。

用法:
    from pipeline.steps.scorer import SecurityScorer
    scorer = SecurityScorer()
    result = scorer.score(item)
"""

import json
import re
from pathlib import Path

import yaml

from ..utils import SCORING_CONFIG_PATH, SETTINGS_PATH, SOURCES_PATH

DEFAULT_ACCEPT_THRESHOLD = 80
DEFAULT_REVIEW_THRESHOLD = 50

# ── 读者画像默认值（settings.json 缺省时使用）──
DEFAULT_TOPIC_WEIGHTS = {
    "① AI/LLM 安全": 0.5,
    "② 威胁情报与攻防对抗": 0.75,
    "③ 漏洞态势与供应链安全": 0.9,
    "④ 政策法规与标准框架": 0.35,
    "⑤ 产业动态与技术趋势": 1.0,
    "⑥ 数据安全与隐私保护": 0.7,
    "⑦ 产业与商业动态": 0.15,
    "未分类": 0.3,
}
DEFAULT_AUTHORITY = {"S": 1.20, "A": 1.10, "B": 1.00, "C": 0.85}
DEFAULT_CONTENT_TYPE_WEIGHTS = {
    "研究报告/白皮书": 1.15,
    "漏洞披露": 1.0,
    "攻击活动报告": 1.0,
    "工具发布": 0.85,
    "行业分析": 0.55,
    "法规/标准发布": 0.85,
    "综合": 0.9,
}

# 深度信号：不看名词，看“有没有技术证据”
_DEPTH_PATTERNS = [
    (25, r"CVE-\d{4}-\d{4,}"),
    (20, r"(RCE|LPE|SSRF|XXE|CSRF|UAF|deserial|反序列化|利用链|exploit chain|"
         r"patch diff|root cause|根因|内存破坏|堆溢出|栈溢出|类型混淆)"),
    (15, r"(reference architecture|参考架构|安全架构|架构取舍|design trade-?off|"
         r"failure mode|故障域|性能开销|benchmark|基准测试|deploy|migration|"
         r"落地|迁移|策略编排|数据面|控制面|admission control|identity management|"
         r"least privilege|design tenet|policy design|zero trust architecture|"
         r"security architecture)"),
    (10, r"(deployment|lessons|case study|postmortem|部署|案例|复盘)"),
    (10, r"(we found|we tested|we measured|we deployed|our analysis|"
         r"in our environment|我们发现|实测|复现|复盘|我们部署)"),
    (10, r"(```|curl |kubectl |docker run|terraform|apiVersion:|SELECT |import )"),
    (10, r"(dataset|benchmark|measured|样本|测试环境|对比测试|准确率|召回率|"
         r"latency|throughput|p99)"),
    (10, r"(mitigation|detection|hunting|修复建议|检测规则|缓解措施|加固)"),
]
_DEPTH_COMPILED = [(w, re.compile(p, re.I)) for w, p in _DEPTH_PATTERNS]


class SecurityScorer:
    """网络安全内容评分引擎"""

    def __init__(self, config_path: Path = SCORING_CONFIG_PATH):
        self.config = self._load_config(config_path)
        self.settings = self._load_settings()
        self.profile = self.settings.get("reader_profile", {}) or {}
        self.quality = self.settings.get("quality", {}) or {}
        self.topic_weights = self.config.get("category_weights") or DEFAULT_TOPIC_WEIGHTS
        self.content_type_weights = (self.config.get("content_type_weights")
                                     or DEFAULT_CONTENT_TYPE_WEIGHTS)
        self.authority_multipliers = (self.quality.get("authority_multipliers")
                                      or DEFAULT_AUTHORITY)
        self.series_penalty = float(self.quality.get("series_penalty", 25) or 0)
        self.depth_bonus_max = float(self.quality.get("depth_bonus_max", 60) or 0)
        self.commercial_penalty_max = float(
            self.quality.get("commercial_penalty_max", 100) or 100)
        self.max_per_source = int(
            (self.quality.get("quotas", {}) or {}).get("max_per_source", 3) or 3)
        self.source_meta = self._load_source_meta()
        self._build_indices()
        self._build_commercial_patterns()
        self._build_content_caps()

    @staticmethod
    def _load_settings() -> dict:
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _load_source_meta() -> dict:
        """source_name -> {group, tier}，用于信源权威度。"""
        meta: dict = {}
        try:
            with open(SOURCES_PATH, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            for src in cfg.get("sources", []):
                if isinstance(src, dict) and src.get("name"):
                    meta[src["name"]] = {
                        "group": src.get("group", ""),
                        "tier": src.get("tier", ""),
                    }
        except Exception:
            pass
        return meta

    def _build_content_caps(self):
        """命中即封顶的规则（漏洞详情 / 复现 / 汇总清单类稿件）。

        2026-11-14 依据选文标注证据新增：被标"漏洞详情不关注"的条目集中在
        补丁星期二汇总 / 漏洞扫描类稿件，它们靠 CVE、RCE 等强词堆到 200 分以上，
        调阈值与主题权重都拦不住，只能用硬封顶把它们打出收录线。

        2026-11-15 按生产 35 条标注事件（28 条有效）扩充为 4 类：漏洞详情/通告、
        漏洞复现/利用分析、漏洞/安全汇总清单、APT 组织揭秘/攻防演练。
        封顶值仍取 51：刚过复核线（50）、进不了收录线（80），主榜不占版面，
        但零日线索仍能在「待复核」里查到，不丢信息。

        规则按**标题**匹配（正文里顺带提一句不算）。单条规则支持：

        - ``regex``: 为真时 ``patterns`` 按正则编译，否则按字面量转义
        - ``exclude_patterns``: 命中任一即豁免本条规则（如「在野利用 / 零日」
          这类紧急预警不能被"漏洞详情"封顶误伤）
        """
        cfg = self.config.get("content_caps") or {}
        self.content_caps_enabled = bool(cfg.get("enabled", False))
        self.content_cap_rules: list[tuple[str, float, re.Pattern, re.Pattern | None]] = []
        # 白名单（2026-11-16）：命中即豁免所有封顶规则。用于“同一批词既出现在
        # 不想要的漏洞通告里、也出现在想保留的 AI/攻防文章里”的场景，
        # 如「AI 只改动 7 个神经元埋后门」不能被“恶意软件/后门”封顶误伤。
        self.content_keep_rx: re.Pattern | None = None
        keeps = [p for p in (cfg.get("keep_patterns") or [])
                 if isinstance(p, str) and p.strip()]
        if keeps:
            self.content_keep_rx = re.compile(
                "|".join(f"(?:{p})" for p in keeps), re.I)
        if not self.content_caps_enabled:
            return
        for rule in cfg.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            patterns = [p for p in (rule.get("patterns") or [])
                        if isinstance(p, str) and p.strip()]
            if not patterns:
                continue
            try:
                cap = float(rule.get("cap", 45))
            except (TypeError, ValueError):
                cap = 45.0
            name = str(rule.get("name") or "内容封顶")[:20]
            use_regex = bool(rule.get("regex", False))
            if use_regex:
                expr = "|".join(f"(?:{p})" for p in patterns)
            else:
                expr = "|".join(re.escape(p) for p in
                                sorted(patterns, key=len, reverse=True))
            exclude_rx = None
            excludes = [p for p in (rule.get("exclude_patterns") or [])
                        if isinstance(p, str) and p.strip()]
            if excludes:
                if use_regex:
                    eexpr = "|".join(f"(?:{p})" for p in excludes)
                else:
                    eexpr = "|".join(re.escape(p) for p in excludes)
                exclude_rx = re.compile(eexpr, re.I)
            self.content_cap_rules.append(
                (name, cap, re.compile(expr, re.I), exclude_rx))

    def _content_cap(self, title: str) -> tuple[str, float] | tuple[None, None]:
        """返回 (规则名, 封顶分)；未命中返回 (None, None)。"""
        if not title or not self.content_cap_rules:
            return None, None
        if self.content_keep_rx is not None and self.content_keep_rx.search(title):
            return None, None
        for name, cap, pattern, exclude in self.content_cap_rules:
            if not pattern.search(title):
                continue
            if exclude is not None and exclude.search(title):
                continue
            return name, cap
        return None, None

    def _build_commercial_patterns(self):
        cfg = self.config.get("commercial_filters", {}) or {}
        self.commercial_weights = cfg.get("weights", {}) or {}
        self.commercial_patterns = {}
        for key, words in cfg.items():
            if key == "weights" or not isinstance(words, list):
                continue
            self.commercial_patterns[key] = [w for w in words if isinstance(w, str) and w]
        self.series_patterns = [w for w in self.commercial_patterns.pop("series_patterns", [])
                                if w]

    # ── 配置加载 ──

    def _load_config(self, path: Path) -> dict:
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def _build_indices(self):
        c = self.config

        # 权重配置
        self.strong_weight = c["strong"]["weight"]
        self.medium_weight = c["medium"]["weight"]
        self.weak_weight = c["weak"]["weight"]
        self.position_mult = c["position_multipliers"]
        self.thresholds = c["thresholds"]
        self.lead_max = c.get("lead_max_chars", 200)
        self.tail_min = c.get("tail_min_total_chars", 400)
        self.neg = c.get("negative_filters", {})
        self.ambiguity = c.get("ambiguity_rules", {})

        # 关键词索引：text.lower() -> {text, categories: [], content_types: []}
        self.strong_kw_list = []
        self.strong_index = {}
        for entry in c["strong"]["keywords"]:
            text = entry["text"]
            self.strong_kw_list.append(text)
            self.strong_index[text.lower()] = {
                "text": text,
                "categories": entry.get("categories", []),
                "content_types": entry.get("content_types", []),
            }

        self.medium_kw_list = []
        self.medium_index = {}
        self.medium_type_index = {}
        for entry in c["medium"]["keywords"]:
            text = entry["text"]
            kw_type = entry.get("type", "normal")
            self.medium_kw_list.append(text)
            self.medium_index[text.lower()] = {
                "text": text,
                "type": kw_type,
                "categories": entry.get("categories", []),
                "content_types": entry.get("content_types", []),
            }
            self.medium_type_index[text.lower()] = kw_type

        self.weak_kw_list = []
        self.weak_index = {}
        for entry in c["weak"]["keywords"]:
            text = entry["text"]
            self.weak_kw_list.append(text)
            self.weak_index[text.lower()] = {
                "text": text,
                "categories": entry.get("categories", []),
                "content_types": entry.get("content_types", []),
            }

        # 歧义规则快速查找
        self.ambiguity_lookup = {}
        for kw, rule in self.ambiguity.items():
            self.ambiguity_lookup[kw.lower()] = rule

        # 分类元数据统一由 config/categories.json 提供，这里不再重复读取
        # 内容类型元数据
        self.content_types_meta = c.get("content_types", {})

        # 预编译词边界 regex：纯 ASCII 关键词用词边界匹配防误报
        self._ascii_patterns = {}
        for kw_text in self.strong_kw_list + self.medium_kw_list + self.weak_kw_list:
            if kw_text and self._is_ascii_only(kw_text):
                self._ascii_patterns[kw_text.lower()] = re.compile(
                    r'\b' + re.escape(kw_text) + r'\b', re.IGNORECASE
                )

    # ── 文本分段 ──

    @staticmethod
    def _is_ascii_only(text: str) -> bool:
        """判断关键词是否纯ASCII（纯ASCII关键词需用词边界匹配防误报）"""
        return bool(text) and all(ord(c) < 128 for c in text)

    def _segment_text(self, item: dict) -> dict[str, str]:
        """将条目文本分割为 title / lead / body / tail"""
        title = item.get("title") or ""

        body_text = item.get("summary") or ""
        # full_body（content:encoded）> original_summary（fulltext_extractor 备份）> summary
        for field in ("full_body", "original_summary"):
            val = item.get(field) or ""
            if len(val) > len(body_text):
                body_text = val

        if not body_text.strip():
            return {"title": title, "lead": "", "body": "", "tail": ""}

        if len(body_text) > self.tail_min:
            lead = body_text[:self.lead_max]
            tail = body_text[-self.lead_max:]
            body = body_text[self.lead_max:-self.lead_max]
        else:
            lead = body_text[:self.lead_max]
            tail = ""
            body = body_text[self.lead_max:] if len(body_text) > self.lead_max else ""

        return {"title": title, "lead": lead, "body": body, "tail": tail}

    # ── 歧义消解 ──

    def _check_ambiguity(self, kw: str, text: str) -> bool:
        """检查关键词是否满足歧义规则，True=通过（可以计分）"""
        rule = self.ambiguity_lookup.get(kw.lower())
        if rule is None:
            return True

        text_lower = text.lower()

        for pattern in rule.get("exclude_patterns", []):
            if pattern.lower() in text_lower:
                return False

        prefixes = rule.get("requires_prefix", [])
        if prefixes:
            if not any(p.lower() in text_lower for p in prefixes):
                return False

        return True

    def _should_score(self, kw_text: str) -> bool:
        """检查关键词是否实际贡献分数（standalone_score=false 不计分，仅用于分类）"""
        rule = self.ambiguity_lookup.get(kw_text.lower())
        return not (rule and rule.get("standalone_score") is False)

    # ── 词边界感知匹配 ──

    def _kw_matches(self, kw_text: str, text: str,
                    text_lower: str | None = None) -> bool:
        """检查关键词是否匹配文本——纯ASCII用词边界regex，含CJK用子串匹配。

        text_lower 由调用方按段预计算：原先每个关键词都把整段正文 lower()
        一遍，143 条 × 3 段 × 800 词 = 89 万次，是评分阶段最大的开销。
        """
        if not kw_text.strip() or not text:
            return False
        kw_lower = kw_text.lower()
        if text_lower is None:
            text_lower = text.lower()
        pattern = self._ascii_patterns.get(kw_lower)
        if pattern:
            # 词边界 regex 只能匹配到字面量，先用 C 层子串查找做必要条件
            # 预判，可把 11 万次正则 search 降到几千次。
            if kw_lower not in text_lower:
                return False
            return bool(pattern.search(text))
        return kw_lower in text_lower

    # ── 读者画像：主题 / 深度 / 权威 / 商业噪声 ──

    def _match_word(self, text: str, word: str) -> bool:
        if not text or not word:
            return False
        if self._is_ascii_only(word):
            return bool(re.search(r'\b' + re.escape(word) + r'\b', text, re.I))
        return word.lower() in text.lower()

    def _source_tier(self, item: dict) -> str:
        name = item.get("source_name") or ""
        meta = self.source_meta.get(name, {})
        # settings 的显式覆盖优先，其次 source_config 的 tier，最后按组默认
        overrides = ((self.quality.get("source_tiers", {}) or {}).get("overrides", {}) or {})
        if name in overrides:
            return str(overrides[name]).upper()
        tier = (meta.get("tier") or "").upper()
        if tier:
            return tier
        group = meta.get("group") or ""
        defaults = ((self.quality.get("source_tiers", {}) or {})
                    .get("default_by_group", {}) or {})
        return str(defaults.get(group, "B")).upper()

    def _depth_score(self, item: dict, text: str) -> tuple[int, list[str]]:
        """0-100 的深度分：看技术证据，不看名词数量。"""
        score = 0
        hits: list[str] = []
        title = item.get("title") or ""
        body = text or ""
        for weight, pattern in _DEPTH_COMPILED:
            if pattern.search(body):
                score += weight
                hits.append(pattern.pattern[:24])
        # 标题里的技术证据额外加权（标题命中往往意味着文章主线就是技术）
        if re.search(r"CVE-\d{4}-\d{4,}|RCE|SSRF|XXE|利用链|漏洞|exploit|vulnerab", title, re.I):
            score += 10
        if re.search(r"(architecture|design|reference|deployment|lessons|"
                     r"架构|设计|工程实践|部署|实践|复盘)", title, re.I):
            score += 20
        length = len(body)
        if length >= 3000:
            score += 5
        if length >= 8000:
            score += 5
        return min(100, score), hits

    def _commercial_score(self, item: dict, text: str, content_type: str,
                          depth: int) -> tuple[int, list[str]]:
        """0-100 的商业/营销噪声分。只统计标题与开头，避免误伤技术文中的引用。"""
        title = item.get("title") or ""
        lead = (item.get("summary") or "")[:400]
        probe = f"{title} {lead}"
        score = 0
        hits: list[str] = []
        for key, words in self.commercial_patterns.items():
            matched = [w for w in words if self._match_word(probe, w)]
            if matched:
                weight = float(self.commercial_weights.get(key, 0) or 0)
                score += weight
                hits.append(f"{key}({matched[0]})")
        if content_type == "行业分析" and depth < 30:
            score += 20
            hits.append("行业分析且无深度")
        return min(int(self.commercial_penalty_max), int(score)), hits

    def _series_hit(self, title: str) -> bool:
        return any(self._match_word(title, w) for w in self.series_patterns)

    def _topic_mult(self, category: str) -> float:
        try:
            return max(0.05, min(1.2, float(self.topic_weights.get(category, 0.3))))
        except (TypeError, ValueError):
            return 0.3

    def _content_type_mult(self, content_type: str) -> float:
        try:
            return max(0.4, min(1.2, float(
                self.content_type_weights.get(content_type, 1.0))))
        except (TypeError, ValueError):
            return 1.0

    def _apply_relevance(self, item: dict, ev: dict, category: str,
                         content_type: str, all_text: str) -> dict:
        """在关键词分之上叠加读者画像，返回最终分数与可解释字段。"""
        tier = self._source_tier(item)
        authority = float(self.authority_multipliers.get(tier, 1.0))
        topic = self._topic_mult(category)
        ct_mult = self._content_type_mult(content_type)
        depth, depth_hits = self._depth_score(item, all_text)
        commercial, commercial_hits = self._commercial_score(
            item, all_text, content_type, depth)
        series_hit = self._series_hit(item.get("title") or "")
        series_penalty = self.series_penalty if series_hit else 0

        keyword_raw = float(ev.get("raw_score", 0) or 0)
        depth_bonus = depth / 100.0 * self.depth_bonus_max
        adjusted = (keyword_raw * authority * topic * ct_mult
                    + depth_bonus
                    - commercial - series_penalty)
        floor_applied = False
        # 高权威、有技术证据的研究/通告给一个下限，避免被低关键词密度误杀
        if tier in ("S", "A") and depth >= 50:
            floored = max(adjusted, 55 + depth * 0.3)
            floor_applied = floored > adjusted
            adjusted = floored

        # 发布稿硬性封顶：标题是“Introducing/发布/推出/上线/Now Available”
        # 且没有足够技术深度时，不允许靠产品名词堆到收录线。
        title = item.get("title") or ""
        # 2026-11-14 补「新功能 / 功能更新 / What's new」：厂商月度功能更新稿
        # 实测以 106.5 分上屏且未触发封顶（如 Microsoft Security「新功能：2026年11月」）。
        launch_like = bool(re.search(
            r"^\s*(Introducing|Announces|Launches|Named a Leader|Recognized|Award|Ranked)\b|"
            r"(Marketplace|Now Available|Request a Demo|新品发布|正式发布|重磅发布|全新发布)|"
            r"(新功能|功能更新|功能上新|What's New|What’s New|Feature Update)|"
            r"^\s*(发布|推出|上线)", title, re.I))
        launch_cap = False
        if launch_like and depth < 80:
            capped = min(adjusted, 45)
            launch_cap = capped < adjusted
            adjusted = capped
            commercial_hits.append("发布稿封顶")

        # 漏洞汇总 / 补丁汇总硬封顶（配置见 scoring_keywords.json 的 content_caps）。
        cap_name, cap_value = self._content_cap(title)
        content_cap = 0.0
        if cap_value is not None and adjusted > cap_value:
            content_cap = cap_value
            adjusted = cap_value
            commercial_hits.append(f"{cap_name}封顶")

        adjusted = round(max(0.0, adjusted), 1)
        score_int = int(min(100, round(adjusted)))

        accept_threshold = float(self.thresholds.get("accept_threshold", 80))
        review_threshold = float(self.thresholds.get("review_threshold", 50))
        if score_int >= accept_threshold:
            decision, level = "accepted", "high"
        elif score_int >= review_threshold:
            decision, level = "review", "medium"
        else:
            decision, level = "filtered", "non-security"

        reason_parts = [
            f"主题×{topic:g}",
            f"权威{tier}×{authority:g}",
            f"深度+{depth / 100.0 * self.depth_bonus_max:.0f}",
        ]
        if commercial:
            reason_parts.append(f"商业-{commercial}")
        if series_penalty:
            reason_parts.append(f"系列-{series_penalty:g}")
        reason_parts.append(f"关键词{keyword_raw:g}→相关性{adjusted:g}")

        return {
            "score": score_int,
            "raw_score": adjusted,
            "relevance_score": round(min(100.0, adjusted), 1),
            "level": level,
            "decision": decision,
            "topic_fit": round(topic * 100, 1),
            "depth_score": depth,
            "commercial_score": commercial,
            "authority_tier": tier,
            "authority_multiplier": authority,
            "series_hit": series_hit,
            "selection_reason": "，".join(reason_parts),
            "depth_hits": depth_hits,
            "commercial_hits": commercial_hits,
            "score_breakdown": {
                "keyword_raw": round(keyword_raw, 1),
                "authority_tier": tier,
                "authority_multiplier": authority,
                "topic_weight": topic,
                "content_type_multiplier": ct_mult,
                "depth_score": depth,
                "depth_bonus": round(depth_bonus, 1),
                "commercial_score": commercial,
                "series_penalty": series_penalty,
                "floor_applied": floor_applied,
                "launch_cap": launch_cap,
                "content_cap": content_cap,
                "content_cap_hit": cap_name or "",
                "final_raw_score": adjusted,
                "accept_threshold": accept_threshold,
                "review_threshold": review_threshold,
            },
        }

    # ── 负向过滤 ──

    def _has_negative_filter(self, text: str) -> bool:
        """检查是否命中负向过滤规则"""
        text_lower = text.lower()
        for pattern in self.neg.get("industry_exclusions", []):
            if pattern.lower() in text_lower:
                return True
        for pattern in self.neg.get("content_type_exclusions", []):
            if pattern.lower() in text_lower:
                return True
        return False

    # ── 领域分类（用分级加权分，而不是命中词个数） ──

    # ② 是"事件型"大类，通用攻击词最多；标题已明确指向其他主题时
    # 不应该再被它抢走（2026-11-16 实测 57.5% 的条目落在 ②）。
    _GENERIC_CATEGORY = "② 威胁情报与攻防对抗"
    _TITLE_OVERRIDE_RATIO = 0.3
    _BUSINESS_CATEGORY = "⑦ 产业与商业动态"

    def _classify(self, matched_all: dict, cat_details: dict | None = None) -> str:
        """基于分类梯度得分确定主题分类。

        2026-11-16 改：原先按"命中关键词个数"投票（强 2 / 中弱 1），
        不看位置、不看证据强弱，导致正文里大量通用攻击词把 AI/漏洞/政策
        稿件全部拉进 ②（实测 57.5% 的条目落在 ②，16 条平票靠分类名决胜）。

        现在直接复用评分阶段的 cat_details：它按"强词锚点 + 梯度折扣"
        计算每个分类的加权分，并已排除 standalone_score=false 的伞形词。
        标题强词（位置系数达到标题档）另做两件事：
          1. 同分时优先标题指向的分类；
          2. 冠军是 ② 时，若标题明确指向其他分类且该分类得分不低于
             ② 的 30%，改判该分类——标题在说"漏洞/政策/AI"、正文在说
             "攻击"时，听标题的。
        商业强词出现在标题时直接归 ⑦（融资/收购/财报/获评等），这类稿子
        按 0.15 主题权重本就不占版面，只用于后台过滤与待复核。
        """
        # 1) 首选：评分阶段的分类加权分（已含梯度与伞形词过滤）
        scores: dict[str, float] = {}
        if cat_details:
            for cat, detail in cat_details.items():
                try:
                    val = float((detail or {}).get("score", 0) or 0)
                except (TypeError, ValueError):
                    val = 0.0
                if val > 0:
                    scores[cat] = val

        # 2) 兜底：关注源直采等没有 cat_details 的场景，保留旧的计数口径
        if not scores:
            for kw_text, info in matched_all.items():
                for cat in info.get("categories", []):
                    weight = 2 if kw_text.lower() in self.strong_index else 1
                    scores[cat] = scores.get(cat, 0) + weight

        if not scores:
            return "未分类"

        top = max(scores.values())
        tied = sorted(c for c, v in scores.items() if v == top)
        title_cats = self._title_categories(matched_all)
        title_strong_cats = self._title_categories(matched_all, strong_only=True)

        # 商业动态：标题里出现商业强词（融资/收购/财报/获评…）直接归 ⑦
        if self._BUSINESS_CATEGORY in title_strong_cats:
            return self._BUSINESS_CATEGORY

        if len(tied) > 1:
            preferred = [c for c in tied if c in title_cats]
            if len(preferred) == 1:
                return preferred[0]

        best = tied[0]

        # 3) ② 降级：标题已明确指向他类时，不让通用事件词独占
        if best == self._GENERIC_CATEGORY and title_cats:
            alternatives = [
                (cat, val) for cat, val in scores.items()
                if cat != best and cat in title_cats
                and val >= top * self._TITLE_OVERRIDE_RATIO
            ]
            if alternatives:
                return max(alternatives, key=lambda x: (x[1], x[0]))[0]

        return best

    def _title_categories(self, matched_all: dict,
                          strong_only: bool = False) -> set[str]:
        """返回在标题中命中的关键词所属分类集合。

        matched_all 里的 ``mult`` 是位置系数（标题 2 / 导语 1.5 / 正文 1 /
        尾部 0.5），取到标题档即视为标题命中；同一关键词在标题与正文都出现
        时取最高系数，因此不会漏。
        """
        try:
            title_mult = float(self.position_mult.get("title", 2))
        except (TypeError, ValueError):
            title_mult = 2.0
        cats: set[str] = set()
        for kw_text, info in matched_all.items():
            if strong_only and kw_text.lower() not in self.strong_index:
                continue
            try:
                mult = float(info.get("mult", 0) or 0)
            except (TypeError, ValueError):
                mult = 0.0
            if mult >= title_mult - 1e-9:
                cats.update(info.get("categories", []))
        return cats

    # ── 内容类型推断 ──

    def _infer_content_type(self, matched_all: dict, text: str) -> str:
        """从匹配关键词的 content_types 和全文扫描推断内容类型"""
        # 方法1：从关键词 content_type 聚合
        ct_scores = {}
        for kw_text, info in matched_all.items():
            for ct in info.get("content_types", []):
                ct_scores[ct] = ct_scores.get(ct, 0) + 1

        # 方法2：全文模式匹配（覆盖更广）
        text_lower = text.lower()
        broad_map = {
            "研究报告/白皮书": ["白皮书", "研究报告", "whitepaper", "white paper",
                               "研究", "research paper", "技术报告"],
            "漏洞披露": ["cve-", "漏洞披露", "vulnerability disclosure", "0-day",
                         "advisory", "安全公告", "漏洞预警"],
            "攻击活动报告": ["apt", "攻击活动", "threat actor", "threat group",
                            "入侵", "intrusion", "campaign", "攻击链"],
            "工具发布": ["工具", "tool", "发布", "release", "开源项目"],
            "行业分析": ["市场", "market", "报告", "analysis", "趋势",
                         "gartner", "forrester", "行业"],
            "法规/标准发布": ["法规", "regulation", "标准", "standard", "法律",
                             "法案", "合规", "compliance", "nist", "iso"],
        }
        for ct, patterns in broad_map.items():
            score = 0
            for p in patterns:
                if self._is_ascii_only(p):
                    if re.search(r'\b' + re.escape(p) + r'\b', text, re.IGNORECASE):
                        score += 1
                elif p.lower() in text_lower:
                    score += 1
            if score > 0:
                ct_scores[ct] = ct_scores.get(ct, 0) + score

        if not ct_scores:
            return "综合"
        # 并列时按类型名升序，保证可复现
        return sorted(ct_scores.items(), key=lambda x: (-x[1], x[0]))[0][0]

    # ── 三级梯度计分（pairing_rules） ──

    # 各层级的默认系数（与配置缺省时保持一致）
    _TIER_DEFAULTS = {
        "tier_a": (1.0, 1.0),
        "tier_b": (0.6, 0.3),
        "tier_c": (0.5, 0.2),
        "tier_d": (0.0, 0.0),
    }

    def _tier_ratios(self, group: dict) -> tuple[str, float, float]:
        """按分类内部证据判定层级，返回 (层级名, 中词系数, 弱词系数)"""
        pairing = self.config.get("pairing_rules", {})
        has_strong = any(self._should_score(k["text"]) for k in group["strong"])
        core_medium_count = sum(
            1 for m in group["medium"]
            if m["type"] == "core" and self._should_score(m["text"]))
        normal_medium_count = sum(
            1 for m in group["medium"]
            if m["type"] == "normal" and self._should_score(m["text"]))

        if has_strong:
            tier = "tier_a"
        elif core_medium_count >= 1:
            tier = "tier_b"
        elif normal_medium_count >= 2:
            tier = "tier_c"
        else:
            tier = "tier_d"
        default_med, default_weak = self._TIER_DEFAULTS[tier]
        node = pairing.get(tier, {})
        return (tier,
                float(node.get("medium_score_ratio", default_med)),
                float(node.get("weak_score_ratio", default_weak)))

    def _score_with_pairing_rules(
        self,
        strong_matched: dict,
        medium_matched: dict,
        weak_matched: dict,
    ) -> tuple[float, dict]:
        """基于 pairing_rules 四级梯度计分，按分类独立判定层级。

        关键点：**每个关键词只在总分中计一次**。关键词若标注了多个分类，
        取其所属分类中最高的梯度系数；分类明细按分类归因，因此明细之和
        可能大于总分（仅作展示）。

        返回:
            (total_score, per_category_detail)
        """
        # -- 第1步：按分类聚合，同时记录关键词 -> 分类列表 --
        cat_groups: dict[str, dict] = {}
        global_medium: list[dict] = []
        global_weak: list[dict] = []

        def _add(cat, bucket, entry):
            cat_groups.setdefault(cat, {"strong": [], "medium": [], "weak": []})[bucket].append(entry)

        for kw_text, info in strong_matched.items():
            entry = {"text": kw_text, "mult": info["mult"]}
            for cat in info.get("categories", []):
                _add(cat, "strong", entry)

        for kw_text, info in medium_matched.items():
            kw_type = self.medium_type_index.get(kw_text.lower(), "normal")
            entry = {"text": kw_text, "mult": info["mult"], "type": kw_type}
            cats = info.get("categories", [])
            if cats:
                for cat in cats:
                    _add(cat, "medium", entry)
            else:
                global_medium.append(entry)

        for kw_text, info in weak_matched.items():
            entry = {"text": kw_text, "mult": info["mult"]}
            cats = info.get("categories", [])
            if cats:
                for cat in cats:
                    _add(cat, "weak", entry)
            else:
                global_weak.append(entry)

        # -- 第2步：各分类独立判定层级 --
        cat_tiers: dict[str, tuple[str, float, float]] = {}
        for cat, group in cat_groups.items():
            cat_tiers[cat] = self._tier_ratios(group)

        # -- 第3步：每个关键词只计一次，取所属分类中最高的梯度系数 --
        best_ratio: dict[tuple[str, str], float] = {}

        def _note(kind, kw_text, ratio):
            key = (kind, kw_text)
            if ratio > best_ratio.get(key, -1):
                best_ratio[key] = ratio

        for cat, group in cat_groups.items():
            _tier, med_ratio, weak_ratio = cat_tiers[cat]
            for k in group["strong"]:
                _note("strong", k["text"], k["mult"])
            for m in group["medium"]:
                _note("medium", m["text"], med_ratio * m["mult"])
            for w in group["weak"]:
                _note("weak", w["text"], weak_ratio * w["mult"])

        total = 0.0
        # 强词
        for (kind, kw_text), ratio in best_ratio.items():
            if not self._should_score(kw_text):
                continue
            if kind == "strong":
                total += self.strong_weight * ratio
            elif kind == "medium":
                total += self.medium_weight * ratio
            else:
                total += self.weak_weight * ratio

        # -- 第4步：无分类归属的中/弱词，按全额计分（每个词只计一次） --
        for m in global_medium:
            if self._should_score(m["text"]):
                total += self.medium_weight * m["mult"]
        for w in global_weak:
            if self._should_score(w["text"]):
                total += self.weak_weight * w["mult"]

        # -- 第5步：分类归因明细（仅供展示，重叠时之和大于总分） --
        cat_details: dict[str, dict] = {}
        for cat, group in cat_groups.items():
            tier, med_ratio, weak_ratio = cat_tiers[cat]
            cat_total = 0.0
            for kw in group["strong"]:
                if self._should_score(kw["text"]):
                    cat_total += self.strong_weight * kw["mult"]
            for m in group["medium"]:
                if self._should_score(m["text"]):
                    cat_total += self.medium_weight * m["mult"] * med_ratio
            for w in group["weak"]:
                if self._should_score(w["text"]):
                    cat_total += self.weak_weight * w["mult"] * weak_ratio
            cat_details[cat] = {"tier": tier, "score": round(cat_total, 1)}

        return total, cat_details

    # ── 关键词匹配 ──

    def _collect_matches(self, segments: dict[str, str]) -> tuple[dict, dict, dict]:
        """按段匹配关键词，同一关键词取最高位置加成"""
        strong_matched: dict = {}
        medium_matched: dict = {}
        weak_matched: dict = {}

        buckets = (
            (self.strong_kw_list, self.strong_index, strong_matched),
            (self.medium_kw_list, self.medium_index, medium_matched),
            (self.weak_kw_list, self.weak_index, weak_matched),
        )

        for seg_name, seg_text in segments.items():
            if not seg_text:
                continue
            seg_lower = seg_text.lower()
            mult = self.position_mult.get(seg_name, 1.0)
            for kw_list, index, matched in buckets:
                for kw_text in kw_list:
                    if not kw_text.strip():
                        continue
                    if not self._kw_matches(kw_text, seg_text, seg_lower):
                        continue
                    prev = matched.get(kw_text)
                    if prev is None or mult > prev["mult"]:
                        info = index.get(kw_text.lower(), {})
                        matched[kw_text] = {
                            "mult": mult,
                            "categories": info.get("categories", []),
                            "content_types": info.get("content_types", []),
                        }
        return strong_matched, medium_matched, weak_matched

    def _filter_ambiguity(self, kw_dict: dict, all_text: str) -> dict:
        return {kw: info for kw, info in kw_dict.items()
                if self._check_ambiguity(kw, all_text)}

    def _evaluate(self, item: dict, strong_matched: dict, medium_matched: dict,
                  weak_matched: dict, all_text: str):
        """统一的总分/决策计算，阶段1 与阶段2 共用，保证两阶段口径一致"""
        if "pairing_rules" in self.config:
            total, cat_details = self._score_with_pairing_rules(
                strong_matched, medium_matched, weak_matched)
        else:
            # 旧版兼容：简单累加（保留 requires_strong_or_medium 开关语义）
            medium_needs_context = self.config["medium"].get(
                "requires_strong_or_medium", False)
            has_strong_kw = any(self._should_score(k) for k in strong_matched)
            total = 0.0
            for kw_text, info in strong_matched.items():
                if self._should_score(kw_text):
                    total += self.strong_weight * info["mult"]
            if not medium_needs_context or has_strong_kw:
                for kw_text, info in medium_matched.items():
                    if self._should_score(kw_text):
                        total += self.medium_weight * info["mult"]
            for kw_text, info in weak_matched.items():
                if self._should_score(kw_text):
                    total += self.weak_weight * info["mult"]
            cat_details = {}

        # 负向过滤
        has_strong = any(self._should_score(k) for k in strong_matched)
        has_negative = self._has_negative_filter(all_text)

        site_demotion = self.neg.get("site_demotion", {})
        source_name = item.get("source_name") or ""
        if site_demotion.get("enabled") and source_name in site_demotion.get("demoted_sites", []):
            total += site_demotion.get("default_penalty", -20)

        if has_negative and not has_strong:
            total = min(total, self.neg.get("negative_score_cap", 29))
            total = max(total, 10)

        # 原始证据强度：**不截顶**。截顶后的分数用于门槛判断（语义是“≥门槛”），
        # 但 100 分封顶后大量条目同为满分、彼此无法排序。保留原始值用于排序与
        # 展示，让“证据更强”的条目能排在前面。
        raw_score = round(max(0.0, total), 1)

        total = max(0, min(100, total))
        score_int = round(total)

        accept_threshold = self.thresholds.get(
            "accept_threshold", self.thresholds.get("direct_accept", DEFAULT_ACCEPT_THRESHOLD))
        review_threshold = self.thresholds.get("review_threshold", DEFAULT_REVIEW_THRESHOLD)

        if score_int >= accept_threshold:
            decision, level = "accepted", "high"
        elif score_int >= review_threshold:
            decision, level = "review", "medium"
        else:
            decision, level = "filtered", "non-security"

        # 收录的强证据门槛：仅靠少量强特征词到线时降为待复核。
        # 由 config/scoring_keywords.json 的 thresholds.min_strong_for_accept 控制，
        # **默认 0 = 不启用**。
        #
        # 为什么不默认启用：2026-10-08 用本轮 139 条真实数据实测，取 2 时会把
        # 明确的安全要闻一并降级 —— 例如
        #   「Citrix warns of actively exploited NetScaler flaw」（仅命中 threat actor）
        #   「Police Target KillSec Ransomware Group with Arrests」（仅命中 ransomware）
        # 根因是强词表以 AI 话题词为主，而 vulnerability / exploit / ransomware
        # 这类经典安全事件词大多位于中词层，导致“按强词计数”惩罚了真安全新闻。
        # 启用前请先按上面的方法用真实数据回归，确认不会误伤。
        gate_note = ""
        try:
            min_strong = int(self.thresholds.get("min_strong_for_accept", 0) or 0)
        except (TypeError, ValueError):
            min_strong = 0
        strong_count = len(strong_matched)
        if min_strong > 0 and decision == "accepted" and strong_count < min_strong:
            decision, level = "review", "medium"
            gate_note = f"仅命中{strong_count}个强特征词（收录需≥{min_strong}个），降为待复核"

        return {
            "score": score_int,
            "raw_score": raw_score,
            "level": level,
            "decision": decision,
            "cat_details": cat_details,
            "has_negative": has_negative,
            "has_strong": has_strong,
            "gate_note": gate_note,
        }

    # ── 综合评分 ──

    def score(self, item: dict) -> dict:
        """对单条资讯进行完整评分（使用全文可匹配文本）。

        返回:
            score: 0-100 分（截顶，用于与门槛比较）
            raw_score: 不截顶的原始证据强度（用于排序，>100 说明证据叠加超过满分）
            level: "high" / "medium" / "low" / "non-security"
            decision: "accepted" / "review" / "filtered"
            category: 安全领域分类字符串
            content_type: 内容类型
            matched: {strong: [...], medium: [...], weak: [...]}
            reason: 判定理由简述
        """
        segments = self._segment_text(item)
        all_text = " ".join(v for v in segments.values() if v)

        strong_matched, medium_matched, weak_matched = self._collect_matches(segments)
        strong_matched = self._filter_ambiguity(strong_matched, all_text)
        medium_matched = self._filter_ambiguity(medium_matched, all_text)
        weak_matched = self._filter_ambiguity(weak_matched, all_text)

        ev = self._evaluate(item, strong_matched, medium_matched, weak_matched, all_text)
        score_int = ev["score"]
        decision = ev["decision"]
        level = ev["level"]
        cat_details = ev["cat_details"]

        # 分类与元数据（合并所有匹配关键词）
        all_matched = {}
        all_matched.update(strong_matched)
        all_matched.update(medium_matched)
        all_matched.update(weak_matched)

        # 分类复用评分阶段的 cat_details（按梯度加权），不再数命中词个数
        category = self._classify(all_matched, cat_details)
        content_type = self._infer_content_type(all_matched, all_text)

        # 读者画像：主题/深度/权威/商业噪声 → 最终相关性分
        rel = self._apply_relevance(item, ev, category, content_type, all_text)
        score_int = rel["score"]
        decision = rel["decision"]
        level = rel["level"]

        # 判定理由
        reason_parts = []
        if strong_matched:
            reason_parts.append(f"命中{len(strong_matched)}个强特征词")
        if medium_matched:
            reason_parts.append(f"命中{len(medium_matched)}个中特征词")
        if "pairing_rules" in self.config and cat_details:
            tiers_used = sorted({d["tier"] for d in cat_details.values()})
            reason_parts.append(f"梯度: {', '.join(tiers_used)}")
        if ev["has_negative"]:
            reason_parts.append("负向过滤规则命中")
        if ev["gate_note"]:
            reason_parts.append(ev["gate_note"])
        reason_parts.append(f"关键词分{ev['raw_score']:g}→相关性{score_int}")
        reason_parts.append(rel["selection_reason"])

        return {
            "score": score_int,
            "raw_score": rel["raw_score"],
            "keyword_score": ev["raw_score"],
            "relevance_score": rel["relevance_score"],
            "level": level,
            "decision": decision,
            "category": category,
            "content_type": content_type,
            "topic_fit": rel["topic_fit"],
            "depth_score": rel["depth_score"],
            "commercial_score": rel["commercial_score"],
            "authority_tier": rel["authority_tier"],
            "authority_multiplier": rel["authority_multiplier"],
            "series_hit": rel["series_hit"],
            "selection_reason": rel["selection_reason"],
            "score_breakdown": rel["score_breakdown"],
            "depth_hits": rel["depth_hits"],
            "commercial_hits": rel["commercial_hits"],
            "matched": {
                "strong": sorted(strong_matched.keys()),
                "medium": sorted(medium_matched.keys()),
                "weak": sorted(weak_matched.keys()),
            },
            # 分类加权分明细（分类器输入，便于回归与排查）
            "cat_details": cat_details,
            "cat_details": cat_details,
            "reason": "，".join(reason_parts),
        }

    # ── 阶段1 快速预筛 ──

    def quick_score(self, item: dict) -> dict:
        """阶段1 快速预评分：只匹配 title + lead，**其余口径与阶段2 完全一致**。

        与 score() 共用 _collect_matches / _evaluate，因此两阶段的分值可直接
        比较，"stage1_drop_below" 阈值才真正有意义。此前阶段1 用另一套算法
        （无梯度、跨段重复累加），同一篇内容可能出现阶段1 得 22 分、阶段2 得
        0 分的情况。
        """
        title = item.get("title") or ""
        summary = item.get("summary") or ""
        lead_text = summary[:self.lead_max] if summary else ""
        segments = {"title": title, "lead": lead_text}

        strong_matched, medium_matched, weak_matched = self._collect_matches(segments)
        all_text = f"{title} {lead_text}"
        strong_matched = self._filter_ambiguity(strong_matched, all_text)
        medium_matched = self._filter_ambiguity(medium_matched, all_text)
        weak_matched = self._filter_ambiguity(weak_matched, all_text)

        ev = self._evaluate(item, strong_matched, medium_matched, weak_matched, all_text)
        score_int = ev["score"]

        drop_threshold = self.thresholds.get("stage1_drop_below", 30)
        drop = score_int < drop_threshold

        # 技术强信号/高权威源的“低关键词密度”内容不在阶段1误杀
        tier = self._source_tier(item)
        depth, _ = self._depth_score(item, all_text)
        commercial, _ = self._commercial_score(item, all_text, "", depth)
        if drop and tier in ("S", "A") and depth >= 30:
            drop = False
        if commercial >= 60:
            drop = True

        reason = ""
        if drop:
            reason = f"快速预筛得分{score_int}（<{drop_threshold}），提前丢弃"
        elif ev["has_negative"]:
            reason = f"快速预筛得分{score_int}，命中负向规则但保留待完整评估"
        elif score_int < drop_threshold:
            reason = (f"关键词分{score_int} 低于阈值，但{tier}级源且深度信号{depth}，"
                      f"保留待完整评估")

        return {
            "score": score_int,
            "raw_score": ev["raw_score"],
            "drop": drop,
            "reason": reason,
            "matched": {
                "strong": sorted(strong_matched.keys()),
                "medium": sorted(medium_matched.keys()),
                "weak": sorted(weak_matched.keys()),
            },
        }
