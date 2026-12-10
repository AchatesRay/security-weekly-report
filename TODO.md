# TODO — SecurityInfo 架构精简

> 更新时间：2026-12-10
> 当前状态：阶段 0、1、2 已完成并部署生产；`cybersec-favorites.service`（8093）已切换到公网精简入口。

## 剩余工作

1. **生产首次定时运行复核**：下一次自动日更为 2026-12-11 08:00，运行后检查
   `data/pipeline_run.json` 的 `audit.input_changed_during_report` 与
   `selection.checks.report_accepted_not_in_translated_or_rolling` 均为空，并确认页面正常发布。
2. **推送代码（可选）**：本地已提交 `c634a52`，尚未 `git push`；确认后推送到 `origin/main`。
3. **日常观察**：公网 8093 只保留收藏/标注；如配置后台需要远程使用，改走本机 8090 或 SSH 隧道，不要再暴露到公网。

## 交接信息

- 生产部署：2026-12-10 13:58，71 个文件 sha256 全通过；服务单元备份
  `/tmp/cybersec_stage2_20261210-135841/cybersec-favorites.service`。
- 验证结果：`/bookmarks`、`/api/favorites`、`/api/annotations` 回环 200；
  `/api/config/*`、`/config.html`、`/reports/*`、`/api/pipeline/*` 回环 404；
  公网未登录 `/bookmarks` 401（Caddy 认证前置正常）；`hub_server_health.py 8090` 返回 `[OK] hub healthy`。
- 阶段 2 门禁：分类 44/50（88%）、摘要 75/75、评分 golden PASS、单测 20/20、重放对比 PASS、
  完整管道 `accepted=64 / review=15 / 120 条`（148.4 秒），与改造前一致。
- 生产目录：`/home/ubuntu/.hermes/profiles/zhuanjia/workspace/hub/cybersec`；
  解释器 `venv/bin/python`；部署细节见 `docs/server_deployment.md`（gitignored）。
- 回滚：把 `cybersec-favorites.service` 的 `ExecStart` 改回 `server/config_server.py`，
  `sudo systemctl daemon-reload && sudo systemctl restart cybersec-favorites.service`。
