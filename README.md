# SecurityInfo — 网络安全态势日报系统

> **给谁看：** 每天维护日报的运营/编辑，以及维护采集、评分与发布链路的开发者。
>
> **一句话结论：** 自动抓取 101 个启用信源，经 9 步流水线评分分类，每天 08:00 生成一份近 14 天滚动的响应式 HTML 日报；AI 增强可选，失败不影响出报。
>
> **看完做什么：** 首次使用看「快速开始」；改配置看 [配置参考](docs/configuration.md)；AI 运维看 [AI 增强段运维手册](docs/ai_sidecar.md)；上线与回滚看 `docs/server_deployment.md`。

## 功能特性

- **信源采集** — 主配置 117 个信源（每日 46 + 每周观察 55 + 停用 16），另有 44 个历史停用源归档；支持 RSS、API、HTTP 爬虫三种方式，带健康监测、退避重试、条件请求与同主机限速。
- **两阶段评分分类** — 先按标题与前 200 字快速预筛，再完整评分并归入主题分类；≥80 收录，50–79 待复核，<50 丢弃。
- **近 14 天滚动日报** — 每天把新收录条目并入滚动库，窗口内评分达标条目全部上屏；超过 14 天的数据直接删除、不备份，收藏夹永久保留。
- **响应式阅读** — 桌面双栏、移动单栏 + 全屏阅读层；正文按单篇 JSON 按需加载，列表显示发布日期与当日 `new` 标记。
- **报告页站内搜索** — 纯前端过滤标题/摘要/来源/分类/日期/分数；支持 `源:`、`类:`、`分:`、`after:`/`before:`、`"短语"` 与 `-排除`。
- **AI 增强段（可选，代码默认关闭）** — 摘要重写、日报综述、待复核建议、分类复核、正文质检、同事件去重；支持模型清单、每模型独立协议/地址/密钥，以及按任务选择模型。代码默认 `ai.enabled=false`；仓库入库的 `config/settings.json` 示例已开启全部六项（`ai.enabled=true`），生产以远端运行配置为准。
- **自动翻译** — 只翻译非中文的标题与摘要，仅使用百度翻译开放平台；正文保持原文。
- **管理后台** — 信源、去重、翻译、密钥、AI 设置、标注统计与运行日志；密钥写 `config/secrets.json` 且不回显明文。

## 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 环境变量（参考 .env.example；密钥也可启动后台后在「翻译与 API 密钥」/「AI 设置」页填写）
cp .env.example .env

# 3. 完整运行（抓取 + 处理 + 生成报告）
python app.py --run

# 4. 本机管理后台（默认 8090）
python app.py server 8090
#    日报：http://localhost:8090/
#    收藏：http://localhost:8090/bookmarks

# 5. 公网收藏/标注 API（默认 8093，不含配置与管道）
python app.py api 8093
```

生产环境由 Caddy 将 `/admin/*` 转发到只监听回环的 `127.0.0.1:8094`，登录由 hub-auth 负责；详细部署与回滚步骤见 `docs/server_deployment.md`（本机文档，不入库）。

### 常用命令

```bash
python app.py --run --skip-fetch      # 跳过抓取，用已有数据重跑后续步骤
python server/config_cli.py check     # 配置只读校验
python app.py retention --dry-run     # 保留期清理预演（只打印不删）
python app.py retention --days 14     # 执行保留期清理（不备份）
bash scripts/daily_publish.sh         # 生产日更：跑管道 → 发布 → 归档 → 清理
python -m unittest discover -s tests  # 全量测试
```

## 目录结构

```text
SecurityInfo/
├── app.py                     # 统一 CLI 入口
├── pipeline/                  # 9 步数据管道
│   ├── orchestrator.py        # 编排：3 段 + 2 个检查点
│   ├── steps/                 # fetcher / parser / deduplicator / scorer / fulltext_extractor / llm_processor / translator / report_generator / retention
│   ├── ai/                    # AI 增强段（config / client / tasks / prompts / ledger / budget / cache / schemas）
│   ├── utils/                 # 路径、原子写、SSRF 防护、指纹、HTML 净化、滚动库、RSS 容错
│   ├── annotations.py         # 选文标注存储
│   └── insights.py            # 标注与 AI 反馈只读聚合
├── server/                    # 后台与公网 API（config_server / api_server / config.html / bookmarks.html / favorites.py）
├── config/                    # 配置：source_config / categories / scoring_keywords / settings / favorite_tags / secrets
├── templates/weekly_report.html  # 日报模板（文件名沿用历史约定）
├── scripts/                   # 运维与回归脚本
├── tests/                     # 单元与回归测试
├── docs/                      # 文档（配置、流水线、AI 运维、标注、部署）
├── data/ reports/             # 运行产物（gitignored）
└── Output/ .qagent/           # 本机工作区与备份（gitignored）
```

## 流水线概览

管道由 `pipeline/orchestrator.py` 编排为 **3 段 + 2 个检查点**：采集与预处理（步骤 1–5）→ `collect` 检查点 → 评分、摘要与翻译（步骤 6–8）→ `analyze` 检查点 → 生成并发布报告（步骤 9）。任一步骤或检查点失败都会中止且不生成报告；开跑前清空中间产物，杜绝跨轮数据串用。

| # | 模块 | 产物 | 职责 |
|---|---|---|---|
| 1 | fetcher | `raw_items.json` | 并发抓取 RSS/API/Scraper，条件请求、限速、退避、缓存到 `data/state/feed_cache/` |
| 2 | parser | `parsed_items.json` | XML/HTML 统一结构、时间归一到 UTC、大 RSS 内存容错解析 |
| 3 | deduplicator | `deduped_items.json` | URL 规范化去重 + 标题相似去重 + 过期过滤 |
| 4 | keyword_filter (stage1) | `parsed_items.json` | 标题与前 200 字快速评分，<30 提前丢弃 |
| 5 | fulltext_extractor | `parsed_items.json` | 正文抓取与清洗、质量门禁、`content_html` 净化、正文指纹去重 |
| 6 | keyword_filter (stage2) | `classified_items.json` | 完整评分、主题分类、读者画像与阈值判定 |
| — | pipeline/ai | 写回 `ai_*` 字段 | 可选 AI 增强段（评估建议、分类、质检、去重），失败回退 |
| 7 | llm_processor | `enhanced_items.json` | 清洗噪声 + 连续窗口抽取式摘要；AI 开启时重写当天新增与待复核条目 |
| 8 | translator | `translated_items.json` | 仅百度翻译非中文标题与摘要；只翻上屏条目并缓存 |
| 9 | report_generator | HTML + manifest + 单篇 JSON | 滚动库合并裁剪、Jinja2 渲染、正文图片本地化、渲染成功后写数据 |

详细步骤、评分规则与 AI 数据边界见 [流水线、AI 增强段与评分机制](docs/pipeline.md)。

## 报告与阅读

- 报告列表只有主题分类一个维度，组内按发布时间倒序（同日按相关性分）；筛选条分「范围 + 主题」两行，状态写入 `?v=&c=`，搜索词写入 `?q=`。
- 正文按单篇 JSON 懒加载；详情末尾唯一「阅读原文」入口在新标签页打开原站。
- 收藏以完整快照写入 `data/favorites/`，不依赖报告数据文件，永久保留；收藏页支持搜索、筛选、标签、备注与导出。
- 选文标注写入 `data/state/annotations/`（只追加），后台「标注统计」只读聚合标注、AI 反馈与运行账本。

详见 [选文标注说明](docs/annotations.md)。

## 配置与环境变量

- 配置字段完整说明：[配置参考](docs/configuration.md)（信源、主题分类、评分关键词、翻译、滚动窗口、摘要、AI 模型与密钥、正文清洗）。
- 所有外部接口密钥统一在后台填写，写入 `config/secrets.json`；后台保存的值优先于 `.env` 同名变量，页面只显示配置状态、不回显明文。
- `config/categories.json` 是主题分类唯一正本；评分关键词与阈值直接改 `config/scoring_keywords.json` 并跑回归。

| 变量 | 用途 | 必填 |
|---|---|---|
| `BAIDU_APPID` / `BAIDU_KEY` | 百度翻译开放平台（唯一翻译渠道） | 否（后台可填） |
| `CONFIG_USERNAME` / `CONFIG_PASSWORD` | 管理后台 Basic Auth（本机直连场景） | 否 |
| `SCHOLAR_API_KEY` / `GITHUB_TOKEN` | 可选 API 密钥 | 否（后台可填） |
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` | AI 增强段全局密钥与地址（settings 未填时回退） | 否（后台可填） |
| `AI_DAILY_BUDGET_YUAN` | AI 日费用上限（settings 未填时回退） | 否 |
| `REPORT_LEGACY_DATA` | 设为 `1` 时兼容写 all/review/cat 数据文件 | 否 |

## 开发指南

### 添加新信源

编辑 `config/source_config.yaml`，RSS 最简配置需 `name`、`url`、`type: rss`、`language`、`enabled`。历史停用源不要删除，整块移到 `config/sources_retired.yaml` 留档；后台保存时会保留每条信源的完整字段。

### 修改评分词表

改 `config/scoring_keywords.json` 后必须运行：

```bash
python scripts/scoring_golden_test.py
python scripts/classification_regression.py
```

### 改完怎么验证

```bash
python -m py_compile (git ls-files '*.py')
python app.py --run --skip-fetch
python scripts/summary_quality_report.py
python -m unittest discover -s tests -v
```

每次运行后检查 `data/pipeline_run.json` 的 `audit` 段：`input_changed_during_report` 与 `selection.checks.report_accepted_not_in_translated_or_rolling` 应为空。

### 红线

- 不要直接运行 `pipeline/utils/scraper.py` 或 `pipeline/orchestrator.py`，始终通过 `app.py` 入口。
- 密钥不得写入 `config/secrets.json` 之外的配置文件，也不得提交进版本库。
- AI 失败必须 fail-open 回退规则结果；内部 AI 意见不得写入 `reports/`（待复核条目的精简 `ai_review` 是唯一例外）。
- `config/source_config.yaml` 中 `enabled: false` 的信源保留作记录，不要删除。
- 保留期清理不得删除 `data/favorites/`；滚动库与发布台账不得加入 `INTERMEDIATE_FILES`。
- 全文抓取必须走 `safe_get()`；`trafilatura` 只做第二意见，禁止 `fetch_url()`。
- 翻译仅保留百度渠道；任务模型路由只选模型名，协议/地址/Key 在模型清单中维护。
- 后台「标注统计」与 `GET /api/config/insights` 必须保持只读。
- 改功能必须同步更新 `AGENTS.md` 与相关文档；任务完成后按 `AGENTS.md` 自行验证、提交推送并部署。

## 文档索引

- [配置参考](docs/configuration.md) — 信源、评分、翻译、滚动窗口、摘要、AI 模型与密钥字段
- [流水线、AI 增强段与评分机制](docs/pipeline.md) — 9 步流水线、AI 能力分级、评分与读者画像
- [AI 增强段运维手册](docs/ai_sidecar.md) — 启用、日常检查、费用与回退
- [选文标注说明](docs/annotations.md) — 口径、操作、数据格式与只读统计
- `docs/server_deployment.md` — 部署拓扑、发布步骤与回滚（本机 gitignored，不入库）
