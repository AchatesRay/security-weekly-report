# AI 增强段运维手册

> 2026-12-16 起支持可选的 AI 增强段；2026-12-17 取消影子模式，开启后按分级规则直接生效；
> 2026-12-22 今日要点升级为 3 篇精选 + 10 条事件，并支持 `ai.task_models` 分任务模型路由；
> 2026-12-23 新增模型清单 `ai.models`：后台可添加多个模型，每模型可单独配置协议/API 地址/Key（缺省回退全局）。
> 本文只讲“怎么开、怎么盯、怎么回退”，设计与取舍见 `AGENTS.md` §5 和 `README.md`「AI 增强段」。

## 1 它在管道里的位置

```
第 6 步 评分分类
   ↓
AI 增强段（不编号，失败不中止）
   1. 同事件去重
   2. 灰区二审
   3. 分类复核
   4. 正文质检
   5. 写回 classified_items.json
   ↓
第 7 步 摘要（抽取式 + 可选 AI 重写）
   ↓
第 8 步 翻译（本期不接 AI）
   ↓
第 9 步 渲染（可选 AI 今日要点）
```

AI 只读写自己的字段；评分、收录阈值、分类正本、抓取/解析/渲染都不改。任何一项超时、限流、JSON 非法、预算耗尽，都回退规则结果并继续出报。

## 2 第一次启用

1. 打开后台 **「🔑 接口与密钥」** 页，在「AI（全局默认）」分组填写
   **默认 API 地址**与 **API Key**，点「保存接口与密钥」。密钥写入
   `config/secrets.json`，页面只显示是否已配置，不回显明文；保存后下一次运行生效，
   无需重启后台。

   也兼容项目根 `.env` 的 `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL`，或
   `config/secrets.json` 的 `deepseek.api_key`。**不要写进 `config/settings.json`**，
   后台保存时会按白名单丢弃。后台保存的密钥与 API 地址优先于 `.env` 同名变量。

   需要接入其他模型时，打开「AI 辅助」页的「🧩 模型列表」：添加模型名（如
   `deepseek-reasoner` / `qwen-plus`），按需选择接口类型（`deepseek` 原生 /
   `openai` 兼容）、填独立 API 地址与 Key（留空则回退上面的全局配置），保存即可。
   模型专属 Key 存在 `config/secrets.json` 的 `ai_model_keys`，同样不回显；
   清除后自动回退全局密钥。

2. 后台「AI 辅助」页把总开关设为「启用」，六项任务保持默认「生效」，点保存。
   等价于 `config/settings.json`：

   ```json
   "ai": {
     "enabled": true,
     "daily_budget_yuan": 3.0,
     "tasks": {"summary": "on", "digest": "on", "review": "on",
               "category": "on", "quality": "on", "dedup": "on"}
   }
   ```

3. 跑一次 `python app.py --run --skip-fetch`，确认日志出现 `[AI] 增强段完成` 与 `[AI-LEDGER]`。
4. 在「AI 辅助」页看运行报告：六项任务的候选/调用/采纳/失败、实际模型与花费；待复核条目的 AI 审核建议在报告页直接查看并可「采纳/忽略」，聚合趋势看后台「标注洞察」页。
5. 某项不达标就单项切回 `off`；不要用全局开关掩盖单项问题。

## 3 六项任务与生效规则

| 任务 | 默认 | 生效行为 |
|---|---|---|
| `summary` 摘要重写 | on | 只改当天新增 + 待复核的 `ai_summary`，保留 `ai_summary_extractive`；**不设字数上限**，超长不再回退 |
| `digest` 日报综述 | on | 写 `digest_<edition>.json`，报告显示「AI 今日要点」v2：3 篇精选解读（不同信源/主题，可「换一篇」）+ 10 条事件（带 1–4 条引用），兼容旧 `bullets` 返回 `version:1` |
| `review` 灰区二审 | on | 写 `ai_review`；**仍不改收录结论** |
| `category` 分类复核 | on | 写 `ai_category`；置信度 ≥ `category_min_confidence`（默认 0.75）才改 `category`，原值存 `category_before_ai`；不会把条目移入报告隐藏分类（如 ⑦） |
| `quality` 正文质检 | on | 写 `content_quality`；**不自动删正文** |
| `dedup` 同事件去重 | on | 置信度 ≥ `dedup_auto_merge`（默认 0.9）才合并，保留 `merged_items`/`merged_into` |

任务只有 `off` / `on` 两态；`ai.enabled=false` 时六项都不调用。旧配置里的 `shadow` 会被自动当作 `on`，历史 `ai_summary_shadow` 字段不再新写，但旧数据仍可读。

**模型清单与分任务路由**：`ai.models` 维护可用模型清单（每项 `{name, label?, provider?, base_url?}`）；`ai.task_models` 按任务覆盖模型名（键为六任务之一，值为模型名；空值/缺省回退全局 `ai.model`）。任务选中的模型按清单解析协议/地址/密钥，未配置项逐项回退全局 `ai.provider` / `ai.base_url` / 全局密钥；模型不在清单中时也回退全局接口。模型名（自定义路由时附协议/地址）进入请求体与缓存键，切模型或换端点自动不复用旧结果；运行账本逐任务记录实际 `model`。

接口类型说明：`deepseek` 在请求体带 `thinking: {"type": "disabled"}`；`openai` 指通用 OpenAI 兼容协议，不发送 DeepSeek 专有字段。

**摘要与质检口径（2026-12-18）**

- 摘要只校验完整句、套话/URL、证据句与数字事实，**不做长度限制**；
  数字校验把英文日期、货币单位、英文数词与中文写法等价对待
  （`December 16` ↔ `12月16日`、`$58 million` ↔ `5800万`、`Seventy-three percent` ↔ `73%`），
  原文中确实不存在的数字仍会拒绝。
- 正文质检 `score` 方向统一为 **100 = 干净完整、0 = 基本不可用**；输入因 8000 字上限被截断时传
  `article_truncated=true`，不把输入截断算作正文 `truncated`；质检固定 `temperature=0`，同一篇正文分数应可复现。

## 4 数据边界

公开报告目录 `reports/` 只允许出现：

- `ai_summary`
- `ai_summary_kind`（`ai_rewrite` / `extractive` / `fallback`）
- `digest`

以下字段只写 `data/classified_items.json` 与后台状态，**不得进入 `reports/`**：

- `ai_category`
- `content_quality`
- `dedup_ai`
- `ai_summary_shadow`（历史字段，仅旧数据可读，不再新写）

`ai_review` 是唯一例外：仅 `filter_decision == "review"` 的条目，报告页可展示精简的
`verdict` / `reason` / `confidence`，并必须标明「AI 审核建议 · 仅供参考」；完整
`evidence` / `risk` 仍只留在 `classified_items.json` 与后台。

登录用户可在建议块旁点「采纳建议 / 忽略建议」，前端 `POST /api/ai_feedback`
（`item_id` / `edition` / `action` / `ai_verdict` / `source=report`），服务端只追加写
`data/state/ai_feedback.jsonl`；页面用 `GET /api/ai_feedback` 回显最近一次选择。
未登录或接口不可用时按钮不显示，报告其余内容照常可读。

分类复核在置信度 ≥ `category_min_confidence` 时会改 `category` 本身（报告字段），原值保留在 `category_before_ai`；`ai_category` 作为证据仍只进 `classified_items.json` 与后台。

发给模型的内容只有：标题、摘要/净化正文、候选分类、来源名。**不送 URL、评分、阈值、密钥、原始 HTML**。

## 5 费用与缓存

- 定价口径：DeepSeek 2026-12-14 版，空闲时段、缓存未命中、乘 1.15 余量。**所有模型共用这套保守估算**（`budget.cost_yuan()` 不按模型区分）；若给某任务配了更贵模型，请自行调低 `daily_budget_yuan`。
- 六项全开预计 **¥0.65/天**；`daily_budget_yuan` 是硬上限（默认 ¥3）。
- 调用前 `reserve()` 预占预估费用，调用后 `settle()` 按实际 token 结算；并发调用不会一起越过上限。
- 达到 80% 后台标黄；100% 自动停剩余 AI 任务，管道继续。
- 缓存键 = 任务 + 提示词版本 + 模型（自定义协议/地址时附加路由）+ 输入哈希；默认 30 天。`--skip-fetch` 重跑通常 0 成本。
- 后台「AI 辅助 → ✍️ 任务提示词」可分别编辑六段系统提示词；保存或回滚只提升该任务版本（`2026-12-22.1+summary.3` 这种格式），缓存键自动变化，无需手动清缓存。覆盖值存 `data/state/ai_prompts.json`，代码默认值仍在 `pipeline/ai/prompts.py`。
- digest 提示词升至 v2 后，后台里不含 `picks`/`events` 字样的旧自定义 digest 提示词会被视为过期并自动回退代码默认版，避免切 v2 后整块综述失败。
- 用量落 `data/state/ai_usage.json`，审计落 `data/state/ai_audit.jsonl`。

## 6 每天看什么

后台「AI 辅助」：

1. 总开关与六项任务开关是否符合预期；
2. 今日调用数、费用、剩余预算；
3. 六项任务上次的调用/生效/失败数；
4. 最近错误（鉴权、429、JSON 解析失败、预算耗尽）。

「AI 辅助」页的「📊 运行报告」是以上四项的汇总视图：

- 本次运行：六项任务各自的候选 → 调用 → 采纳（含分类改动数）→ 回退，附带实际模型、花费、提示词版本与状态；
- 近 7 次：完成时间、结果、采纳数、失败数、花费；
- 异常与提示：预算耗尽、AI 总开关关闭、缺密钥、任务写回失败等；
- 数据源：`data/state/ai_run_latest.json`（最近一次）与 `data/state/ai_runs.jsonl`（最近 90 次）；
- 进行中的轮次读 `ai_run_current.json`，管道结束后自动删除。
- 账本只存计数、费用、模型名、错误摘要与提示词版本，不含正文与密钥。

标注与 AI 反馈的分布/趋势/花费汇总看后台「📊 标注洞察」页（`GET /api/config/insights`，只读、不创建文件、不改配置）。

报告页的待复核条目顶部会显示精简建议（公开，带免责标识）：

- 「建议丢弃」排在前面，优先人工确认是否误杀；
- 分类不一致的条目看 `reason`；
- 正文质检低于 70 分的进抽查队列；
- 去重建议看 `same_event` 与置信度；只有 ≥0.9 才会合并，合并后可按代表条目恢复。

登录用户可在建议块旁点「采纳 / 忽略」，反馈写入 `data/state/ai_feedback.jsonl`；
后台不再单独保留「效果对比」与「待复核」页，完整 `evidence` / `risk` 仍写
`classified_items.json`，需要排查时直接查文件与 AI 运行账本。

## 7 回退

按影响面从小到大：

1. 单项任务切 `off`（后台或 `settings.json`）。
2. `ai.enabled=false`，AI 不产生任何调用；报告回到纯规则结果。
3. 代码回退：AI 模块是新增目录，`orchestrator`、`llm_processor`、`report_generator` 的接入点都有 try/except，回退时不会留下半截数据。

AI 关闭后，报告内容必须与改造前一致：同一份 `classified_items.json` 跑 `llm_processor.process()`，`ai_summary`/`ai_summary_kind` 应逐条一致；模板在 `digest=None` 时不显示今日要点。

## 8 回归命令

```powershell
python -m unittest tests.test_ai_infra tests.test_ai_backend tests.test_credentials tests.test_ai_prompts tests.test_ai_compare tests.test_insights -v
python -m unittest tests.test_report_diff tests.test_display_quotas -v
python -m py_compile (git ls-files '*.py')
```

改提示词或模型后，必须重跑冻结样本；任何一项指标不达标，该项切回 `off`，不阻塞其他项。

## 9 已知边界

- AI 摘要仍可能“选错重点”，证据句/数字校验只能降低幻觉，不能归零；上线前需 75 条盲评，事实错误为 0。
- 提示注入已做数据隔离、JSON 输出、无工具权限，但不能保证模型完全不受影响；最坏结果是产生不合格摘要，被结构校验丢弃。
- 摘要只重写当天新增 + 待复核，窗口内旧摘要不重写，新旧风格可能不完全一致。
- 分类在置信度 ≥0.75 时才自动改并保留原值；二审只给建议；质检只记录；去重是唯一会删条目的动作，且需 ≥0.9。
- 今日要点 v2 精选要求不同信源/主题，候选不足时服务端按可用数量降级；旧缓存里的 `version:1` 要点仍可渲染。分任务模型路由不改变预算单价口径，更贵模型的费用可能被低估。
