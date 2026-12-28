# 流水线、AI 增强段与评分机制

> 适用对象：维护采集、评分、摘要与 AI 增强链路的开发者。
> 读完做什么：改代码或调评分/摘要前，先按本文确认步骤边界与回归要求。

## 1 9 步流水线详解

管道由 `pipeline/orchestrator.py` 统一编排，逻辑上分 **3 段 + 2 个硬检查点**：采集与预处理（步骤 1–5）→ 检查点 `collect` → 评分、摘要与翻译（步骤 6–8）→ 检查点 `analyze` → 生成并发布报告（步骤 9）。检查点只校验上游文件存在且 JSON 可读，不改变产物；**任一步骤或检查点失败都会中止整个运行，且不会生成报告**（保留上一版报告），并以非零退出码结束。开跑前会清空全部中间产物，因此不存在“用上一轮旧数据重发报告”的情况。每次运行的阶段、步骤与检查点状态记录在 `data/pipeline_run.json`。步骤 9 会先把本轮收录条目并入滚动库，再按 `report.rolling` 窗口裁剪后渲染。

| # | 模块 | 输入 | 输出 | 职责 | 失败处理 |
|---|------|------|------|------|------|
| 1 | fetcher | 117 个主配置（启用 101 = 46 每日 + 55 每周观察，停用 16 留档） | `raw_items.json` | 并发抓取 RSS/API/Scraper 信源，API 密钥按平台下发，信源健康监测；支持 ETag/Last-Modified/304、同主机限速与 Retry-After、按源覆盖超时；**成功响应 XML 写入 `data/state/feed_cache/`（默认 gzip，旧明文缓存自动兼容迁移），raw_items 只留源级元数据**；304 时复用缓存 | 单信源失败不阻断；连续失败进入指数退避重试 |
| 2 | parser | `raw_items.json` + `data/state/feed_cache/` | `parsed_items.json` | XML→统一 dict，HTML 去标签，时间统一归一到 UTC；解析前经 `feed_xml.parse_feed()` 在**内存**修复裸 `&`/未知实体/控制字符，超 1.5MB 按前 80 个完整条目截断并补根闭合（空结果回退全量，不改写缓存原文）；按信源并行（子进程只拿源名、自读 `feed_cache`，兼容旧版内联 `xml_text`）；正文 HTML 只存原始值，留到报告阶段对最终上屏条目做白名单净化 | 中止 |
| 3 | deduplicator | `parsed_items.json` | `deduped_items.json` | URL 规范化去重（剥追踪参数）+ rapidfuzz 标题相似去重（阈值 75%），过期过滤（>7 天） | 中止 |
| 4 | keyword\_filter (stage1) | `deduped_items.json` | `parsed_items.json` | 标题+前200字快速评分，**<30 分提前丢弃**，减少全文抓取量 | 中止 |
| 5 | fulltext\_extractor | `parsed_items.json` | `parsed_items.json`(原地增强) | 摘要 <300 字**或带截断尾**（省略号/「阅读原文」等）的文章抓取全文（并发 16、单请求硬截止 12s，均可在 `settings.fulltext` 调整；上限 20000 字），**含 SSRF 防护**；新增质量门禁：challenge/JS 壳页判 `challenge_page`，新正文需 ≥200 字且长于旧摘要 1.15 倍才替换（否则 `replace_rejected`）；可选 Wayback 回退（`fulltext.wayback_fallback`，默认关，经 `safe_get`）；正文清洗为**先定位正文容器、再删模板**（删除时跳过正文容器及其祖先；语义容器内若明确正文类名占 60% 以上则取内层，论坛帖子另删广告/编辑备注/附件栏），只在块级标签边界换行以免把句子切碎；看雪 `<mark class="encrypted">` / `elink@` 链接在抽取时按站点算法解码成可点击地址；**文本与结构化 HTML 共用同一棵 DOM**，自研结果明显偏短时用 trafilatura 做**第二意见**（≥300 字、≥自研 1.5 倍才采用）；**同时产出白名单净化后的结构化正文 `content_html`**（供详情页渲染，图片在报告阶段本地化）；随后执行 **5.5 正文指纹去重 + 跨周台账过滤**（SimHash，Hamming≤3，72h 窗） | 中止（单条失败仅记录状态） |
| 6 | keyword\_filter (stage2) | `parsed_items.json` | `classified_items.json` | 完整评分 + 领域分类 + 内容类型。**≥80 收录，50-79 待复核，<50 丢弃** | 中止 |
| 7 | llm\_processor | `classified_items.json` | `enhanced_items.json` | 抽取式摘要：先洗掉网页噪声（导航/署名/分享/日期/聚合壳），再摘取**最值得看的连续一段**，按句边界收尾；长度按分类分档（`summary` 段），结果附来源标记 `ai_summary_kind` | 中止 |
| 8 | translator | `enhanced_items.json` | `translated_items.json` | **仅百度翻译**（旧 `tencent` 配置自动归一为 `baidu`），把**非中文的标题与摘要**翻译为中文；**正文不翻译**（范围见 settings 的 `translate.fields`）；**只翻最终上屏条目**且译文落盘缓存（`data/state/translate_cache.json`），额度用完立即停止并标记 | 中止（无密钥时跳过并记录状态） |
| 9 | report\_generator | `translated_items.json` | `Security_Reports.html` + 报告清单 + 单篇正文 JSON | Jinja2 渲染**单份响应式 HTML**；只为**今天新增/待复核**条目生成单篇 `data_<edition>_item_<item_id>.json`（窗口内旧条目按其 `data_edition` 定位原文件，不重复重写），并写一份轻量 `data_<edition>_manifest.json`（id/标题/分类/来源/决策/正文哈希）；默认停写 all/review/cat 三族；首屏 `_allItems` 只内联标题/80 字预览/来源/分类/分数，评分拆解、命中词、完整摘要与正文由单篇 JSON 在选中时加载；**渲染成功后才写数据文件** | 中止（保留上一版报告） |

> **跨周发布台账**：第 5 步的指纹去重只处理本轮内容；`data/state/published_ledger.json`
> 记录报告成功生成后的已发布条目，下一周自动过滤同一 URL/同一正文的重复稿。
> 台账是持久状态，不在 `INTERMEDIATE_FILES` 清理名单里；同周重跑不会拦截（否则重跑会清空本周内容）。

## 2 AI 增强段

AI 不是第 10 步：它在第 6 步「评分分类」之后、第 7 步「摘要」之前旁路运行，不参与评分、收录与分类正本；任何一项失败都回退规则结果，日报照常生成。六项能力为摘要重写、日报综述、待复核建议、分类复核、正文质检与同事件去重；代码默认 `ai.enabled=false`，仓库入库的 `config/settings.json` 示例已将 `ai.enabled=true` 且六项任务设为 `on`，生产以远端运行配置为准。

模型清单、按任务选模型、每模型独立协议/地址/密钥、提示词编辑、费用预算与运行账本详见 [AI 增强段运维手册](ai_sidecar.md)。

## 3 评分机制

评分引擎 `scorer.py` 采用「词级加权 + 位置加成 + 分类梯度」模型：

- **三级权重**：强(30分) / 中(15分) / 弱(5分)
- **位置加成**：标题 ×2，前200字 ×1.5，正文 ×1，尾部 ×0.5（同一关键词取最高加成，只计一次）
- **分类梯度（pairing_rules）**：某分类内命中强词则中/弱词按 100% 计入（tier_a）；
  仅有核心中词为 60%/30%（tier_b）；≥2 个普通中词为 50%/20%（tier_c）；
  否则中弱词不计分（tier_d）。**同一关键词被标注到多个分类时只计一次**，
  取其所属分类中最高的梯度系数
- **分类推断**：用评分阶段的 `cat_details`（强词锚点 + 梯度折扣，已排除 `standalone_score: false` 的伞形词）确定主题，**不数命中词个数**；同分时优先标题命中的分类，冠军是 ② 而标题明确指向其他分类时按标题改判（详见 `scorer.py::_classify`）
- **内容类型**：从命中关键词与全文模式推断，实际取值为
  `漏洞披露` / `攻击活动报告` / `工具发布` / `行业分析` / `法规/标准发布` /
  `研究报告/白皮书` / `综合`
- **负向过滤**：命中行业排除词（安全生产、食品安全等传统行业）且无强词时，总分封顶 29
- **读者画像（新增）**：关键词分之上再叠加主题权重、深度分、信源权威度与商业噪声惩罚，
  得到 `relevance_score`，用于收录判定与同一天内的展示次序。详见下节。

#### 读者画像（2026-11-09）

关键词分只能回答「像不像安全内容」，回答不了「值不值得架构师读」。因此在
`relevance_score` 中叠加四个信号：

| 信号 | 作用 | 配置位置 |
|---|---|---|
| 主题权重 | 架构/漏洞优先，产业/商业靠后 | `scoring_keywords.json` 的 `category_weights` |
| 深度分 | CVE/利用链/根因/代码/基准/架构取舍等证据加分 | 代码内置规则 + `quality.depth_bonus_max` |
| 信源权威 | S/A/B/C 四级，官方与一线研究优先 | `settings.json` 的 `quality.source_tiers` |
| 商业噪声 | Gartner/榜单/融资/发布会/产品发布、企业通讯降权或封顶 | `scoring_keywords.json` 的 `commercial_filters` |

最终分数：`关键词分 × 主题权重 × 信源系数 × 内容类型系数 + 深度加分 − 商业惩罚 − 系列惩罚`。

- 伞形大词（`网络安全`、`SOC`、`SIEM`、`SASE`、`XDR` 等）在 `ambiguity_rules` 里标为
  `standalone_score: false`：仍参与分类，但不再单独计分，避免厂商稿靠产品名词堆到收录线。
- 标题以 `Introducing/发布/推出/上线/Marketplace` 开头且深度不足的发布稿，相关性封顶 45，
  不会仅凭产品名词进入收录。
- 报告在每个主题分组内按发布时间倒序（同日按相关性分降序）；顶部筛选条分「范围（收录/收藏/待复核）+ 主题（全部 + 6 类，另有 `未分类` 兜底组）」两行，筛选状态记录在地址 `?v=&c=`（⑦ 商业动态隐藏），正文按单篇 JSON 按需加载（分类 JSON 仅在过渡期作旧页面兜底）。
  当前 `report.rolling.max_per_source=0`、`max_per_series=0`（0 = 不限）；如需限制单信源/同系列展示条数，改 `config/settings.json` 对应项。

#### 两个分数：门槛分与证据强度

- `confidence_score`：**截顶到 100**，用于与阈值比较（语义是"达到门槛"）
- `raw_score`：**不截顶**的原始证据强度，用于选文排序与同一天内的展示次序

> 为什么需要两个：阈值 80 下大量条目截顶后同为 100 分（实测约占收录的 78%），
> 分数无法区分条目之间的强弱；选文与同一天内的次序仍按 `raw_score` 降序，
> 列表整体则按发布时间倒序，并在详情栏于超过满分时额外标注「证据强度」。

#### 阈值（`config/scoring_keywords.json` 的 `thresholds`）

| 键 | 当前值 | 含义 |
|---|---|---|
| `accept_threshold` | 80 | ≥ 此分收录 |
| `review_threshold` | 50 | ≥ 此分为待复核，低于则丢弃 |
| `stage1_drop_below` | 30 | 阶段1 预筛低于此分提前丢弃（不做全文抓取） |
| `min_strong_for_accept` | **0（关闭）** | >0 时要求至少命中 N 个强特征词才可收录 |

> `min_strong_for_accept` 默认关闭。2026-10-08 用真实数据实测取 2 时，会把
> 「Citrix 警告 NetScaler 漏洞正被在野利用」这类只命中 1 个强词的安全要闻一并
> 降级 —— 因为强词表以 AI 话题词为主，`vulnerability`/`exploit`/`ransomware`
> 等经典安全事件词大多在中词层。启用前请用真实数据回归确认不误伤。

#### 内容封顶（`config/scoring_keywords.json` 的 `content_caps`）

命中即封顶的硬规则，用于"分数结构上就不可能被阈值拦住"的稿件类型：

| 键 | 说明 |
|---|---|
| `enabled` | 总开关 |
| `keep_patterns[]` | 豁免白名单，**先于所有规则生效**：命中任一条即不封顶（AI/LLM、Agent、周报资讯、红队/攻防/C2/方法论、政策法规、厂商资质、benchmark 等） |
| `rules[].name` | 规则名（会显示在详情页「入选依据」里） |
| `rules[].cap` | 封顶分。取 51~79 时条目落入「待复核」（仍可见）；低于 50 则直接丢弃，报告里一条都看不到。当前一律 45 |
| `rules[].patterns` | **只匹配标题**的关键词（正文里顺带提一句不算） |
| `rules[].regex` | 可选，默认 `false`。为 `true` 时 `patterns` / `exclude_patterns` 按正则编译，否则按字面量转义 |
| `rules[].exclude_patterns` | 可选。命中任一条即**豁免**本规则（只豁免本条，后续规则继续比对） |

当前共 4 条规则（2026-11-16 按用户选文口径重写），**均封顶 45**——低于复核线 50，
命中即丢弃，既不进主榜也不进「待复核」（用户明确要求“不关注的直接丢弃”）：

| 规则 | 命中条件（标题） |
|---|---|
| 漏洞通告/补丁/复现 | 漏洞、CVE 编号、补丁、修复、零日、RCE、PoC、复现、利用分析、advisory、patch、vulnerability、flaw、exploit、security bulletin |
| 勒索软件事件 | 勒索、ransomware、ransom、LockBit、麒麟、Rhysida、Cerber 等 |
| 恶意软件/钓鱼/挖矿 | 恶意软件、木马、钓鱼、后门、挖矿、病毒、蠕虫、僵尸网络、投毒、malware、phishing、malicious、trojan、botnet、spyware、rootkit、infostealer、crypto-mining 等 |
| 数据泄露/攻击事件 | 泄露、攻击、入侵、遭、瘫痪、事件、breach、leak、hack、compromised、stolen、exfiltrat、incident、DDoS、sabotage、attack 等 |

**白名单 `keep_patterns`（关键）**：用户要留的题材和不想要的题材会共用同一批词——
典型是「AI 只改动 7 个神经元，就能埋下隐藏后门」命中“后门”但属于 AI 安全研究。
因此命中白名单即豁免全部封顶：AI/LLM、Agent、大模型/智能体、提示注入/越狱/神经元、
主流模型名、微调、MCP、编码代理、机器学习/神经网络、周报资讯（周报/一周/牛览/安全419/
盘点/速览）、攻防方法与工具（红队/攻防/C2/武器化/方法论/审计/防御 + 英文 red team、
pentest、threat hunt、detection engineering、hardening、attack surface）、政策法规标准、
厂商资质（获评/证书/榜单）、benchmark/基准。

**英文词必须单独写**：评分（step 6）跑在翻译（step 8）之前，`content_caps` 看到的是
原始英文标题；只写中文词会让英文来稿整类漏网（发布后发现滚动库里残留 10 条英文
“漏洞/恶意软件”稿，因为中文标题是后来才生成的）。改规则时中英文都要补，
`scripts/scoring_golden_test.py` 的样本也包含英文案例。

白名单是“宁可放过”的对冲：少数带 AI 字样的勒索/泄露稿会留在榜上
（如「AI 将改变勒索软件策略」），这是刻意取舍——误杀 AI 安全内容的代价更高。
若要把封顶改成“进了待复核让人工判断”，把 `cap` 提到 51~79 即可，不必改代码。

#### 入选依据（`score_breakdown`）

每条收录/待复核条目都会持久化 `score_breakdown`，详情面板据此展示「入选依据」：
关键词分、主题权重、信源权威系数、技术深度加分、商业噪声扣分、系列稿扣分、
发布稿封顶/内容封顶/权威保底是否生效、最终相关性分与收录线。这样读者不必面对一个
无法解释的 100 分，运营也能快速判断“某条为什么被收录/被降权”。

#### 评分回归（`scripts/scoring_golden_test.py`）

改评分、词表、主题权重前先跑：

```powershell
python scripts/scoring_golden_test.py            # 对比固定样本的决策与顺序
python scripts/scoring_golden_test.py --update   # 仅在人工确认后重写快照
```

样本覆盖 KEV 漏洞、厂商发布稿、奖项稿、融资稿、政策、AI 安全、系列周报等；
断言的是**决策**与**相对顺序**，不要求精确分数。快照里的 `raw_score` 允许
±12 漂移，超过会提示人工检查。

评分关键词配置位于 `config/scoring_keywords.json`；后台不再提供可视化编辑，改完必须跑评分 golden 与分类回归。

#### 分类与报告产物回归

改分类器、报告生成或数据层前先跑：

```powershell
python scripts/classification_regression.py      # 50 条冻结人工标注，44/50=88% 为基线
python scripts/summary_regression.py             # 75 条摘要冻结样本，逐条比对 ai_summary/kind
python -m unittest discover -s tests -v
python scripts/report_diff.py write --reports reports --out after.json
python scripts/report_diff.py compare `
  --old tests/fixtures/replay_2026-12-10_manifest.json `
  --new after.json
```

对比的是上屏/待复核集合、每条标题/分类/来源/分数/摘要/正文文字、页面内嵌数据与
产物族清单；默认忽略图片标签差异（图片受网络影响），产物数量变化只告警。
完整运行快照可用 `scripts/freeze_snapshot.py` 冻结，用 `scripts/replay_report.py`
在隔离目录确定性重放。每次运行还会在 `data/pipeline_run.json` 写 `audit` 段
（运行 ID、输入哈希、报告期间输入是否变化、入选/滚动/待复核 ID 对账）。

---
