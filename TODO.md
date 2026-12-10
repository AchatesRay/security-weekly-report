# TODO — SecurityInfo 架构精简

> 更新时间：2026-12-10
> 当前状态：阶段 0、1、2 的代码与文档均已完成，隔离环境全量门禁通过；**尚未提交、尚未部署生产**。

## 剩余工作

1. **用户验收阶段 2 改动**：重点确认「公网 8093 只保留收藏/标注 API」「管道 3 段 2 检查点」「本机配置 CLI」三项行为符合预期。
2. **提交代码**：验收通过后按项目提交规范分组提交（阶段 0/1/2 的改动目前都还在工作树里，未入库）。
3. **生产部署（需单独确认）**：
   - 备份生产代码与 `cybersec-favorites.service`；
   - 同步代码后把 8093 的 `ExecStart` 从 `server/config_server.py` 换成 `server/api_server.py`；
   - 重启后验证 `/bookmarks`、`/api/favorites`、`/api/annotations` 为 200，`/api/config/*` 为 404；
   - 回滚方式：把 `ExecStart` 改回 `config_server.py` 并重启。
4. **生产首跑复核**：部署后按 `AGENTS.md` §7 检查 `data/pipeline_run.json` 的 `audit.input_changed_during_report` 与
   `selection.checks.report_accepted_not_in_translated_or_rolling` 均为空。

## 交接信息

- 隔离验证目录：远程 `/tmp/phase0_check`；冻结快照 `/tmp/phase0_snapshot`。
- 阶段 2 门禁结果：分类 44/50（88%）、摘要 75/75、评分 golden PASS、单测 20/20、重放对比 PASS、
  完整管道 `accepted=64 / review=15 / 120 条`，与改造前一致。
- 生产环境：`ubuntu@124.223.83.69:42222`，部署细节见 `docs/server_deployment.md`（gitignored）。
- 约束：不删除停用信源（只归档）、`data/state/` 与 `data/favorites/` 不进中间产物清理、标注只追加。
