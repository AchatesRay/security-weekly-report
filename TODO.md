# TODO — SecurityInfo

> 更新时间：2026-12-27
> 当前状态：当前无待办。最近一次生产部署 `8ebc6a2`（2026-12-27，六项 Medium 修复：测试隔离、日报对比度/字号、后台可访问性、配置/流水线文档、清理 TMT 注释；报告同步新模板样式）已上线并经健康检查。

## 待办

当前无待办。

## 交接信息

- **生产版本**：`8ebc6a2`（2026-12-27，已 push 到 GitHub main；本次含 `d0f72aa` / `cb1c972` / `f8bce5b` / `77949cd` / `8ebc6a2`，并包含此前 `85c3092` / `edd7629` / `d5ad350` / `f6ad76c` 等）。部署与回滚细节见 `docs/server_deployment.md`（gitignored）。
- **交付纪律**：任务完成后默认自行验证 → commit → push → 部署服务器，三步结果写进汇报，详见 `AGENTS.md`「本类专属规范（开发类）」与「改完怎么验证」。
- **日常复核**：日更后检查 `data/pipeline_run.json` 的 `audit.input_changed_during_report` 与 `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 为空；AI 异常只应出现在 `audit.ai`，不得阻断报告。
- **当前口径**：AI 六项任务只有 `off`/`on`；AI 摘要不设字数限制；翻译仅保留百度；AI 密钥在后台「AI 设置」页维护（全局 Key + 模型专属 `ai_model_keys`），翻译与可选 API 密钥在「翻译与 API 密钥」页维护，均写 `config/secrets.json`。
- **后台页面名**：信源管理 / 去重策略 / 翻译设置 / 翻译与 API 密钥 / AI 设置 / 标注统计 / 运行与日志。
- **文档入口**：`README.md`（总索引）、`AGENTS.md`（项目规则与决策正本）、`docs/configuration.md`（配置参考）、`docs/pipeline.md`（流水线与评分）、`docs/ai_sidecar.md`（AI 运维）、`docs/annotations.md`（标注与只读统计）、`docs/server_deployment.md`（部署细节）。
- **验证命令**：`python -m unittest discover -s tests -v`（当前 149 项通过）。
