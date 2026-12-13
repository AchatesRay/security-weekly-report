"""网络安全内容评分引擎：词级加权 + 位置加成 + 分类梯度。"""

import json
import re
from pathlib import Path

import yaml

from ..utils import SCORING_CONFIG_PATH, SETTINGS_PATH, SOURCES_PATH

DEFAULT_ACCEPT_THRESHOLD = 80
DEFAULT_REVIEW_THRESHOLD = 50
DEFAULT_TOPIC_WEIGHTS = {
    "① AI/LLM 安全": 0.5, "② 威胁情报与攻防对抗": 0.75,
    "③ 漏洞态势与供应链安全": 0.9, "④ 政策法规与标准框架": 0.35,
    "⑤ 产业动态与技术趋势": 1.0, "⑥ 数据安全与隐私保护": 0.7,
    "⑦ 产业与商业动态": 0.15, "未分类": 0.3,
}
DEFAULT_AUTHORITY = {"S": 1.20, "A": 1.10, "B": 1.00, "C": 0.85}
DEFAULT_CONTENT_TYPE_WEIGHTS = {
    "研究报告/白皮书": 1.15, "漏洞披露": 1.0, "攻击活动报告": 1.0,
    "工具发布": 0.85, "行业分析": 0.55, "法规/标准发布": 0.85, "综合": 0.9,
}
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
    _GENERIC_CATEGORY = "② 威胁情报与攻防对抗"
    _TITLE_OVERRIDE_RATIO = 0.3
    _BUSINESS_CATEGORY = "⑦ 产业与商业动态"
    _TIER_DEFAULTS = {"tier_a": (1.0, 1.0), "tier_b": (0.6, 0.3),
                      "tier_c": (0.5, 0.2), "tier_d": (0.0, 0.0)}

    def __init__(self, config_path: Path = SCORING_CONFIG_PATH):
        self.config = self._load_config(config_path)
        self.settings = self._load_settings()
        self.profile = self.settings.get("reader_profile", {}) or {}
        self.quality = self.settings.get("quality", {}) or {}
        self.topic_weights = (self.config.get("category_weights")
                              or DEFAULT_TOPIC_WEIGHTS)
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
        meta = {}
        try:
            with open(SOURCES_PATH, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            for src in cfg.get("sources", []):
                if isinstance(src, dict) and src.get("name"):
                    meta[src["name"]] = {"group": src.get("group", ""),
                                         "tier": src.get("tier", "")}
        except Exception:
            pass
        return meta

    def _build_content_caps(self):
        cfg = self.config.get("content_caps") or {}
        self.content_caps_enabled = bool(cfg.get("enabled", False))
        self.content_cap_rules: list[
            tuple[str, float, re.Pattern, re.Pattern | None]] = []
        self.content_keep_rx = None
        keeps = [p for p in (cfg.get("keep_patterns") or [])
                 if isinstance(p, str) and p.strip()]
        if keeps:
            self.content_keep_rx = re.compile("|".join(f"(?:{p})" for p in keeps),
                                              re.I)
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
            expr = ("|".join(f"(?:{p})" for p in patterns) if use_regex
                    else "|".join(re.escape(p) for p in
                                  sorted(patterns, key=len, reverse=True)))
            exclude_rx = None
            excludes = [p for p in (rule.get("exclude_patterns") or [])
                        if isinstance(p, str) and p.strip()]
            if excludes:
                eexpr = ("|".join(f"(?:{p})" for p in excludes) if use_regex
                         else "|".join(re.escape(p) for p in excludes))
                exclude_rx = re.compile(eexpr, re.I)
            self.content_cap_rules.append(
                (name, cap, re.compile(expr, re.I), exclude_rx))

    def _content_cap(self, title: str):
        if not title or not self.content_cap_rules:
            return None, None
        if self.content_keep_rx is not None and self.content_keep_rx.search(title):
            return None, None
        for name, cap, pattern, exclude in self.content_cap_rules:
            if pattern.search(title) and not (
                    exclude is not None and exclude.search(title)):
                return name, cap
        return None, None

    def _build_commercial_patterns(self):
        cfg = self.config.get("commercial_filters", {}) or {}
        self.commercial_weights = cfg.get("weights", {}) or {}
        self.commercial_patterns = {}
        for key, words in cfg.items():
            if key == "weights" or not isinstance(words, list):
                continue
            self.commercial_patterns[key] = [
                w for w in words if isinstance(w, str) and w]
        self.series_patterns = [
            w for w in self.commercial_patterns.pop("series_patterns", []) if w]

    def _load_config(self, path: Path) -> dict:
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def _build_indices(self):
        c = self.config
        self.strong_weight = c["strong"]["weight"]
        self.medium_weight = c["medium"]["weight"]
        self.weak_weight = c["weak"]["weight"]
        self.position_mult = c["position_multipliers"]
        self.thresholds = c["thresholds"]
        self.lead_max = c.get("lead_max_chars", 200)
        self.tail_min = c.get("tail_min_total_chars", 400)
        self.neg = c.get("negative_filters", {})
        self.ambiguity = c.get("ambiguity_rules", {})

        def index(entries):
            kw_list, idx = [], {}
            for entry in entries:
                text = entry["text"]
                kw_list.append(text)
                idx[text.lower()] = {
                    "text": text,
                    "categories": entry.get("categories", []),
                    "content_types": entry.get("content_types", []),
                }
            return kw_list, idx

        self.strong_kw_list, self.strong_index = index(c["strong"]["keywords"])
        self.medium_kw_list, self.medium_index = index(c["medium"]["keywords"])
        self.weak_kw_list, self.weak_index = index(c["weak"]["keywords"])
        self.medium_type_index = {
            e["text"].lower(): e.get("type", "normal")
            for e in c["medium"]["keywords"]}
        self.ambiguity_lookup = {
            kw.lower(): rule for kw, rule in self.ambiguity.items()}
        self.content_types_meta = c.get("content_types", {})
        self._ascii_patterns = {}
        for kw_text in (self.strong_kw_list + self.medium_kw_list
                        + self.weak_kw_list):
            if kw_text and self._is_ascii_only(kw_text):
                self._ascii_patterns[kw_text.lower()] = re.compile(
                    r'\b' + re.escape(kw_text) + r'\b', re.IGNORECASE)

    @staticmethod
    def _is_ascii_only(text: str) -> bool:
        return bool(text) and all(ord(c) < 128 for c in text)

    def _segment_text(self, item: dict) -> dict[str, str]:
        title = item.get("title") or ""
        body_text = item.get("summary") or ""
        for field in ("full_body", "original_summary"):
            val = item.get(field) or ""
            if len(val) > len(body_text):
                body_text = val
        if not body_text.strip():
            return {"title": title, "lead": "", "body": "", "tail": ""}
        if len(body_text) > self.tail_min:
            lead, tail = body_text[:self.lead_max], body_text[-self.lead_max:]
            body = body_text[self.lead_max:-self.lead_max]
        else:
            lead, tail = body_text[:self.lead_max], ""
            body = body_text[self.lead_max:] if len(body_text) > self.lead_max else ""
        return {"title": title, "lead": lead, "body": body, "tail": tail}

    def _check_ambiguity(self, kw: str, text: str) -> bool:
        rule = self.ambiguity_lookup.get(kw.lower())
        if rule is None:
            return True
        text_lower = text.lower()
        if any(p.lower() in text_lower
               for p in rule.get("exclude_patterns", [])):
            return False
        prefixes = rule.get("requires_prefix", [])
        if prefixes and not any(p.lower() in text_lower for p in prefixes):
            return False
        return True

    def _should_score(self, kw_text: str) -> bool:
        rule = self.ambiguity_lookup.get(kw_text.lower())
        return not (rule and rule.get("standalone_score") is False)

    def _kw_matches(self, kw_text: str, text: str,
                    text_lower: str | None = None) -> bool:
        if not kw_text.strip() or not text:
            return False
        kw_lower = kw_text.lower()
        if text_lower is None:
            text_lower = text.lower()
        pattern = self._ascii_patterns.get(kw_lower)
        if pattern:
            return kw_lower in text_lower and bool(pattern.search(text))
        return kw_lower in text_lower

    def _match_word(self, text: str, word: str) -> bool:
        if not text or not word:
            return False
        if self._is_ascii_only(word):
            return bool(re.search(r'\b' + re.escape(word) + r'\b', text, re.I))
        return word.lower() in text.lower()

    def _source_tier(self, item: dict) -> str:
        name = item.get("source_name") or ""
        meta = self.source_meta.get(name, {})
        overrides = ((self.quality.get("source_tiers", {}) or {})
                     .get("overrides", {}) or {})
        if name in overrides:
            return str(overrides[name]).upper()
        tier = (meta.get("tier") or "").upper()
        if tier:
            return tier
        defaults = ((self.quality.get("source_tiers", {}) or {})
                    .get("default_by_group", {}) or {})
        return str(defaults.get(meta.get("group") or "", "B")).upper()

    def _depth_score(self, item: dict, text: str) -> tuple[int, list[str]]:
        score, hits = 0, []
        title, body = item.get("title") or "", text or ""
        for weight, pattern in _DEPTH_COMPILED:
            if pattern.search(body):
                score += weight
                hits.append(pattern.pattern[:24])
        if re.search(r"CVE-\d{4}-\d{4,}|RCE|SSRF|XXE|利用链|漏洞|exploit|vulnerab",
                     title, re.I):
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
        title = item.get("title") or ""
        lead = (item.get("summary") or "")[:400]
        probe = f"{title} {lead}"
        score, hits = 0, []
        for key, words in self.commercial_patterns.items():
            matched = [w for w in words if self._match_word(probe, w)]
            if matched:
                score += float(self.commercial_weights.get(key, 0) or 0)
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
                    + depth_bonus - commercial - series_penalty)
        floor_applied = False
        if tier in ("S", "A") and depth >= 50:
            floored = max(adjusted, 55 + depth * 0.3)
            floor_applied = floored > adjusted
            adjusted = floored

        title = item.get("title") or ""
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

        reason_parts = [f"主题×{topic:g}", f"权威{tier}×{authority:g}",
                        f"深度+{depth / 100.0 * self.depth_bonus_max:.0f}"]
        if commercial:
            reason_parts.append(f"商业-{commercial}")
        if series_penalty:
            reason_parts.append(f"系列-{series_penalty:g}")
        reason_parts.append(f"关键词{keyword_raw:g}→相关性{adjusted:g}")
        return {
            "score": score_int, "raw_score": adjusted,
            "relevance_score": round(min(100.0, adjusted), 1),
            "level": level, "decision": decision,
            "topic_fit": round(topic * 100, 1), "depth_score": depth,
            "commercial_score": commercial, "authority_tier": tier,
            "authority_multiplier": authority, "series_hit": series_hit,
            "selection_reason": "，".join(reason_parts),
            "depth_hits": depth_hits, "commercial_hits": commercial_hits,
            "score_breakdown": {
                "keyword_raw": round(keyword_raw, 1), "authority_tier": tier,
                "authority_multiplier": authority, "topic_weight": topic,
                "content_type_multiplier": ct_mult, "depth_score": depth,
                "depth_bonus": round(depth_bonus, 1),
                "commercial_score": commercial,
                "series_penalty": series_penalty,
                "floor_applied": floor_applied, "launch_cap": launch_cap,
                "content_cap": content_cap, "content_cap_hit": cap_name or "",
                "final_raw_score": adjusted,
                "accept_threshold": accept_threshold,
                "review_threshold": review_threshold,
            },
        }

    def _has_negative_filter(self, text: str) -> bool:
        text_lower = text.lower()
        for key in ("industry_exclusions", "content_type_exclusions"):
            if any(p.lower() in text_lower for p in self.neg.get(key, [])):
                return True
        return False

    def _classify(self, matched_all: dict,
                  cat_details: dict | None = None) -> str:
        scores = {}
        if cat_details:
            for cat, detail in cat_details.items():
                try:
                    val = float((detail or {}).get("score", 0) or 0)
                except (TypeError, ValueError):
                    val = 0.0
                if val > 0:
                    scores[cat] = val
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
        if self._BUSINESS_CATEGORY in title_strong_cats:
            return self._BUSINESS_CATEGORY
        if len(tied) > 1:
            preferred = [c for c in tied if c in title_cats]
            if len(preferred) == 1:
                return preferred[0]
        best = tied[0]
        if best == self._GENERIC_CATEGORY and title_cats:
            alternatives = [(cat, val) for cat, val in scores.items()
                            if cat != best and cat in title_cats
                            and val >= top * self._TITLE_OVERRIDE_RATIO]
            if alternatives:
                return max(alternatives, key=lambda x: (x[1], x[0]))[0]
        return best

    def _title_categories(self, matched_all: dict,
                          strong_only: bool = False) -> set[str]:
        try:
            title_mult = float(self.position_mult.get("title", 2))
        except (TypeError, ValueError):
            title_mult = 2.0
        cats = set()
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

    def _infer_content_type(self, matched_all: dict, text: str) -> str:
        ct_scores = {}
        for info in matched_all.values():
            for ct in info.get("content_types", []):
                ct_scores[ct] = ct_scores.get(ct, 0) + 1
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
                    if re.search(r'\b' + re.escape(p) + r'\b', text,
                                 re.IGNORECASE):
                        score += 1
                elif p.lower() in text_lower:
                    score += 1
            if score > 0:
                ct_scores[ct] = ct_scores.get(ct, 0) + score
        if not ct_scores:
            return "综合"
        return sorted(ct_scores.items(), key=lambda x: (-x[1], x[0]))[0][0]

    def _tier_ratios(self, group: dict) -> tuple[str, float, float]:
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
        return (tier, float(node.get("medium_score_ratio", default_med)),
                float(node.get("weak_score_ratio", default_weak)))

    def _score_with_pairing_rules(self, strong_matched: dict,
                                  medium_matched: dict,
                                  weak_matched: dict) -> tuple[float, dict]:
        cat_groups, global_medium, global_weak = {}, [], []

        def add(cat, bucket, entry):
            cat_groups.setdefault(
                cat, {"strong": [], "medium": [], "weak": []})[bucket].append(entry)

        for kw_text, info in strong_matched.items():
            entry = {"text": kw_text, "mult": info["mult"]}
            for cat in info.get("categories", []):
                add(cat, "strong", entry)
        for kw_text, info in medium_matched.items():
            entry = {"text": kw_text, "mult": info["mult"],
                     "type": self.medium_type_index.get(kw_text.lower(), "normal")}
            cats = info.get("categories", [])
            if cats:
                for cat in cats:
                    add(cat, "medium", entry)
            else:
                global_medium.append(entry)
        for kw_text, info in weak_matched.items():
            entry = {"text": kw_text, "mult": info["mult"]}
            cats = info.get("categories", [])
            if cats:
                for cat in cats:
                    add(cat, "weak", entry)
            else:
                global_weak.append(entry)

        cat_tiers = {cat: self._tier_ratios(group)
                     for cat, group in cat_groups.items()}
        best_ratio = {}

        def note(kind, kw_text, ratio):
            if ratio > best_ratio.get((kind, kw_text), -1):
                best_ratio[(kind, kw_text)] = ratio

        for cat, group in cat_groups.items():
            _tier, med_ratio, weak_ratio = cat_tiers[cat]
            for k in group["strong"]:
                note("strong", k["text"], k["mult"])
            for m in group["medium"]:
                note("medium", m["text"], med_ratio * m["mult"])
            for w in group["weak"]:
                note("weak", w["text"], weak_ratio * w["mult"])

        total = 0.0
        for (kind, kw_text), ratio in best_ratio.items():
            if not self._should_score(kw_text):
                continue
            if kind == "strong":
                total += self.strong_weight * ratio
            elif kind == "medium":
                total += self.medium_weight * ratio
            else:
                total += self.weak_weight * ratio
        for m in global_medium:
            if self._should_score(m["text"]):
                total += self.medium_weight * m["mult"]
        for w in global_weak:
            if self._should_score(w["text"]):
                total += self.weak_weight * w["mult"]

        cat_details = {}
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

    def _collect_matches(self, segments: dict[str, str]):
        strong_matched, medium_matched, weak_matched = {}, {}, {}
        buckets = ((self.strong_kw_list, self.strong_index, strong_matched),
                   (self.medium_kw_list, self.medium_index, medium_matched),
                   (self.weak_kw_list, self.weak_index, weak_matched))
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
        if "pairing_rules" in self.config:
            total, cat_details = self._score_with_pairing_rules(
                strong_matched, medium_matched, weak_matched)
        else:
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

        has_strong = any(self._should_score(k) for k in strong_matched)
        has_negative = self._has_negative_filter(all_text)
        site_demotion = self.neg.get("site_demotion", {})
        source_name = item.get("source_name") or ""
        if (site_demotion.get("enabled")
                and source_name in site_demotion.get("demoted_sites", [])):
            total += site_demotion.get("default_penalty", -20)
        if has_negative and not has_strong:
            total = min(total, self.neg.get("negative_score_cap", 29))
            total = max(total, 10)

        raw_score = round(max(0.0, total), 1)
        total = max(0, min(100, total))
        score_int = round(total)
        accept_threshold = self.thresholds.get(
            "accept_threshold",
            self.thresholds.get("direct_accept", DEFAULT_ACCEPT_THRESHOLD))
        review_threshold = self.thresholds.get(
            "review_threshold", DEFAULT_REVIEW_THRESHOLD)
        if score_int >= accept_threshold:
            decision, level = "accepted", "high"
        elif score_int >= review_threshold:
            decision, level = "review", "medium"
        else:
            decision, level = "filtered", "non-security"

        gate_note = ""
        try:
            min_strong = int(self.thresholds.get("min_strong_for_accept", 0) or 0)
        except (TypeError, ValueError):
            min_strong = 0
        strong_count = len(strong_matched)
        if min_strong > 0 and decision == "accepted" and strong_count < min_strong:
            decision, level = "review", "medium"
            gate_note = (f"仅命中{strong_count}个强特征词"
                         f"（收录需≥{min_strong}个），降为待复核")
        return {
            "score": score_int, "raw_score": raw_score, "level": level,
            "decision": decision, "cat_details": cat_details,
            "has_negative": has_negative, "has_strong": has_strong,
            "gate_note": gate_note,
        }

    def score(self, item: dict) -> dict:
        segments = self._segment_text(item)
        all_text = " ".join(v for v in segments.values() if v)
        strong_matched, medium_matched, weak_matched = self._collect_matches(segments)
        strong_matched = self._filter_ambiguity(strong_matched, all_text)
        medium_matched = self._filter_ambiguity(medium_matched, all_text)
        weak_matched = self._filter_ambiguity(weak_matched, all_text)
        ev = self._evaluate(item, strong_matched, medium_matched,
                            weak_matched, all_text)
        cat_details = ev["cat_details"]
        all_matched = {}
        all_matched.update(strong_matched)
        all_matched.update(medium_matched)
        all_matched.update(weak_matched)
        category = self._classify(all_matched, cat_details)
        content_type = self._infer_content_type(all_matched, all_text)
        rel = self._apply_relevance(item, ev, category, content_type, all_text)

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
        reason_parts.append(f"关键词分{ev['raw_score']:g}→相关性{rel['score']}")
        reason_parts.append(rel["selection_reason"])
        return {
            "score": rel["score"], "raw_score": rel["raw_score"],
            "keyword_score": ev["raw_score"],
            "relevance_score": rel["relevance_score"],
            "level": rel["level"], "decision": rel["decision"],
            "category": category, "content_type": content_type,
            "topic_fit": rel["topic_fit"], "depth_score": rel["depth_score"],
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
            "cat_details": cat_details,
            "reason": "，".join(reason_parts),
        }

    def quick_score(self, item: dict) -> dict:
        title = item.get("title") or ""
        summary = item.get("summary") or ""
        lead_text = summary[:self.lead_max] if summary else ""
        segments = {"title": title, "lead": lead_text}
        strong_matched, medium_matched, weak_matched = self._collect_matches(segments)
        all_text = f"{title} {lead_text}"
        strong_matched = self._filter_ambiguity(strong_matched, all_text)
        medium_matched = self._filter_ambiguity(medium_matched, all_text)
        weak_matched = self._filter_ambiguity(weak_matched, all_text)
        ev = self._evaluate(item, strong_matched, medium_matched,
                            weak_matched, all_text)
        score_int = ev["score"]
        drop_threshold = self.thresholds.get("stage1_drop_below", 30)
        drop = score_int < drop_threshold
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
            "score": score_int, "raw_score": ev["raw_score"], "drop": drop,
            "reason": reason,
            "matched": {
                "strong": sorted(strong_matched.keys()),
                "medium": sorted(medium_matched.keys()),
                "weak": sorted(weak_matched.keys()),
            },
        }
