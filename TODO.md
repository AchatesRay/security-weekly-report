# TODO — SecurityInfo

> 更新时间：2026-12-12
> 当前状态：阶段 0-3、报告页筛选条方案 A、后台翻译页一致性修复均已部署生产。

## 剩余工作

1. **下一次自动日更复核**：检查 `data/pipeline_run.json` 的
   `audit.input_changed_during_report` 与
   `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 均为空；页面正常发布。
2. **日常观察**：公网 8093 只保留收藏/标注；配置后台只走 `/admin/`（hub-auth → 127.0.0.1:8094）
   或本机 8090；观察名单（`schedule: weekly`）按 `last_success` 满 7 天抓取，不按星期几判断。
3. **翻译页上线后观察一次日更**：确认「上次运行实际使用」与当前配置一致；
   切换渠道后译文缓存按渠道隔离，首次会重新调用接口（有费用）。

## 2026-12-12 后台配置一致性修复

- 现象：翻译页把「腾讯云 TMT」写死在 HTML 里；实际 `settings.translate.provider=baidu`，
  最近运行记录 `provider_label=百度翻译`，译文缓存 1144 条全为 `baidu:` 前缀。
- 修复：翻译页读取真实配置并增加渠道下拉；显示上次运行实际渠道、接口调用与缓存命中；
  新增只读接口 `/api/config/translation_status`；修正“修改后需重启后台”的错误说明。
- 附带修正：评分配置说明改为三档（≥80 收录、50–79 待复核、<50 丢弃）；
  信源分组下拉自动补全（arXiv cs.CR 的「学术论文」、IETF 的「标准框架」不再显示为「其他」）。
- 本地验证：`py_compile` 全过；8 个既有测试模块 30 项 + 新增翻译页回归 4 项全过；
  Node 模拟确认保存时提交 `provider`，百度/腾讯徽章与密钥提示随选择正确切换。
- 生产部署（18:40）：备份 `/tmp/cybersec_adminfix_bak_20261212-184019`；4 个文件 sha256
  校验通过；`cybersec-admin` 重启后 active；`/api/config/translation_status` 返回 `provider=baidu`；
  `settings.json`、信源、词表、`translation_status.json` 与部署前哈希一致，报告未被改动。
- 回滚：用上述备份覆盖 `server/config.html`、`server/config_server.py`、`README.md`、`AGENTS.md`
  后执行 `sudo systemctl restart cybersec-admin`。

## 交接信息

- 生产目录：`/home/ubuntu/.hermes/profiles/zhuanjia/workspace/hub/cybersec`；
  解释器 `venv/bin/python`；部署细节见 `docs/server_deployment.md`（gitignored）。
- 生产后台：Caddy `/admin/*`（hub-auth 登录后）→ `127.0.0.1:8094`，systemd `cybersec-admin`；
  公网 8093 仅有收藏/标注 API。
- 筛选条回滚：用 `Output/方案A落地/backup/2026-12-12-weekly_report-筛选条A前.html`
  覆盖模板后重新生成报告即可；对比预览在 `Output/筛选条预览/`。
