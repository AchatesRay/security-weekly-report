# TODO — SecurityInfo

> 更新时间：2026-12-15
> 当前状态：生产日报正常（窗口 283 条、16 条待复核）；2026-12-15 正文抽取修复已上线。

## 剩余工作

1. **下一次自动日更复核（12-16 08:00）**：检查 `data/pipeline_run.json` 的
   `audit.input_changed_during_report` 与
   `audit.selection.checks.report_accepted_not_in_translated_or_rolling` 均为空；
   并抽查数世咨询新文章的正文是否仍无「热门文章/调研报告」侧栏。
2. **图片主机观察**：`data/state/image_host_failures.json` 里 `www.dwcon.cn` 的死亡记录
   已清除（实测可下载，1MB PNG 已本地化）；若再次累积失败，先手工验证再清缓存。
3. **待复核 16 条**：可按需在后台过目，不阻塞日更。

## 2026-12-15 数世咨询正文清洗修复

- 现象：线上《2027年AI渗透测试的五大趋势预测》摘要开头混入被注释掉的面包屑代码
  （`<div id="location">`、阅读数 `<dd>`），正文结尾拖着「热门文章/调研报告」侧栏列表；
  窗口内 9 篇同源文章均有同类问题。
- 根因：① BeautifulSoup 把 HTML 注释当文本，`_normalize_text` 还会把注释转成转义文本；
  ② 通用容器打分要求「文本量≥最大值 90%」，短正文（约 1000 字）遇上 400 余字侧栏时
  正文层不达标，选中了「正文＋侧栏」外层。
- 修复：抽取与净化都先删除注释节点；新增信源级 `content_selector`（parser 下沉到
  `source_flags`），数世咨询配 `#detail > div.detail`；未配置/未命中回退原规则。
- 验证：本机真实页面正文 8471→2351 字符、图片 11→1、表格 7 行保留；
  抽取用例 7 项 + 相关单测 35 项全过；生产重抽 9 篇，标题/摘要/正文均无侧栏与面包屑；
  目标文章配图已本地化（`/reports/assets/img/abd3d820586796cf/997e5da5d80b.png`，HTTP 200）。
- 发布：报告、稳定链接、当日归档 sha256 一致（`9991afbb…`）；8091 双 UA 同哈希。
- 回滚：`/tmp/cybersec_backup/code_20261215_before_content_selector.tar.gz`（代码）与
  `/tmp/cybersec_backup/data_20261215/`（滚动库/translated/报告）覆盖后重跑
  `generate_report()`；本地副本在 `Output/AI渗透测试正文清洗/backup/`。

## 交接信息

- 生产目录：`/home/ubuntu/.hermes/profiles/zhuanjia/workspace/hub/cybersec`；
  解释器 `venv/bin/python`；部署细节见 `docs/server_deployment.md`（gitignored）。
- 生产后台：Caddy `/admin/*`（hub-auth 登录后）→ `127.0.0.1:8094`，systemd `cybersec-admin`；
  公网 8093 仅有收藏/标注 API。
- 数世咨询正文页固定结构：`#main > #left > #detail > div.detail`；
  右栏 `#right` 为热门文章/调研报告，勿并进正文。
