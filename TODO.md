# TODO — SecurityInfo 架构精简

> 更新时间：2026-12-12
> 当前状态：阶段 0-3 已部署生产；2026-12-12 报告页筛选条改为「范围 + 主题」方案 A，本地验证通过，待部署。

## 剩余工作

1. **部署筛选条 A**：备份远端 `templates/weekly_report.html` 后同版本部署；下一次日更或手动执行
   `bash scripts/daily_publish.sh` 生成页面后生效。部署后抽查：桌面/移动、收藏/待复核切换、
   `?v=review&c=0` 深链刷新、文章 `#a=` 打开后地址仍保留筛选参数。
2. **下一次自动日更复核**：检查 `data/pipeline_run.json` 的
   `audit.input_changed_during_report` 与
   `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 均为空；页面正常发布。
3. **日常观察**：公网 8093 只保留收藏/标注；配置后台只走本机 8090 或 SSH 隧道；
   观察名单（`schedule: weekly`）按 `last_success` 满 7 天抓取，不按星期几判断。
4. **后续优化评估**：如继续精简需先基于生产日志重新盘点，不要凭感觉改评分或词表。

## 2026-12-12 筛选条改造（方案 A）

- 筛选条从 9 个平级标签（460px 左栏折成 4/4/1 三行、约 100px）改为两行：
  上行「收录 / 收藏 / 待复核」，下行「全部 + 6 个主题」单行横滑。
- 主题计数随范围实时重算，0 条置灰；切范围后主题无内容自动回「全部」；
  主题行右侧渐隐 + 圆形箭头，选中项自动滚入视野。
- 筛选状态写入地址 `?v=review&c=2`（`v` 范围、`c` 主题），文章 `#a=` 写入时保留查询串。
- 无障碍语义从 `role=tablist/tab` 改为按钮组 + `aria-pressed`。
- 验证：`python app.py --run --skip-fetch` 出报告 120 条；点击联动实测
  `init 120/6 组 → 待复核 10/4 组 → 待复核+AI 5/平铺 → 全部 120/6 组`，地址参数同步正确；
  桌面深色、浅色与 390px 移动视图截图核对通过。

## 交接信息

- 生产目录：`/home/ubuntu/.hermes/profiles/zhuanjia/workspace/hub/cybersec`；
  解释器 `venv/bin/python`；部署细节见 `docs/server_deployment.md`（gitignored）。
- 生产后台：Caddy `/admin/*`（hub-auth 登录后）→ `127.0.0.1:8094`，systemd `cybersec-admin`；
  公网 8093 仅有收藏/标注 API。
- 回滚（后台）：把 `cybersec-favorites.service` 的 `ExecStart` 改回
  `server/config_server.py`，`sudo systemctl daemon-reload && sudo systemctl restart cybersec-favorites.service`。
- 筛选条回滚：用 `Output/方案A落地/backup/2026-12-12-weekly_report-筛选条A前.html`
  覆盖模板后重新生成报告即可；对比预览在 `Output/筛选条预览/`。
