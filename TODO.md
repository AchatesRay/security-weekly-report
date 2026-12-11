# TODO — SecurityInfo 架构精简

> 更新时间：2026-12-11
> 当前状态：阶段 0、1、2、3 均已完成并部署生产；阶段 3 生产首跑已验证通过。

## 剩余工作

1. **下一次自动日更复核**：2026-12-12 08:00 后检查 `data/pipeline_run.json`：
   `audit.input_changed_during_report` 为空、
   `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 为空；
   页面正常发布，移动/桌面 UA 返回同一份单 HTML。
2. **日常观察**：公网 8093 只保留收藏/标注；配置后台只走本机 8090 或 SSH 隧道。
   观察名单（`schedule: weekly`）按 `last_success` 满 7 天抓取，不要按星期几判断。
3. **后续优化评估**：阶段 3 已完成，如继续精简需先基于生产日志重新盘点，不要凭感觉改评分或词表。

## 阶段 3 完成情况（2026-12-11）

- 正文文本与结构化 HTML 共用一棵 DOM：9 个真实页面逐字节一致，单页 261ms → 186ms。
- 图片下载并发 4 → 8、单图超时 10s → 8s，`safe_get(total_timeout=...)` 对 DNS/连接/读取整体硬截止；
  隔离环境实测不可达图片 64s → 8s，图片步骤 64.4s → 8.8s。
- `Anthropic Research` 改用 jsDelivr 镜像（raw.githubusercontent.com 在服务器 30/60s 均超时）。
- feed cache 默认 gzip，旧明文自动兼容迁移；隔离环境 4.9MB、101 个 `.gz`、0 个明文。
- 门禁：分类 88%、摘要 75/75、评分 golden PASS、8 模块 26 项单测 OK、确定性重放 RC=0；
  隔离环境完整管道 63.7s，检查点通过，审计无输入漂移。
- 生产首跑（2026-12-11 09:06）：日更总耗时 72s（管道 69.7s），图片步骤 8.3s（下载 8.0s），
  feed cache 24M → 4.94MB（101 个 `.gz`、0 个明文）；页面 `120 收录 + 20 待复核`，
  稳定链接/当日归档/报告产物 sha256 一致，桌面/移动 UA 返回同一份 421,735B 单 HTML。

## 交接信息

- 生产部署（阶段 2）：2026-12-10 13:58，71 个文件 sha256 全通过；服务单元备份
  `/tmp/cybersec_stage2_20261210-135841/cybersec-favorites.service`。
- 阶段 2 门禁：分类 44/50（88%）、摘要 75/75、评分 golden PASS、单测 20/20、重放对比 PASS、
  完整管道 `accepted=64 / review=15 / 120 条`（148.4 秒）。
- 生产首次日更（2026-12-11）：258.3s；`audit.input_changed_during_report` 与
  `selection.checks.report_accepted_not_in_translated_or_rolling` 均为空；页面 120 条。
- 移动 UA 旧页 bug：`hub/server_with_ua.py` 的 UA 分流已删除并重启验证，
  移动/桌面 UA 返回同一份单 HTML；备份 `/tmp/cybersec_hub_ua_20261211-083455`。
- 生产目录：`/home/ubuntu/.hermes/profiles/zhuanjia/workspace/hub/cybersec`；
  解释器 `venv/bin/python`；部署细节见 `docs/server_deployment.md`（gitignored）。
- 回滚：把 `cybersec-favorites.service` 的 `ExecStart` 改回 `server/config_server.py`，
  `sudo systemctl daemon-reload && sudo systemctl restart cybersec-favorites.service`。
