# 架构精简阶段 0：安全网与阶段 1 准入条件

> 日期：2026-12-10
> 状态：阶段 0 的冻结与工具已完成；O1 已通过运行审计降级为“历史差异待复核”，
> 当前代码链路自洽，阶段 1 按重放基线启动。阶段 0 未改生产代码、未改生产数据。

## 1. 一句话结论

阶段 0 已经能回答“重构前后结果是否一样”：评分有 golden、分类有 50 条冻结样本、
报告有内容级 manifest、整次运行有可重放快照，`pipeline_run.json` 也新增了运行审计。
线上 2026-12-10 报告与重放曾差 3 条看雪条目；隔离全量运行审计显示当前代码
“读入 → 入选 → 滚动 → 报告”链路自洽，历史差异无法从最终文件复现。阶段 1 因此
按可重复的重放基线启动，生产首跑再用审计字段复核。

## 2. 交付物

| 文件 | 作用 | 是否入库 |
|---|---|---|
| `tests/fixtures/classification_50.json` | 50 条人工标注分类样本，含评分所需字段与 `golden_expected` | 是（约 429KB） |
| `tests/fixtures/prod_2026-12-10_manifest.json` | 线上已发布报告的内容级快照（120 上屏 / 22 待复核 / 142 单篇） | 是（约 182KB） |
| `tests/fixtures/replay_2026-12-10_manifest.json` | 用冻结输入 + 当前代码重放得到的基线（阶段 1 逐项门禁用） | 是（约 182KB） |
| `tests/fixtures/summary_75.json.gz` | 75 条摘要冻结样本，保留完整源文本与期望摘要/来源标记 | 是（约 207KB） |
| `Output/架构精简分析/fixtures/run_2026-12-10/` | 完整运行快照：raw / classified / translated / rolling / 台账 / 翻译缓存 / 配置 / 两份 manifest | 否（本机，约 7.4MB） |
| `scripts/report_diff.py` | 报告 manifest 的生成与逐项对比 | 是 |
| `scripts/freeze_snapshot.py` | 冻结一次真实运行的输入与期望输出 | 是 |
| `scripts/replay_report.py` | 从快照确定性重放第 9/10 步并可直接对比 | 是 |
| `tests/test_report_diff.py` | 对比工具的 10 个单元测试 | 是 |
| `tests/test_fetcher_schedule.py` | 观察名单（weekly）到期判定 5 项 | 是 |
| `tests/test_config_sources_form.py` | 后台信源表单保存保留扩展字段 | 是 |
| `tests/test_api_server.py` | 公网 API 只放收藏/标注、配置后台仍可用 | 是 |
| `tests/test_config_cli.py` | 本机配置 CLI 改字段不丢扩展内容 | 是 |
| `tests/test_feed_cache.py` | feed cache gzip 往返、旧明文兼容与批量迁移 | 是 |
| `tests/test_safe_get_timeout.py` | DNS 解析与整体请求硬超时（不可达域名不再阻塞数十秒） | 是 |
| `tests/test_fulltext_extract.py` | 正文文本与 HTML 共用一次解析的契约 | 是 |
| `scripts/classification_regression.py` | 改为默认读冻结样本、缺样本即失败、阈值 88% | 是（修改） |
| `scripts/summary_regression.py` | 逐条比对摘要文本与 `ai_summary_kind`，不一致即失败 | 是 |

## 3. 已建立的基线

### 3.1 评分 golden

- 仓库 HEAD 的 `scoring_golden_expected.json` 在隔离目录运行
  `scripts/scoring_golden_test.py`：**通过**。
- 线上同文件仍是旧快照，直接跑会失败 14 条；这是“文件版本不一致”，不是代码回归。
- 阶段 2 部署前必须把 HEAD 版本覆盖到线上，并重新跑一次 golden。

### 3.2 分类回归

- 冻结样本 50/50 全部命中，不再出现“只匹配 2 条也算准确率”的假性 PASS。
- 当前结果：**44/50 = 88.0%**，达到默认阈值 88%。
- 分布：① 13/13、② 18/19、③ 8/8、④ 1/3、⑤ 0/2、⑥ 3/4、⑦ 1/2。
- 6 条判错已由脚本逐条打印，作为后续调分类器的固定对照。

### 3.3 摘要回归

- 75 条生产样本逐条比对 `ai_summary` 与 `ai_summary_kind`：**75/75 一致**。
- fixture 保留完整源文本（不截断）；截断到 4000/12000 字时只有 63/75 一致，
  说明摘要窗口对输入长度敏感，样本不能压缩正文。
- 用途：阶段 1 剥离 LLM 预留分支前建立基线，之后任何摘要逻辑改动都必须保持
  75/75；若确实要改摘要，需先人工确认差异并更新 fixture，不能直接放宽比较。

### 3.4 线上报告与重放

| 指标 | 线上 2026-12-10 | 当前代码重放 |
|---|---|---|
| 上屏 | 120 | 120 |
| 待复核 | 22 | 22 |
| 单篇 JSON | 142 | 142 |
| HTML 字节 | 420,411 | 422,677 |
| 条目字段差异 | — | 0 处 |
| 正文 HTML 差异 | — | 1 条（仅图片标签，文字一致） |
| 上屏集合差异 | — | 3 条 |

## 4. O1：线上报告与“用最终输入重放”差 3 条

两边恰好互换 3 条同源（看雪论坛 AI 安全）条目：

| 线上有、重放没有 | 分数 | 线上有、重放没有 | 分数 |
|---|---:|---|---:|
| `6b5a0412a198a60c` PANAME 隐私评估库 | 140.3 | `abdab0235a88c509` Consul 后量子 TLS | 139.2 |
| `b772bc4f0953f7d6` 禁止 Claude 做密码分析 | 136.3 | | |

| 重放有、线上没有 | 分数 |
|---|---:|
| `35d3d1f8b551bc4c` AI 全栈安全 Agent 平台 v4.8（七） | 388.2 |
| `b936e6e2ed84a161` 用 AI 安全平台做大模型红队测试 | 270.0 |
| `13b4cf14abe5f4d8` 用 AI 大模型搭全栈安全作战平台 | 257.6 |

已确认的事实：

1. 线上 `translated_items.json` 与快照逐字节相同（SHA256 一致），其中**包含**这 3 条
   高分条目，且 `filter_decision=accepted`。
2. 当前代码 + 这份输入调用 `select_display_items()`，会稳定选中这 3 条高分条目。
3. 线上 `rolling_items.json` 里没有这 3 条，说明线上报告生成时它们没有进入当天的
   `json_today`；不是后面排版阶段被删。
4. 线上报告生成时间 08:06，`translated_items.json` 写入时间 08:02，代码与配置自
   11 月起未变。

最可能的解释是：线上报告实际消费的是**另一个时刻的输入快照**（例如两次运行重叠，
或报告先读到旧文件、随后翻译步骤又写入了新文件），而不是最终落盘的这份
`translated_items.json`。目前缺少“本次运行到底读了哪份输入”的审计字段，无法仅凭
现有产物证明是哪一种。

**影响**：`prod_2026-12-10_manifest.json` 不能直接作为阶段 1 的逐项门禁；否则任何
重构都会被这 3 条历史差异判为失败。阶段 1 先用 `replay_2026-12-10_manifest.json`
作为“当前代码在冻结输入上的行为基线”，它可重复、可解释。

**2026-12-10 11:08 隔离全量运行审计结果**（已加 `pipeline_run.json` 的 `audit` 段）：

| 审计项 | 结果 |
|---|---|
| `input_changed_during_report` | `[]`（报告期间输入没有被改写） |
| 报告收录但不在 translated/rolling | `[]` |
| 报告待复核但不在 translated 待复核 | `[]` |
| translated 收录但未上屏/未进滚动 | 10 条（单源/总量配额淘汰，正常） |
| translated / report / rolling | 90 / 120+21 / 238 |
| 审计告警 | `[]` |

结论：当前代码在这份隔离输入上“读入 → 入选 → 滚动 → 报告”链路自洽；历史 3 条差异
无法从最终落盘文件复现，最可能是当时报告消费了另一个时刻的输入快照（例如运行重叠）。
O1 从“阻塞项”降为“下一次生产运行复核项”：生产首跑后检查
`audit.input_changed_during_report` 与 `audit.selection.checks`，异常即暂停阶段 1。

## 5. 阶段 1 准入条件

| 编号 | 条件 | 当前状态 |
|---|---|---|
| G0-1 | `scoring_golden_test.py` 通过 | 通过（HEAD） |
| G0-2 | 分类回归 50/50 覆盖且 ≥88% | 通过（44/50） |
| G0-3 | 重放与 `replay_2026-12-10_manifest.json` 无条目差异 | 通过（连续重放两次一致；仅 `meta.updated` 告警） |
| G0-4 | `python -m unittest tests.test_report_diff tests.test_fetcher_schedule tests.test_config_sources_form tests.test_api_server tests.test_config_cli tests.test_feed_cache tests.test_safe_get_timeout tests.test_fulltext_extract -v` 全绿 | 通过（26 项；本地缺 httpx/bs4 时部分自动跳过，远端 venv 全跑） |
| G0-5 | 线上 manifest 与重放的 3 条差异已解释/关闭（O1） | 有条件通过：审计链路自洽；历史差异无法复现，生产首跑复核 |
| G0-6 | 阶段 0 未写生产代码/数据 | 通过（生产只读快照；重放在隔离目录） |
| G0-7 | 摘要回归 75/75 一致 | 通过（阶段 1 剥离 LLM 分支前建立） |

结论：**G0-1~G0-7 已满足（G0-5 为有条件通过）。阶段 1 可以启动**，但每次改动
必须用 `replay_2026-12-10_manifest.json` 做逐项对比；下一次生产运行后先看审计字段，
若出现输入改写或报告条目无法追溯到 translated/rolling，立即暂停并回到 O1。

## 6. 怎么用

### 6.1 分类回归

```powershell
python scripts/classification_regression.py
```

### 6.2 摘要回归

```powershell
python scripts/summary_regression.py
```

逐条打印差异并以非零退出码失败；样本缺失或条数不足即失败。改摘要清洗、窗口、
长度分档、来源标记时必跑。

### 6.3 生成/对比报告 manifest

```powershell
python scripts/report_diff.py write --reports reports --out after.json
python scripts/report_diff.py compare `
  --old tests/fixtures/replay_2026-12-10_manifest.json `
  --new after.json
```

- 默认只比较“去掉图片标签后的正文文字”，图片下载成败只告警。
- 阶段 1 的逐项门禁使用 `tests/fixtures/replay_2026-12-10_manifest.json`；
  第二次重放与它对比结果为 PASS，仅 `meta.updated` 时间不同。
- 需要连图片标签一起卡死时加 `--strict-images`。
- 产物族数量/字节变化默认告警；加 `--strict-artifacts` 才算失败。
- 只改模板、确认文字不变时可用 `--allow-html-text-change`。

### 6.4 从完整快照确定性重放

在隔离的项目副本里：

```bash
python scripts/replay_report.py \
  --snapshot <snapshot目录> \
  --manifest-out /tmp/replay_manifest.json \
  --compare-to tests/fixtures/replay_2026-12-10_manifest.json
```

前置：把生产 `reports/assets` 硬链接/复制到隔离副本的 `reports/assets`，图片会复用，
不会重新下载；没有资产时正文图片会保留外链，只影响图片标签，不影响文字对比。

### 6.5 运行审计（关闭 O1 用）

每次运行现在会在 `data/pipeline_run.json` 多写一个 `audit` 段，不改报告输出：

- `run_id`：本次运行唯一标识。
- `start_inputs` / `before_report` / `after_report`：raw、classified、translated、
  rolling、台账与三份配置的字节数、SHA256、修改时间。
- `input_changed_during_report`：第 9 步期间除滚动库外，是否有输入文件被改写。
- `selection`：translated 的收录/待复核 ID、报告实际收录/待复核 ID、滚动库 ID，
  以及三个一致性检查：
  - 报告收录但不在 translated/rolling 里的 ID；
  - 报告待复核但不在 translated 待复核里的 ID；
  - translated 收录但既没上屏也没进滚动库的数量（配额淘汰，正常可非 0）。
- `outputs`：单份报告 HTML 与 `data_<edition>_manifest.json` 的哈希、字节数；单篇 JSON 数量按 manifest 的 `ed` 汇总，不再统计已停写的分类/review/all 数据族。

判读方法：`input_changed_during_report` 为空、且第一个检查为空，说明这次报告
“读到的输入”和“最终落盘的输入”一致，报告可追溯。下一次生产运行即可用这组
字段确认 O1 是否还会出现。

## 7. 边界与已知限制

- manifest 锁的是**内容与数据结构**，不是像素级视觉。纯 CSS/布局调整需要人工看页面；
  可用 `--allow-html-text-change` 放行文字不变的情况。
- 图片本地化受网络影响：默认只告警。阶段 1 若改图片链路，再开 `--strict-images`。
- 完整快照约 7.4MB，放在 `Output/` 不入库；小而关键的分类样本与两份 manifest 入库。
- 线上 `scoring_golden_expected.json` 仍是旧版；阶段 2 部署时必须覆盖，否则线上
  golden 会继续误报。
