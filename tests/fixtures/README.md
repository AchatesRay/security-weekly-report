# 回归 fixtures（阶段 0 安全网）

本目录只放**小而可提交**的冻结样本。完整运行输入（raw/translated/rolling 等）
放在 `Output/架构精简分析/fixtures/run_2026-12-10/`，该目录被 `.gitignore` 忽略，
用于本机重放，不入库。

## 1. `classification_50.json`

- **来源**：2026-11-15 生产管道产物，50 条随机抽样（seed=42），人工标注主题分类。
- **字段**：`item_id`、`title`、`summary`、`full_body`、`original_summary`、
  `source_name`、`language`、`url`、`published_date`、`category`、`content_type`、
  `golden_expected`、`golden_title`（仅保留评分所需字段，约 429KB）。
- **基线**：`scripts/classification_regression.py` 在冻结样本上 **44/50 = 88.0%**。
- **口径**：脚本默认读本文件；样本缺失一条即失败，不允许在残缺样本上算准确率。
  阈值默认 0.88（不得低于冻结基线），调分类器后若准确率下降会直接 FAIL。
- 运行：

  ```powershell
  python scripts/classification_regression.py
  ```

## 2. `prod_2026-12-10_manifest.json` 与 `replay_2026-12-10_manifest.json`

- **来源**：2026-12-10 生产 `reports/` 的页面级 manifest（120 条上屏、22 条待复核、
  142 个单篇 JSON）。
- **内容**：条目 ID 集合、每条标题/分类/来源/URL/日期/分数/收录决策、摘要与正文
  HTML 哈希、页面内嵌数据哈希、可见文本哈希、产物族数量与字节；**不含正文全文**。
- **用途**：重构后重新生成 manifest，与这份对比；用于证明“只删冗余、不改结果”。
- **注意**：`prod_...` 是线上已发布结果；`replay_...` 是用冻结的
  `translated_items + rolling_items` 在当前代码上重放得到的结果。两者目前相差
  3 条看雪条目（详见 `docs/architecture-slimming-phase0.md` 的 O1），因此
  **阶段 1 的逐项门禁用 `replay_...`**，`prod_...` 用于监控线上漂移。
- 运行：

  ```powershell
  python scripts/report_diff.py write --reports reports --out after.json
  python scripts/report_diff.py compare `
    --old tests/fixtures/replay_2026-12-10_manifest.json `
    --new after.json
  ```

  退出码：`0` 无差异，`1` 有差异，`2` 读取/参数错误。产物族数量/字节变化默认只告警，
  加 `--strict-artifacts` 才算失败；模板调整可用 `--allow-html-text-change` 放行
  可见文本变化（仅限确认只改排版时）。

## 3. `summary_75.json.gz`

- **来源**：2026-12-10 生产 `classified_items` 随机抽取 75 条，期望值取自同轮
  `translated_items` 的 `ai_summary` / `ai_summary_kind`（约 207KB，gzip 压缩）。
- **内容**：完整 `summary` / `full_body` / `original_summary`，**不得截断**；
  摘要抽取对源文本长度敏感，截断会改变窗口与结果（曾出现 63/75）。
- **基线**：`scripts/summary_regression.py` 逐条比对 `ai_summary` 与
  `ai_summary_kind`，当前 **75/75 一致**。
- **用途**：剥离 LLM 预留分支、改清洗/窗口/分档逻辑后，证明摘要输出未变。
- 运行：

  ```powershell
  python scripts/summary_regression.py
  ```

## 4. 完整运行快照（本机，不入库）

`Output/架构精简分析/fixtures/run_2026-12-10/`：

| 文件 | 说明 |
|---|---|
| `raw_items.json.gz` | 抓取原始条目（23MB → 4.3MB） |
| `classified_items.json.gz` | 阶段 6 分类结果 |
| `translated_items.json.gz` | 阶段 8 翻译结果 |
| `rolling_items.json.gz` | 14 天滚动库（7.2MB → 1.8MB） |
| `translate_cache.json.gz` | 翻译缓存（保证离线重放不重新计费） |
| `published_ledger.json` | 跨周发布台账 |
| `config/` | 生产配置快照（不含密钥） |
| `report_manifest.json` | 期望输出（与 `prod_2026-12-10_manifest.json` 同口径） |
| `manifest.json` | 所有输入文件的 SHA256、git 版本、报告摘要 |

重新冻结一次运行：

```powershell
python scripts/freeze_snapshot.py --out Output/架构精简分析/fixtures/run_YYYY-MM-DD `
  --include-raw --include-translate-cache
```

离线重放（在 Linux + 项目 venv 的隔离目录里）：

```bash
cp -a <repo> /tmp/phase0_replay && cd /tmp/phase0_replay
mkdir -p data/state reports
cp <snapshot>/config/* config/
gzip -dc <snapshot>/raw_items.json.gz > data/raw_items.json
gzip -dc <snapshot>/rolling_items.json.gz > data/state/rolling_items.json
gzip -dc <snapshot>/translate_cache.json.gz > data/state/translate_cache.json
cp <snapshot>/published_ledger.json data/state/published_ledger.json
python app.py --run --skip-fetch
python scripts/report_diff.py write --reports reports --out /tmp/replay_manifest.json
python scripts/report_diff.py compare --old <snapshot>/report_manifest.json \
  --new /tmp/replay_manifest.json
```
