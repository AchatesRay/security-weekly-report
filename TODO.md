# TODO — SecurityInfo

> 更新时间：2026-12-23
> 当前状态：当前无待办。最近一次生产部署 `ab41905`（2026-12-23，sip 借鉴批次：翻译仅百度、分任务模型路由、全文门禁、大 RSS、今日要点 v2、站内搜索、洞察看板、5 个新源）已上线并经健康检查。

## 待办

当前无待办。

## 交接信息

- **生产版本**：`88879bb` + `ab41905`（2026-12-23，已 push 到 GitHub main）。部署与回滚细节见 `docs/server_deployment.md`（gitignored）。
- **交付纪律**：任务完成后默认自行验证 → commit → push → 部署服务器，三步结果写进汇报，详见 `AGENTS.md`「变更与交付纪律」。
- **日常复核**：日更后检查 `data/pipeline_run.json` 的 `audit.input_changed_during_report` 与 `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 为空；AI 异常只应出现在 `audit.ai`，不得阻断报告。
- **当前口径**：AI 六项任务只有 `off`/`on`（影子模式与「效果对比」「待复核」页已删除）；AI 摘要不设字数限制；翻译仅保留百度；密钥统一在后台「🔑 接口与密钥」页写入 `config/secrets.json`。
- **文档入口**：`README.md`（总索引）、`AGENTS.md`（项目规则与决策正本）、`docs/ai_sidecar.md`（AI 运维）、`docs/server_deployment.md`（部署细节）。
- **验证命令**：`python -m unittest discover -s tests -v`。
