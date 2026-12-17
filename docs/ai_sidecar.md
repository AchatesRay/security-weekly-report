# AI 增强段运维手册

> 2026-12-16 起，SecurityInfo 支持可选的 AI 增强段。默认关闭；开启后先影子运行，再逐项生效。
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

1. 打开后台 **「🔑 接口与密钥」** 页，在「AI（DeepSeek）」分组填写
   **API 地址**与 **API Key**，点「保存接口与密钥」。密钥写入
   `config/secrets.json`，页面只显示是否已配置，不回显明文；保存后下一次运行生效，
   无需重启后台。

   也兼容项目根 `.env` 的 `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL`，或
   `config/secrets.json` 的 `deepseek.api_key`。**不要写进 `config/settings.json`**，
   后台保存时会按白名单丢弃。后台保存的密钥与 API 地址优先于 `.env` 同名变量。

2. 后台「AI 辅助」页把总开关设为「启用」，保持「全局影子」为开，点保存。
   等价于 `config/settings.json`：

   ```json
   "ai": {
     "enabled": true,
     "shadow_mode": true,
     "daily_budget_yuan": 3.0
   }
   ```

3. 跑一次 `python app.py --run --skip-fetch`，确认日志出现 `[AI] 增强段完成`，且报告内容没有变化。
4. 在「待复核」页查看 AI 意见；在「AI 辅助」页看今日调用数、费用、失败任务。
5. 用冻结样本评估（见 §5），达标后再把 `shadow_mode` 关掉，逐项把任务从 `shadow` 切到 `on`。

## 3 六项任务与模式

| 任务 | 默认 | `shadow` 行为 | `on` 行为 |
|---|---|---|---|
| `summary` 摘要重写 | shadow | 写 `ai_summary_shadow`，报告仍用旧摘要 | 只改当天新增 + 待复核的 `ai_summary`，保留 `ai_summary_extractive` |
| `digest` 日报综述 | shadow | 写 `data/state/ai/digest_shadow_<edition>.json`，报告不显示 | 写 `digest_<edition>.json`，报告显示「AI 今日要点」 |
| `review` 灰区二审 | shadow | 写 `ai_review`（含 mode=shadow） | 写 `ai_review`；**仍不改收录结论** |
| `category` 分类复核 | shadow | 写 `ai_category` | 写 `ai_category`；**仍不改报告分类** |
| `quality` 正文质检 | shadow | 写 `content_quality` | 写 `content_quality`；**仍不自动删正文** |
| `dedup` 同事件去重 | shadow | 写 `dedup_ai`，两条都保留 | 置信度 ≥ `dedup_auto_merge` 才合并，保留 `merged_items`/`merged_into` |

`shadow_mode=true` 时，任何 `on` 都会强制降级为影子。想真正生效，必须同时满足：`ai.enabled=true`、`shadow_mode=false`、该任务 `on`。

## 4 数据边界

公开报告目录 `reports/` 只允许出现：

- `ai_summary`
- `ai_summary_kind`（`ai_rewrite` / `extractive` / `fallback`）
- `digest`

以下字段只写 `data/classified_items.json` 与后台状态，**不得进入 `reports/`**：

- `ai_review`
- `ai_category`
- `content_quality`
- `dedup_ai`
- `ai_summary_shadow`

发给模型的内容只有：标题、摘要/净化正文、候选分类、来源名。**不送 URL、评分、阈值、密钥、原始 HTML**。

## 5 费用与缓存

- 定价口径：DeepSeek 2026-12-14 版，空闲时段、缓存未命中、乘 1.15 余量。
- 六项全开预计 **¥0.65/天**；`daily_budget_yuan` 是硬上限（默认 ¥3）。
- 调用前 `reserve()` 预占预估费用，调用后 `settle()` 按实际 token 结算；并发调用不会一起越过上限。
- 达到 80% 后台标黄；100% 自动停剩余 AI 任务，管道继续。
- 缓存键 = 任务 + 提示词版本 + 模型 + 输入哈希；默认 30 天。`--skip-fetch` 重跑通常 0 成本。
- 用量落 `data/state/ai_usage.json`，审计落 `data/state/ai_audit.jsonl`。

## 6 每天看什么

后台「AI 辅助」：

1. 总开关/影子状态是否符合预期；
2. 今日调用数、费用、剩余预算；
3. 六项任务上次的调用/生效/失败数；
4. 最近错误（鉴权、429、JSON 解析失败、预算耗尽）。

后台「🧪 效果对比」：

- 左规则摘要、右 AI 摘要并排看，附证据句与正文片段；影子期看 `ai_summary_shadow`，生效后看 `ai_summary`；
- 逐条选「AI 更好 / 规则更好 / 差不多 / 有事实错误」，写入 `data/state/ai_feedback.jsonl`；
- 顶部统计给出 AI 胜率（AI 更好 ÷ 有明确胜负的条目）与事实错误率（按条目最新一次评价计）；
- 建议影子期积累 30–50 条再决定是否切换 `tasks.summary`，事实错误优先于胜率。

后台「待复核」：

- 「建议丢弃」排在前面，优先人工确认是否误杀；
- 分类不一致的条目看 `reason`；
- 正文质检低于 70 分的进抽查队列；
- 去重建议看 `same_event` 与置信度，`shadow` 期不会删条目。

## 7 回退

按影响面从小到大：

1. 单项任务切 `off`（后台或 `settings.json`）。
2. 全局 `ai.shadow_mode=true`，所有 `on` 立即降级为影子。
3. `ai.enabled=false`，AI 不产生任何调用；报告回到纯规则结果。
4. 代码回退：AI 模块是新增目录，`orchestrator`、`llm_processor`、`report_generator` 的接入点都有 try/except，回退时不会留下半截数据。

AI 关闭后，报告内容必须与改造前一致：同一份 `classified_items.json` 跑 `llm_processor.process()`，`ai_summary`/`ai_summary_kind` 应逐条一致；模板在 `digest=None` 时不显示今日要点。

## 8 回归命令

```powershell
python -m unittest tests.test_ai_infra tests.test_ai_backend tests.test_credentials tests.test_ai_compare -v
python -m unittest tests.test_report_diff tests.test_display_quotas -v
python -m py_compile (git ls-files '*.py')
```

改提示词或模型后，必须重跑冻结样本；任何一项指标不达标，该项留在 `shadow` 或 `off`，不阻塞其他项。

## 9 已知边界

- AI 摘要仍可能“选错重点”，证据句/数字校验只能降低幻觉，不能归零；上线前需 75 条盲评，事实错误为 0。
- 提示注入已做数据隔离、JSON 输出、无工具权限，但不能保证模型完全不受影响；最坏结果是产生不合格摘要，被结构校验丢弃。
- 摘要只重写当天新增 + 待复核，窗口内旧摘要不重写，新旧风格可能不完全一致。
- 分类/质检/二审只给建议，不会自动改收录或分类；去重是唯一例外，且默认先影子两周。
