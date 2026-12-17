# TODO — SecurityInfo

> 更新时间：2026-12-16
> 当前状态：AI 增强段与后台「🔑 接口与密钥」页已完成，全部自动化测试通过；**尚未部署生产**。

## 待办

1. **用真实密钥验收**：在后台「🔑 接口与密钥」页填入 DeepSeek、百度/腾讯云密钥，点 AI「测试连接」，再跑一次 `python app.py --run --skip-fetch`，确认翻译与 AI 步骤都正常。
2. **决定是否启用 AI**：先在测试环境保持 `shadow_mode: true` 影子运行 1–2 周，在「待复核」页积累采纳/忽略记录后，再逐项把任务从 `shadow` 切到 `on`。
3. **生产上线**：按 `docs/ai_sidecar.md` 部署；上线前备份 `config/settings.json`、`config/secrets.json`、`data/state/` 与 `reports/`，首轮重点看 `data/pipeline_run.json` 的 `audit.ai`、当日用量与报告是否正常。
4. **日更复核**：检查 `audit.input_changed_during_report` 与 `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 为空；AI 段异常应只出现在 `audit.ai`，不得阻断报告。

## 交接信息

- **接口与密钥**：后台「🔑 接口与密钥」页统一管理 DeepSeek、百度翻译、腾讯云 TMT、Semantic Scholar、GitHub；保存到 `config/secrets.json`，页面只显示是否已配置，不回显明文。
- **优先级**：后台保存的密钥优先于 `.env` 同名变量；`base_url` / `daily_budget_yuan` 以 `settings.json` 为准，`.env` 只在未显式填写时回退。
- **安全边界**：密钥不进入 `settings.json`、不进入报告、不进入公开 8093 API；写入前保留未知键，`secrets.json` 损坏时拒绝覆盖。
- **AI 默认状态**：`ai.enabled=false`；六项任务均为 `shadow`；`shadow_mode=true` 时任何 `on` 会被强制降级。
- **回退**：`ai.enabled=false` 或单项任务改 `off` 即回退；密钥可在页面「清除」，`.env` 同名变量仍可回退。
- **入口文档**：`docs/ai_sidecar.md`（AI 操作）、`README.md`「接口与密钥」「环境变量」。
- **验证命令**：`python -m unittest discover -s tests -v`；密钥专项 `python -m unittest tests.test_credentials -v`。
- **既有生产信息**：见 `docs/server_deployment.md`（gitignored）；后台经 Caddy `/admin/*` → `127.0.0.1:8094`，公网 8093 仅收藏/标注 API。
