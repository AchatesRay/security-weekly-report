# TODO — SecurityInfo

> 更新时间：2026-12-17
> 当前状态：AI 增强段、后台「🔑 接口与密钥」与「🧪 效果对比」页已提交并部署生产（`b96872d`）；后台服务已重启，健康检查通过。

## 待办

1. **填写真实密钥**：登录后台「🔑 接口与密钥」页，填写 DeepSeek API Key；翻译密钥当前已可用（百度来自 `.env`，腾讯云来自 `secrets.json`）。保存后点「测试 DeepSeek 连接」。
2. **评价 AI 摘要**：填好 Key 后运行一次管道，打开后台「🧪 效果对比」逐条看规则摘要与 AI 摘要，选「AI 更好 / 规则更好 / 差不多 / 有事实错误」；建议影子期积累 30–50 条。
3. **决定是否启用 AI**：先在后台保持 `shadow_mode: true` 影子运行 1–2 周，结合「效果对比」胜率与「待复核」采纳/忽略记录，再逐项把任务从 `shadow` 切到 `on`。
4. **下一次日更复核**：检查 `data/pipeline_run.json` 的 `audit.input_changed_during_report` 与 `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 为空；AI 段异常只应出现在 `audit.ai`，不得阻断报告。
5. **可选：立即验证 AI**：填好密钥后手动跑一次 `python app.py --run --skip-fetch`，确认日志出现 `[AI]` 与 `[AI-SUMMARY]`，报告内容在影子模式下不变。

## 交接信息

- **生产版本**：`b96872d`，2026-12-17 部署；新增「🧪 效果对比」页，`cybersec-admin` 已重启，`hub_server_health.py 8090` 返回 `[OK] hub healthy`。
- **接口与密钥**：后台「🔑 接口与密钥」页统一管理 DeepSeek、百度翻译、腾讯云 TMT、Semantic Scholar、GitHub；保存到 `config/secrets.json`，页面只显示是否已配置，不回显明文。
- **优先级**：后台保存的密钥优先于 `.env` 同名变量；`base_url` / `daily_budget_yuan` 以 `settings.json` 为准，`.env` 只在未显式填写时回退。
- **安全边界**：密钥不进入 `settings.json`、不进入报告、不进入公开 8093 API；写入前保留未知键，`secrets.json` 损坏时拒绝覆盖。
- **AI 默认状态**：`ai.enabled=false`；六项任务均为 `shadow`；`shadow_mode=true` 时任何 `on` 会被强制降级。
- **效果对比页**：后台「🧪 效果对比」并排展示规则/AI 摘要与证据句，四档评价写 `data/state/ai_feedback.jsonl`；`GET /api/config/ai_compare` 只读，公网 8093 已拦截。
- **回退**：`ai.enabled=false` 或单项任务改 `off` 即回退；密钥可在页面「清除」，`.env` 同名变量仍可回退。
- **入口文档**：`docs/ai_sidecar.md`（AI 操作）、`README.md`「接口与密钥」「环境变量」。
- **验证命令**：`python -m unittest discover -s tests -v`（79 项）；密钥专项 `python -m unittest tests.test_credentials -v`；对比页 `python -m unittest tests.test_ai_compare -v`。
- **既有生产信息**：见 `docs/server_deployment.md`（gitignored）；后台经 Caddy `/admin/*` → `127.0.0.1:8094`，公网 8093 仅收藏/标注 API。
