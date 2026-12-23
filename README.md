# SecurityInfo — 网络安全态势日报系统

从 161 个信源记录（主配置 117 个：启用 101 = 每日 46 + 每周观察 55，停用 16；另 44 个历史停用源归档；覆盖安全媒体、厂商、CERT、政府机构、AI 厂商与实战博客等）自动抓取网络安全资讯，经 9 步流水线处理评分后，**每天早上 08:00** 生成一份响应式 HTML 日报（桌面/移动自适应）。日报采用**近 14 天滚动窗口**：每天把新收录条目并入累加库，窗口内评分达标的条目全部上屏（2026-12-12 起不再设首页条数上限）；超过 14 天的数据直接删除、不备份，收藏夹永久保留。

## 功能特性

- **161 个信源记录（每日 46 + 每周观察 55 + 停用 16 + 归档 44）** — RSS、API、HTTP 爬虫三种采集方式；零发布源不删除，转为每周观察；2026-12-22 新增第一档 5 个周更实战源（NebuSec、Orange Tsai、浦明的博客、LoRexxar's Blog、离别歌）
- **两阶段评分过滤** — 先快速筛掉无关内容，再完整评分分类，确保报告质量
- **主题分类导航** — 顶部筛选条分两行：上行「收录 / 收藏 / 待复核」切换内容范围，下行「全部 + 6 个主题」（①AI/LLM 安全、②威胁情报与攻防对抗、③漏洞态势与供应链安全、④政策法规与标准框架、⑤产业动态与技术趋势、⑥数据安全与隐私保护）单行横滑筛选，主题计数随范围联动；每个主题分组内按发布时间倒序（同日按相关性分降序），最新在最上面；⑦ 产业与商业动态仍参与评分与后台「待复核」，但主题权重只有 0.15，不上报告页（`HIDDEN_REPORT_CATEGORIES`）
- **摘要生成（可接 AI）** — 默认抽取式摘要（先洗掉网页噪声，再摘取最值得看的**一整段连续内容**，按句边界收尾），无需外部 API；开启 AI 后只对当天新增 + 待复核重写，失败回退抽取式，并标注「AI 提炼 / 自动提炼 / 原文节选」
- **AI 增强段（可选，默认关闭）** — 在评分分类之后、摘要之前挂一个不编号的增强段：摘要重写、日报综述、灰区二审、分类复核、正文质检、同事件去重；无影子模式，打开即按分级规则生效，失败不中止管道，日预算硬上限；支持 `ai.task_models` 按任务路由不同模型，后台「模型列表」可添加多个模型并为每个模型单独配置协议/API 地址/Key（缺省回退全局）。今日要点为 **3 篇精选 + 10 条事件**（精选覆盖不同信源与主题，可原地「换一篇」），默认折叠
- **自动翻译** — 非中文的**标题与摘要**自动翻译为中文（**仅百度翻译**；腾讯云 TMT 接口已失效并已清理；**正文保持原文**）
- **报告页站内搜索** — 筛选条顶部搜索框实时过滤标题/摘要/来源/分类/日期/分数；支持 `源:`、`类:`、`分:`、`after:`/`before:` 限定、`"短语"` 与 `-排除`，多个条件 AND；`/` 或 `Ctrl/⌘+K` 聚焦，`Esc` 清空；搜索词写入 `?q=`，刷新/转发保持
- **双栏阅读工作台** — 桌面左索引右常驻正文；移动端单栏列表 + 全屏阅读层，底部固定「收藏 / 标记 / 返回」，系统返回键可关闭详情；正文末尾唯一的「阅读原文」入口在新标签页打开原站全文，原页阅读位置不受影响；桌面/移动共用同一份响应式 HTML；列表行显示发布日期（`M.D`），当日新增条目带 `new` 标记
- **管理后台** — Web 界面管理信源、摘要/翻译/AI 等运行参数、管道启停；信源表每行显示今日抓取状态，并在下方给出「上次成功时间 · 近 14 天产出」，可直接切换日更/周更；顶部统计另列「窗口中零产出」个数。翻译页固定只显示百度渠道，并对照「当前配置」与上次运行实际使用；「AI 辅助」页可切换六项任务、维护模型清单（添加模型并为单个模型配置接口与密钥）、为每个任务从列表选择模型、看今日费用与错误，待复核条目的 AI 审核建议与「采纳/忽略」反馈在报告页直接展示；新增「标注洞察」只读看板，汇总标注分布、AI 反馈与模型/任务花费。主题分类不在后台编辑，定义与顺序以 `config/categories.json` 文件内顺序为准
- **文章收藏** — 详情页一键收藏，自动生成标签（分类 / CVE / 领域词 / 关键词），收藏内容以完整快照独立存放，可在「我的收藏」页搜索、筛选、改标签、写备注、删除与导出
- **预压缩** — 报告 HTML 与 manifest 自动 gzip 预压缩；单篇 JSON 交给传输层压缩
- **日更 + 14 天滚动窗口** — 新条目按天累加，`first_seen` 落在窗口内的条目持续展示；`python app.py retention` 清理超期数据（不备份，`data/favorites/` 不受影响）

## 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 配置环境变量（参考 .env.example）
cp .env.example .env
# 也可以先跳过这一步：启动后台后，在「🔑 接口与密钥」页直接填写
# 翻译、AI 与可选 API 的密钥，保存后立即生效，无需重启。
# 编辑 .env 的方式仍保留：百度翻译填 BAIDU_APPID / BAIDU_KEY（唯一翻译渠道）

# 3. 完整运行（抓取 + 处理 + 生成报告）
python app.py --run

# 4. 本机管理后台（默认 8090 端口；含配置/管道/报告）
python app.py server 8090
#    日报：http://localhost:8090/
#    我的收藏：http://localhost:8090/bookmarks

# 5. 公网收藏/标注 API（默认 8093；不含配置、管道与报告静态文件）
python app.py api 8093

# 生产环境管理后台：安全馆登录后直接访问
#     https://www.leich.top:8090/admin/
# 后端只监听服务器回环 127.0.0.1:8094，由 Caddy 的 /admin/* 转发；
# 登录统一由 hub-auth 负责，不再单独弹出后台 Basic Auth。

# 直接启动（置于 Caddy/Nginx 反向代理后时使用）
python server/config_server.py --project-dir . --host 127.0.0.1 8090
python server/api_server.py --project-dir . --host 127.0.0.1 8093
```

### 其他命令

```bash
# 跳过抓取，用已有数据重新生成（调试时常用）
python app.py --run --skip-fetch

# 本机配置只读校验（不依赖网页后台）
python server/config_cli.py check                 # 校验全部配置

# 管理脚本
./scripts/server.sh start   # 后台启动
./scripts/server.sh stop    # 停止
./scripts/server.sh status  # 查看状态

# 清理超过保留期的运行产物（默认 14 天；--dry-run 只打印不删）
python app.py retention --dry-run
python app.py retention --days 14

# 日更发布（生产用：跑管道 → 发布稳定链接 → 归档 → 清理）
bash scripts/daily_publish.sh
```

---

## 目录结构

```
SecurityInfo/
├── app.py                        # 统一 CLI 入口
├── requirements.txt              # Python 依赖
├── .env                          # 环境变量（gitignored）
├── .env.example                  # 环境变量模板
├── .gitignore
│
├── pipeline/                     # 核心数据管道
│   ├── __init__.py               # 模块导出，暴露所有步骤的入口函数
│   ├── orchestrator.py           # 管道编排器：3 段（采集/分析/发布）+ 2 检查点，内部仍为 9 步
│   ├── insights.py               # 标注与 AI 反馈只读聚合（后台「标注洞察」页）
│   ├── steps/                    # 9 个步骤模块
│   │   ├── fetcher.py            # [步骤1] 并发 RSS/API/Scraper 信源抓取
│   │   ├── parser.py             # [步骤2] XML/HTML 解析为统一数据结构
│   │   ├── deduplicator.py       # [步骤3] URL 精确去重 + 标题模糊去重
│   │   ├── keyword_filter.py     # [步骤4+6] 两阶段评分过滤（调用 scorer）
│   │   ├── scorer.py             # 评分引擎：词级加权 + 位置加成 + 组合校验
│   │   ├── fulltext_extractor.py # [步骤5] 短摘要/截断尾文章原文抓取 + 质量门禁 + 正文清洗
│   │   ├── llm_processor.py      # [步骤7] 摘要（清洗噪声 + 最优连续窗口抽取）
│   │   ├── translator.py         # [步骤8] 非中文标题与摘要→中文（仅百度翻译）
│   │   ├── report_generator.py   # [步骤9] Jinja2 单份响应式 HTML 报告生成（窗口级排版）
│   │   └── retention.py          # 保留期清理（默认 14 天，不备份）
│   ├── utils/                    # 工具函数
│   │   ├── __init__.py           # 绝对路径、原子写、时间归一、SSRF 防护、密钥加载
│   │   ├── fingerprint.py        # SimHash 正文指纹
│   │   ├── html_sanitize.py      # 正文 HTML 白名单净化
│   │   ├── rolling_store.py      # 滚动条目库（跨天累加）
│   │   ├── scraper.py            # HTTP 静态页面爬虫
│   │   ├── feed_xml.py           # 大 RSS 容错修复与内存截断解析
│   │   └── textnorm.py           # item_id 与文本规范化
│
├── server/                       # 后台与公网 API
│   ├── config_server.py          # 本机管理后台（配置/管道/报告，默认 8090）
│   ├── api_server.py             # 公网收藏/标注 API（只有 /bookmarks 与两类 API，默认 8093）
│   ├── config_cli.py             # 本机配置只读校验（check）
│   ├── config.html               # 管理后台 Web 界面
│   ├── favorites.py              # 收藏存储、自动标签、图片快照与导出（不依赖 HTTP）
│   └── bookmarks.html            # 「我的收藏」页面
│
├── config/                       # 配置文件（全部位于此目录，平铺管理）
│   ├── source_config.yaml        # 主信源配置（117 个：每日 46 + 每周观察 55 + 停用 16）
│   ├── sources_retired.yaml      # 历史停用源归档（44 个，仅作记录、不抓取）
│   ├── categories.json           # 主题分类唯一正本（名称/前缀/短名/颜色/是否上报告页）
│   ├── scoring_keywords.json     # 评分关键词（强/中/弱三级 + 分类 + 内容类型）
│   ├── settings.json             # 管理后台全局设置
│   ├── favorite_tags.json        # 收藏自动标签规则（分类短名 / 领域词表 / 泛词黑名单）
│   └── secrets.json              # API 密钥（gitignored；后台「接口与密钥」页写入）
│
├── templates/                    # Jinja2 模板
│   └── weekly_report.html        # 日报 HTML 模板（文件名沿用历史约定）
│
├── scripts/                      # 运维与检查脚本
│   ├── server.sh                 # 管理后台启停脚本（start/stop/restart/status）
│   ├── daily_publish.sh          # 日更发布：跑管道 → 发布 → 归档 → 保留期清理
│   └── summary_quality_report.py # 摘要质量体检 / 改动前后回归对比
│
├── reports/                      # 生成的周报（gitignored）
│   ├── Security_Reports.html     # 单份响应式日报（桌面/移动自适应）
│   ├── Security_Reports.html.gz  # 预压缩版本
│   ├── data_<edition>_manifest.json  # 轻量报告清单（id/标题/分类/来源/决策/哈希）
│   └── data_<edition>_item_*.json    # 单篇正文，前端按需加载
│
├── data/                         # 管道中间数据（gitignored）
│   ├── raw_items.json            # 原始抓取结果
│   ├── parsed_items.json         # 解析后统一结构
│   ├── deduped_items.json        # 去重后
│   ├── classified_items.json     # 评分分类后
│   ├── enhanced_items.json       # AI 摘要后
│   ├── translated_items.json     # 翻译完成后
│   ├── fetch_status.json         # 信源抓取状态
│   ├── source_health.json        # 信源健康记录
│   ├── scoring_stats.json        # 评分统计
│   ├── scoring_history/          # 评分统计归档（用于日对比）
│   └── state/                    # 跨轮持久状态（滚动库/台账/译文缓存/信源 ETag）
│   └── favorites/                # 文章收藏（一篇一个快照 + assets/ 图片副本，gitignored）
│
└── docs/                         # 文档
    └── superpowers/specs/
        ├── 2026-06-22-security-weekly-report-design.md  # 设计文档
        └── 2026-06-30-api-collector-design.md           # API 采集设计
```

---

## 9 步流水线详解

管道由 `pipeline/orchestrator.py` 统一编排，逻辑上分 **3 段 + 2 个硬检查点**：采集与预处理（步骤 1–5）→ 检查点 `collect` → 评分、摘要与翻译（步骤 6–8）→ 检查点 `analyze` → 生成并发布报告（步骤 9）。检查点只校验上游文件存在且 JSON 可读，不改变产物；**任一步骤或检查点失败都会中止整个运行，且不会生成报告**（保留上一版报告），并以非零退出码结束。开跑前会清空全部中间产物，因此不存在“用上一轮旧数据重发报告”的情况。每次运行的阶段、步骤与检查点状态记录在 `data/pipeline_run.json`。步骤 9 会先把本轮收录条目并入滚动库，再按 `report.rolling` 窗口裁剪后渲染。

| # | 模块 | 输入 | 输出 | 职责 | 失败处理 |
|---|------|------|------|------|------|
| 1 | fetcher | 117 个主配置（46 每日 + 55 每周观察） | `raw_items.json` | 并发抓取 RSS/API/Scraper 信源，API 密钥按平台下发，信源健康监测；支持 ETag/Last-Modified/304、同主机限速与 Retry-After、按源覆盖超时；**成功响应 XML 写入 `data/state/feed_cache/`（默认 gzip，旧明文缓存自动兼容迁移），raw_items 只留源级元数据**；304 时复用缓存 | 单信源失败不阻断；连续失败进入指数退避重试 |
| 2 | parser | `raw_items.json` + `data/state/feed_cache/` | `parsed_items.json` | XML→统一 dict，HTML 去标签，时间统一归一到 UTC；解析前经 `feed_xml.parse_feed()` 在**内存**修复裸 `&`/未知实体/控制字符，超 1.5MB 按前 80 个完整条目截断并补根闭合（空结果回退全量，不改写缓存原文）；按信源并行（子进程只拿源名、自读 `feed_cache`，兼容旧版内联 `xml_text`）；正文 HTML 只存原始值，留到报告阶段对最终上屏条目做白名单净化 | 中止 |
| 3 | deduplicator | `parsed_items.json` | `deduped_items.json` | URL 规范化去重（剥追踪参数）+ rapidfuzz 标题相似去重（阈值 75%），过期过滤（>7 天） | 中止 |
| 4 | keyword\_filter (stage1) | `deduped_items.json` | `parsed_items.json` | 标题+前200字快速评分，**<30 分提前丢弃**，减少全文抓取量 | 中止 |
| 5 | fulltext\_extractor | `parsed_items.json` | `parsed_items.json`(原地增强) | 摘要 <300 字**或带截断尾**（省略号/「阅读原文」等）的文章抓取全文（并发 16、单请求硬截止 12s，均可在 `settings.fulltext` 调整；上限 20000 字），**含 SSRF 防护**；新增质量门禁：challenge/JS 壳页判 `challenge_page`，新正文需 ≥200 字且长于旧摘要 1.15 倍才替换（否则 `replace_rejected`）；可选 Wayback 回退（`fulltext.wayback_fallback`，默认关，经 `safe_get`）；正文清洗为**先定位正文容器、再删模板**（删除时跳过正文容器及其祖先；语义容器内若明确正文类名占 60% 以上则取内层，论坛帖子另删广告/编辑备注/附件栏），只在块级标签边界换行以免把句子切碎；看雪 `<mark class="encrypted">` / `elink@` 链接在抽取时按站点算法解码成可点击地址；**文本与结构化 HTML 共用同一棵 DOM**，自研结果明显偏短时用 trafilatura 做**第二意见**（≥300 字、≥自研 1.5 倍才采用）；**同时产出白名单净化后的结构化正文 `content_html`**（供详情页渲染，图片在报告阶段本地化）；随后执行 **5.5 正文指纹去重 + 跨周台账过滤**（SimHash，Hamming≤3，72h 窗） | 中止（单条失败仅记录状态） |
| 6 | keyword\_filter (stage2) | `parsed_items.json` | `classified_items.json` | 完整评分 + 领域分类 + 内容类型。**≥80 收录，50-79 待复核，<50 丢弃** | 中止 |
| 7 | llm\_processor | `classified_items.json` | `enhanced_items.json` | 抽取式摘要：先洗掉网页噪声（导航/署名/分享/日期/聚合壳），再摘取**最值得看的连续一段**，按句边界收尾；长度按分类分档（`summary` 段），结果附来源标记 `ai_summary_kind` | 中止 |
| 8 | translator | `enhanced_items.json` | `translated_items.json` | **仅百度翻译**（腾讯云 TMT 已失效，旧 `tencent` 配置自动归一为 `baidu`），把**非中文的标题与摘要**翻译为中文；**正文不翻译**（范围见 settings 的 `translate.fields`）；**只翻最终上屏条目**且译文落盘缓存（`data/state/translate_cache.json`），额度用完立即停止并标记 | 中止（无密钥时跳过并记录状态） |
| 9 | report\_generator | `translated_items.json` | `Security_Reports.html` + 报告清单 + 单篇正文 JSON | Jinja2 渲染**单份响应式 HTML**；只为**今天新增/待复核**条目生成单篇 `data_<edition>_item_<item_id>.json`（窗口内旧条目按其 `data_edition` 定位原文件，不重复重写），并写一份轻量 `data_<edition>_manifest.json`（id/标题/分类/来源/决策/正文哈希）；默认停写 all/review/cat 三族；首屏 `_allItems` 只内联标题/80 字预览/来源/分类/分数，评分拆解、命中词、完整摘要与正文由单篇 JSON 在选中时加载；**渲染成功后才写数据文件** | 中止（保留上一版报告） |

> **跨周发布台账**：第 5 步的指纹去重只处理本轮内容；`data/state/published_ledger.json`
> 记录报告成功生成后的已发布条目，下一周自动过滤同一 URL/同一正文的重复稿。
> 台账是持久状态，不在 `INTERMEDIATE_FILES` 清理名单里；同周重跑不会拦截（否则重跑会清空本周内容）。

## AI 增强段（可选，2026-12-16）

AI 不是第 10 步：它在第 6 步「评分分类」之后、第 7 步「摘要」之前旁路运行。评分规则、收录阈值、分类正本、抓取/解析/渲染都不改；**任何一项 AI 失败都回退规则结果，日报照常生成**。

| 能力 | 位置 | 产出 | 是否改变报告 |
|---|---|---|---|
| 摘要重写 | 第 7 步 | 更好读的摘要 + 原文证据句 | 是（只改文案） |
| 日报综述 | 第 9 步 | 3 篇精选解读 + 10 条事件 + 趋势/关注 | 是（「AI 今日要点」v2 折叠栏，默认折叠；精选 3 张卡片可原地「换一篇」，事件列表带引用，失败隐藏） |
| 灰区二审 | 6–7 步之间 | 建议收录/丢弃 + 理由 + 风险 | 是（仅待复核条目展示结论/理由/置信度，带免责标识） |
| 分类复核 | 6–7 步之间 | 建议分类 + 置信度 | 是（置信度 ≥0.75 才改，原分类保留在 `category_before_ai`；不会移入报告隐藏分类） |
| 正文质检 | 6–7 步之间 | 质量分 + 问题类型 + 证据 | 否（只标记） |
| 同事件去重 | 6–7 步之间 | 是否同一事件 + 置信度 | 是（置信度 ≥0.9 才合并，保留 `merged_items`/`merged_into`） |

**默认状态**：`ai.enabled=false`；打开后六项任务默认 `on`，不再有影子模式。分级规则：摘要与综述直接进报告；正文质检只记录；分类置信度 ≥ `category_min_confidence` 才改并保留原值；灰区二审只给建议、不改收录；去重置信度 ≥ `dedup_auto_merge` 才合并。

**模型清单与分任务路由**：后台「AI 辅助 → 🧩 模型列表」可添加/删除多个模型；每项支持 `name`、显示名、接口类型（`deepseek` 原生 / `openai` 兼容，留空沿用全局）、独立 API 地址与独立 API Key（Key 存 `config/secrets.json` 的 `ai_model_keys`，缺省回退全局地址与全局密钥）。`ai.task_models` 可为六项任务从模型清单里选模型（留空回退全局 `ai.model`）；模型名（自定义路由时附 provider/地址）进入请求体与缓存键，切模型/换端点自动不复用旧结果；账本逐任务记录实际 `model`。预算估算仍按统一 DeepSeek 保守价（不区分模型）。

**数据边界**：公开报告只允许出现 `ai_summary`、`ai_summary_kind`、`digest`，以及**待复核条目的精简 `ai_review`**（仅 `verdict` / `reason` / `confidence`，页面标「AI 审核建议 · 仅供参考」）；登录用户可在建议块旁点「采纳 / 忽略」，经 `POST /api/ai_feedback` 只追加写 `data/state/ai_feedback.jsonl`，未登录只读、不显示按钮。完整 `evidence` / `risk` 与 `ai_category`、`content_quality`、`dedup_ai` 只写 `classified_items.json` 与后台状态，绝不进 `reports/`。分类复核在置信度达标时可直接改 `category` 字段，原值保留在 `category_before_ai`。发给模型的内容只有标题、摘要/净化正文、候选分类、来源名；不送 URL、评分、阈值、密钥与原始 HTML。

**成本与预算**：按 DeepSeek 2026-12-14 定价、空闲时段、缓存未命中和 1.15 余量估算，六项全开约 **¥0.65/天**；`ai.daily_budget_yuan` 是硬上限（默认 ¥3），达到 80% 后台标黄，100% 自动停 AI、管道继续。**所有模型共用这一统一保守价估算**（`budget.cost_yuan()` 不按模型区分），接入更贵模型时应自行调低日预算。结果按「任务 + 提示词版本 + 模型 + 内容哈希」缓存 30 天，`--skip-fetch` 重跑几乎全部命中。

**运行账本**：每次管道结束把六项任务的候选/调用/采纳（含分类改动数）/回退/失败、本轮花费、耗时、实际模型、提示词版本与错误摘要汇成一份账本，写入 `data/state/ai_run_latest.json`；`data/state/ai_runs.jsonl` 保留最近 90 次。后台「AI 辅助」页顶部直接展示本次运行、近 7 次与异常，接口 `GET /api/config/ai_run_report` 只读。账本写入失败不影响日报。`changed` 只对分类复核有意义（实际改分类的条数），其他任务恒为 0；digest 的 `candidates` 是本次输入的收录条目数。

**启用方式**：在后台「🔑 接口与密钥」页填写全局 API Key 与 API 地址（也可写 `.env`），在「AI 辅助」页把 `ai.enabled` 改为 `true` 即可；需要接入其他厂商时，在「AI 辅助 → 🧩 模型列表」添加模型并填写其接口类型/API 地址/Key（留空项回退全局）。**密钥只写 `config/secrets.json`（全局字段或 `ai_model_keys`）或 `.env`，绝不写进 `settings.json`**。后台保存的密钥优先于 `.env` 同名变量。

**提示词在线编辑**：后台「AI 辅助」页的「✍️ 任务提示词」卡片可分别编辑六项任务的系统提示词；保存后下一次 AI 调用即生效，该任务版本自动 +1（缓存键含版本，旧结果自动失效），并可一键回滚上一版。覆盖值存 `data/state/ai_prompts.json`（不随部署包覆盖）；代码默认值仍在 `pipeline/ai/prompts.py`，删除该文件即全部回到默认。

### 评分机制

评分引擎 `scorer.py` 采用「词级加权 + 位置加成 + 分类梯度」模型：

- **三级权重**：强(30分) / 中(15分) / 弱(5分)
- **位置加成**：标题 ×2，前200字 ×1.5，正文 ×1，尾部 ×0.5（同一关键词取最高加成，只计一次）
- **分类梯度（pairing_rules）**：某分类内命中强词则中/弱词按 100% 计入（tier_a）；
  仅有核心中词为 60%/30%（tier_b）；≥2 个普通中词为 50%/20%（tier_c）；
  否则中弱词不计分（tier_d）。**同一关键词被标注到多个分类时只计一次**，
  取其所属分类中最高的梯度系数
- **分类推断**：用评分阶段的 `cat_details`（强词锚点 + 梯度折扣，已排除 `standalone_score: false` 的伞形词）确定主题，**不数命中词个数**；同分时优先标题命中的分类，冠军是 ② 而标题明确指向其他分类时按标题改判（详见 `scorer.py::_classify`）
- **内容类型**：从命中关键词与全文模式推断，实际取值为
  `漏洞披露` / `攻击活动报告` / `工具发布` / `行业分析` / `法规/标准发布` /
  `研究报告/白皮书` / `综合`
- **负向过滤**：命中行业排除词（安全生产、食品安全等传统行业）且无强词时，总分封顶 29
- **读者画像（新增）**：关键词分之上再叠加主题权重、深度分、信源权威度与商业噪声惩罚，
  得到 `relevance_score`，用于收录判定与同一天内的展示次序。详见下节。

#### 读者画像（2026-11-09）

关键词分只能回答「像不像安全内容」，回答不了「值不值得架构师读」。因此在
`relevance_score` 中叠加四个信号：

| 信号 | 作用 | 配置位置 |
|---|---|---|
| 主题权重 | 架构/漏洞优先，产业/商业靠后 | `scoring_keywords.json` 的 `category_weights` |
| 深度分 | CVE/利用链/根因/代码/基准/架构取舍等证据加分 | 代码内置规则 + `quality.depth_bonus_max` |
| 信源权威 | S/A/B/C 四级，官方与一线研究优先 | `settings.json` 的 `quality.source_tiers` |
| 商业噪声 | Gartner/榜单/融资/发布会/产品发布、企业通讯降权或封顶 | `scoring_keywords.json` 的 `commercial_filters` |

最终分数：`关键词分 × 主题权重 × 信源系数 × 内容类型系数 + 深度加分 − 商业惩罚 − 系列惩罚`。

- 伞形大词（`网络安全`、`SOC`、`SIEM`、`SASE`、`XDR` 等）在 `ambiguity_rules` 里标为
  `standalone_score: false`：仍参与分类，但不再单独计分，避免厂商稿靠产品名词堆到收录线。
- 标题以 `Introducing/发布/推出/上线/Marketplace` 开头且深度不足的发布稿，相关性封顶 45，
  不会仅凭产品名词进入收录。
- 报告在每个主题分组内按发布时间倒序（同日按相关性分降序）；顶部筛选条分「范围（收录/收藏/待复核）+ 主题（全部 + 6 类）」两行，筛选状态记录在地址 `?v=&c=`（⑦ 商业动态隐藏），正文按单篇 JSON 按需加载（分类 JSON 仅在过渡期作旧页面兜底）。
  单信源每周最多 3 条，同一系列每周最多 1 条。

#### 两个分数：门槛分与证据强度

- `confidence_score`：**截顶到 100**，用于与阈值比较（语义是"达到门槛"）
- `raw_score`：**不截顶**的原始证据强度，用于选文排序与同一天内的展示次序

> 为什么需要两个：阈值 80 下大量条目截顶后同为 100 分（实测约占收录的 78%），
> 分数无法区分条目之间的强弱；选文与同一天内的次序仍按 `raw_score` 降序，
> 列表整体则按发布时间倒序，并在详情栏于超过满分时额外标注「证据强度」。

#### 阈值（`config/scoring_keywords.json` 的 `thresholds`）

| 键 | 当前值 | 含义 |
|---|---|---|
| `accept_threshold` | 80 | ≥ 此分收录 |
| `review_threshold` | 50 | ≥ 此分为待复核，低于则丢弃 |
| `stage1_drop_below` | 30 | 阶段1 预筛低于此分提前丢弃（不做全文抓取） |
| `min_strong_for_accept` | **0（关闭）** | >0 时要求至少命中 N 个强特征词才可收录 |

> `min_strong_for_accept` 默认关闭。2026-10-08 用真实数据实测取 2 时，会把
> 「Citrix 警告 NetScaler 漏洞正被在野利用」这类只命中 1 个强词的安全要闻一并
> 降级 —— 因为强词表以 AI 话题词为主，`vulnerability`/`exploit`/`ransomware`
> 等经典安全事件词大多在中词层。启用前请用真实数据回归确认不误伤。

#### 内容封顶（`config/scoring_keywords.json` 的 `content_caps`）

命中即封顶的硬规则，用于"分数结构上就不可能被阈值拦住"的稿件类型：

| 键 | 说明 |
|---|---|
| `enabled` | 总开关 |
| `keep_patterns[]` | 豁免白名单，**先于所有规则生效**：命中任一条即不封顶（AI/LLM、Agent、周报资讯、红队/攻防/C2/方法论、政策法规、厂商资质、benchmark 等） |
| `rules[].name` | 规则名（会显示在详情页「入选依据」里） |
| `rules[].cap` | 封顶分。取 51~79 时条目落入「待复核」（仍可见）；低于 50 则直接丢弃，报告里一条都看不到。当前一律 45 |
| `rules[].patterns` | **只匹配标题**的关键词（正文里顺带提一句不算） |
| `rules[].regex` | 可选，默认 `false`。为 `true` 时 `patterns` / `exclude_patterns` 按正则编译，否则按字面量转义 |
| `rules[].exclude_patterns` | 可选。命中任一条即**豁免**本规则（只豁免本条，后续规则继续比对） |

当前共 4 条规则（2026-11-16 按用户选文口径重写），**均封顶 45**——低于复核线 50，
命中即丢弃，既不进主榜也不进「待复核」（用户明确要求“不关注的直接丢弃”）：

| 规则 | 命中条件（标题） |
|---|---|
| 漏洞通告/补丁/复现 | 漏洞、CVE 编号、补丁、修复、零日、RCE、PoC、复现、利用分析、advisory、patch、vulnerability、flaw、exploit、security bulletin |
| 勒索软件事件 | 勒索、ransomware、ransom、LockBit、麒麟、Rhysida、Cerber 等 |
| 恶意软件/钓鱼/挖矿 | 恶意软件、木马、钓鱼、后门、挖矿、病毒、蠕虫、僵尸网络、投毒、malware、phishing、malicious、trojan、botnet、spyware、rootkit、infostealer、crypto-mining 等 |
| 数据泄露/攻击事件 | 泄露、攻击、入侵、遭、瘫痪、事件、breach、leak、hack、compromised、stolen、exfiltrat、incident、DDoS、sabotage、attack 等 |

**白名单 `keep_patterns`（关键）**：用户要留的题材和不想要的题材会共用同一批词——
典型是「AI 只改动 7 个神经元，就能埋下隐藏后门」命中“后门”但属于 AI 安全研究。
因此命中白名单即豁免全部封顶：AI/LLM、Agent、大模型/智能体、提示注入/越狱/神经元、
主流模型名、微调、MCP、编码代理、机器学习/神经网络、周报资讯（周报/一周/牛览/安全419/
盘点/速览）、攻防方法与工具（红队/攻防/C2/武器化/方法论/审计/防御 + 英文 red team、
pentest、threat hunt、detection engineering、hardening、attack surface）、政策法规标准、
厂商资质（获评/证书/榜单）、benchmark/基准。

**英文词必须单独写**：评分（step 6）跑在翻译（step 8）之前，`content_caps` 看到的是
原始英文标题；只写中文词会让英文来稿整类漏网（发布后发现滚动库里残留 10 条英文
“漏洞/恶意软件”稿，因为中文标题是后来才生成的）。改规则时中英文都要补，
`scripts/scoring_golden_test.py` 的样本也包含英文案例。

白名单是“宁可放过”的对冲：少数带 AI 字样的勒索/泄露稿会留在榜上
（如「AI 将改变勒索软件策略」），这是刻意取舍——误杀 AI 安全内容的代价更高。
若要把封顶改成“进了待复核让人工判断”，把 `cap` 提到 51~79 即可，不必改代码。

#### 入选依据（`score_breakdown`）

每条收录/待复核条目都会持久化 `score_breakdown`，详情面板据此展示「入选依据」：
关键词分、主题权重、信源权威系数、技术深度加分、商业噪声扣分、系列稿扣分、
发布稿封顶/内容封顶/权威保底是否生效、最终相关性分与收录线。这样读者不必面对一个
无法解释的 100 分，运营也能快速判断“某条为什么被收录/被降权”。

#### 评分回归（`scripts/scoring_golden_test.py`）

改评分、词表、主题权重前先跑：

```powershell
python scripts/scoring_golden_test.py            # 对比固定样本的决策与顺序
python scripts/scoring_golden_test.py --update   # 仅在人工确认后重写快照
```

样本覆盖 KEV 漏洞、厂商发布稿、奖项稿、融资稿、政策、AI 安全、系列周报等；
断言的是**决策**与**相对顺序**，不要求精确分数。快照里的 `raw_score` 允许
±12 漂移，超过会提示人工检查。

评分关键词配置位于 `config/scoring_keywords.json`；后台不再提供可视化编辑，改完必须跑评分 golden 与分类回归。

#### 分类与报告产物回归（阶段 0 安全网）

改分类器、报告生成或数据层前先跑：

```powershell
python scripts/classification_regression.py      # 50 条冻结人工标注，44/50=88% 为基线
python scripts/summary_regression.py             # 75 条摘要冻结样本，逐条比对 ai_summary/kind
python -m unittest tests.test_report_diff tests.test_fetcher_schedule tests.test_config_sources_form `
  tests.test_api_server tests.test_config_cli tests.test_feed_cache tests.test_safe_get_timeout `
  tests.test_fulltext_extract tests.test_feed_xml tests.test_ai_infra tests.test_ai_backend `
  tests.test_credentials tests.test_ai_prompts tests.test_config_translate_tab `
  tests.test_insights tests.test_report_search -v
python scripts/report_diff.py write --reports reports --out after.json
python scripts/report_diff.py compare `
  --old tests/fixtures/replay_2026-12-10_manifest.json `
  --new after.json
```

对比的是上屏/待复核集合、每条标题/分类/来源/分数/摘要/正文文字、页面内嵌数据与
产物族清单；默认忽略图片标签差异（图片受网络影响），产物数量变化只告警。
完整运行快照可用 `scripts/freeze_snapshot.py` 冻结，用 `scripts/replay_report.py`
在隔离目录确定性重放。每次运行还会在 `data/pipeline_run.json` 写 `audit` 段
（运行 ID、输入哈希、报告期间输入是否变化、入选/滚动/待复核 ID 对账）。细节与
阶段 1 准入条件见 [架构精简阶段 0](docs/architecture-slimming-phase0.md)。

---

## 响应式与移动阅读

报告只有一份 HTML：桌面端为双栏工作台，窄屏（≤960px）由 CSS 隐藏详情栏并切换为单栏列表 + 全屏阅读层：

```
移动端不再保留独立的「安全简报」顶栏；筛选条（范围 + 主题两行）吸顶，列表下滑时固定在屏幕最顶端。

文章列表（单栏）
  └─ 点击文章 → 全屏阅读层（标题、摘要、正文、评分依据）
      └─ 正文末尾：阅读原文（新标签页打开原站看全文）
      └─ 底部固定：收藏 / 标记 / 返回
          └─ 手机系统返回键直接回到列表（pushState + popstate）
```

核心技术细节：
- **单一文件**：不再生成 `Security_Reports_mobile.html`，也无 UA 分流；旧 `_mobile.html` 链接在后台会 302 到同一份报告
- **后台入口**：报告页右上角（主题按钮右侧）有齿轮按钮，新标签页打开后台；线上直达 `/admin/`（安全馆统一登录），本机 `python app.py server 8090` 打开的页面直达 `/config.html`；地址按页面路径运行时判断，不写死
- **按需加载**：列表只内联标题/摘要等短字段，正文在选中后通过 `fetch('/reports/data_<item.ed>_item_<id>.json')` 动态加载（单篇约 20KB，`item.ed` 是该条单篇文件所在日期版本）；旧归档页里的分类 JSON 仍可作缓存兜底
- **列表日期与 `new` 标记**：移动端列表行尾显示 `M.D` 日期（如 `11.21`，与桌面同一列）；当日新增条目（`first_seen` 等于报告日）在来源名前显示 `new` 徽标，桌面版一致；该标记由 `report_generator.build_brief_items()` 渲染时派生，不写入滚动库
- **单篇文件拆分**：`report_generator.py` 只给当天新增/待复核条目写 `data_<edition>_item_<item_id>.json`，窗口内旧条目沿用各自版本的文件（`item.ed`），不每天重写 140 份正文；另写一份轻量 manifest 供保留期与运行审计核对条目集合
- **预压缩**：HTML 与 manifest 生成 `.gz` 版本；单篇文件不生成 `.gz`，由 Caddy 在传输层压缩
- **7 天过渡开关**：旧浏览器缓存页可能仍按分类 JSON 懒加载；需要兜底时在 `.env` 设 `REPORT_LEGACY_DATA=1`，会额外写 all/review/cat。过渡期结束（建议 7 天）后删除该分支与模板里的 `_loadCatDetail` 兜底
- **滚动库瘦身**：`data/state/rolling_items.json` 只存展示字段，`content_html` / `full_body` 等大字段不再入库；正文仍由单篇 JSON 提供
- **站内搜索**：筛选条顶部输入框，在首屏已内联的标题/80 字预览/来源/分类/日期/分数上做**纯内存**过滤（不请求后端、不扩大接口面）。语法：`源:内参`、`类:AI`、`分:>100`、`after:2026-12-20`、`before:2026-12-01`、`"短语"`、`-排除`，多个条件为 AND；`/` 或 `Ctrl/⌘+K` 聚焦，`Esc` 清空；状态写入 `?q=`，与 `?v=&c=` 共存

---

## 文章收藏

周报详情页提供「☆ 收藏」按钮；收藏后可在 `/bookmarks` 统一查看。收藏与周报生产链路完全解耦：

- **完整快照**：标题、摘要、正文 HTML、纯文本正文与图片副本都存进 `data/favorites/`，不依赖每周被覆盖的 `reports/data_*.json`；原文失效或图片过期也能回看。
- **独立目录**：一篇收藏一个 JSON（`<链接哈希>.json`），图片副本在 `data/favorites/assets/<id>/`；周报每轮只清理固定中间文件，不会动收藏目录。
- **自动标签**：按「主题分类短名 → CVE 编号 → 领域词表 → 具体命中关键词 → 内容类型」生成，最多 6 个；规则在 `config/favorite_tags.json`，可人工调整。
- **可编辑**：收藏页支持增删标签、写备注（失焦自动保存）、按标签筛选、关键词搜索、删除与导出 Markdown / JSON。
- **安全**：本机后台使用 Basic Auth；生产后台经 Caddy `/admin/*` 走安全馆登录（hub-auth），后端只监听回环 8094。正文入库前用 `sanitize_fragment()` 白名单再净化；图片经专用接口读取并校验路径，不直接暴露目录。

收藏接口（均需登录；写操作要求 `X-Requested-With: XMLHttpRequest` 同源头）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/favorites` | 清单与标签统计 |
| GET | `/api/favorites/<id>` | 单篇完整快照 |
| POST | `/api/favorites` | 新增收藏（服务端净化、自动标签、复制图片） |
| PUT | `/api/favorites/<id>` | 修改标签 / 备注 |
| DELETE | `/api/favorites/<id>` | 删除收藏 |
| GET | `/api/favorites/assets/<id>/<file>` | 收藏图片副本 |
| GET | `/api/favorites/export?format=md\|json` | 导出全部收藏 |

> 收藏只存服务器端，`data/` 已 gitignored；升级部署会保留 `data/`，仍建议定期用 JSON 导出做备份。

---

## 选文标注

阅读时顺手标注"这条该不该收"，为**调规则**积累可复盘的人判证据。完整说明见
[docs/annotations.md](docs/annotations.md)。

- **入口**：登录后打开报告页即显示，无需 URL 参数（`?annotate=0` 可临时关闭）
- **不改报告**：标注只是证据，不会把条目撤下或置顶，当天报告不受影响
- **5 个原因**：AI 空泛、太浅/无新增、信源噪音、漏洞详情不关注，外加「其他」自由填写
  （每个具体原因都对应一个可调项：伞形词规则、深度加分、信源等级、`content_caps` 封顶……）
- **历史原因**：商业稿/非安全/重复/过时已停止新写入，但旧记录仍按中文名回显
- **随行快照**：`data/state/annotations/annotations-YYYY-MM.jsonl` 只追加不改写，
  撤销也写事件；报告数据 14 天清理后仍能复盘

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/annotations` | 生效标注 + 原因表 + 旧原因中文名 + 当天计数 |
| POST | `/api/annotations` | 新增标注（`accept` / `reject` / `clear`） |
| GET | `/api/annotations/export?month=YYYY-MM` | 导出 JSONL |

### 标注与 AI 反馈洞察看板（只读）

后台侧栏「📊 标注洞察」聚合 `data/state/` 现有流水，不新增写入面：

- **标注**：原始/有效计数、采纳/拒绝、原因分布（含每个原因对应的可调旋钮）、信源/主题分布、近 14 天趋势、其他原因备注、最近标注（含快照标题/来源）；
- **AI 反馈**：`ai_feedback.jsonl` 的采纳/忽略分布、按 AI 结论统计与采纳率、近 14 天趋势、最近记录；
- **AI 运行**：最近一次运行、任务累计（调用/采纳/失败/花费）与模型累计，均来自运行账本；
- 接口 `GET /api/config/insights`（需登录，非公开白名单），聚合逻辑在 `pipeline/insights.py`；缺失或损坏的文件按空处理，**不创建文件、不写配置、不参与管道**。

---

## 配置参考

### 信源配置 (`config/source_config.yaml`)

每个信源真实使用的字段（RSS / API / Scraper 通用）：

```yaml
- name: "安全内参"                   # 显示名称（必填，唯一）
  group: "国内信源"                   # 信源分组，用于健康告警
  url: "https://example.com/rss"     # 抓取地址（必填，仅支持 http/https）
  type: rss                          # rss / api / scraper
  language: zh                       # en / zh / fr / hr ...（仅作标记，翻译按内容判断）
  enabled: true                      # 是否启用
  schedule: weekly                   # 可选；weekly = 观察名单，距上次成功满 7 天才再抓
  note: "备注"                        # 可选备注
  user_agent: "FeedFetcher-Google; (+http://www.google.com/feedfetcher.html)"
                                     # 可选；逐源指定首轮 UA。部分站点只放行
                                     #   特定阅读器 UA，且超时不会触发换 UA 重试
  ssl_verify: false                  # 可选，关闭 TLS 证书校验（有中间人风险，慎用）
  timeout: 60                        # 可选，单源请求超时秒数（默认 30，上限 300）；
                                     #   公众号全文 RSS 等大体积源需要放宽
  fulltext: false                    # 可选，false = 正文不可得（如 Cloudflare 全站 403），
                                     #   step 5 跳过正文抓取，只用标题+RSS 摘要
  content_selector: "#detail > div.detail"
                                     # 可选，正文页 CSS 选择器；站点模板特殊时用它精确
                                     #   圈定正文区域，未配置则走通用容器选择
  title_exclude: ["CVE"]             # 可选，标题命中任一条**正则**（忽略大小写）就丢弃，
                                     #   在解析阶段生效：不占关键词/配额、不进待复核
  pass_through:                      # 可选，关注源直采（不占 80 分线，只进「待复核」）
    enabled: true
    target: review                   # 目前仅支持 review
    max_items: 6                     # 每期每源最多几条
    sections: [cybersecurity-operations, cyber-risk]   # 按 URL 路径栏目
    keywords: [AI, LLM, CISO]        # ASCII 按词边界匹配，中文按子串
  api_platform: github_repo          # 仅 API 类型：github / github_repo / arxiv /
                                     #   semantic_scholar / ietf / mitre_attack / secrss / wordpress
  scraper_config:                    # 仅 Scraper 类型：CSS 选择器
    article_selector: "article"
    title_selector: "h2 a"
    summary_selector: "p"
    date_selector: "time"
    link_selector: "a"
    link_base: "https://example.com"
```

> **信源归档与观察名单**：44 个历史停用源已整块移到
> `config/sources_retired.yaml`（保留原文与启用注释，不参与抓取，不要删除）。
> 30 天台账零发布的源保留在主配置，加 `schedule: weekly` 后距上次成功满 7 天才抓；
> 2026-12-12 按实测产出调整：CIS/MS-ISAC、ZDI、Krebs、Troy Hunt、Exploit-DB 停用（内容属
> “不关注四类”且窗口内 0 条），10 个每日源（Sophos/Varonis/ESET/Okta/Praetorian/Sekoia/
> Palo Alto/NIST/WithSecure/安天）降为周更；16 个长期失败、停更或口径冲突源改为 `enabled: false` 留档。
>
> `date_selector` 取到的是相对时间（「20 小时前」「2 天前」「刚刚」）时，
> `pipeline/utils/scraper.py` 会先转成 ISO 时间再交给下游；转不了的文本原样传递，
> 由日期归一环节置空（不丢条目）。

> **按信源指定正文区域**（`content_selector`）：通用抽取按“文本量最大且≥90%”
> 选容器，短文章遇上大段侧栏时会选中“正文+侧栏”的外层，把热门文章列表、
> 面包屑一并带进正文（2026-12-15 数世咨询实测 13 篇里 11 篇中招）。
> 给该源配上正文选择器即可精确圈定，不影响其他信源；选择器未命中时自动回退到通用规则。
>
> `pass_through` 的设计背景：正文拿不到、摘要只有一两句的观点/访谈稿，
> 在关键词体系里天然拿不到分，会在 stage1 的 30 分线被丢弃。
> 这类源按「栏目 + 关键词」直采到「待复核」等人工过目，主榜阈值与词表完全不动；
> 商业惩罚 ≥30 的发布稿/软文不入选。

> 未写 `api_platform` 的 API 信源会按信源名自动回补平台（见
> `pipeline/steps/fetcher.py` 的 `SOURCE_NAME_PLATFORMS`），以便正确带上
> `GITHUB_TOKEN` / `SCHOLAR_API_KEY`。
>
> 2026-12-11 新增两种取数兜底：RSS 地址返回 HTML 的站点优先改用官网列表页
> `type: scraper`（如 IAPP、Trend Micro Research）；WordPress 站点可用
> `/wp-json/wp/v2/posts?per_page=20` + `type: api` + `api_platform: wordpress`
> （如绿盟科技博客），由"wordpress"解析器把 REST JSON 转成统一条目。
> **逐源 UA**：`user_agent` 在首轮请求即生效，不会等到失败重试才换 UA。
> ZDI 的 `/rss/published/` 能正常抓取，但内容全是 `ZDI-xx-xxxx` 漏洞通告，
> 按选文口径用 `title_exclude: ['^ZDI-\d{2}-\d{4}']` 在解析阶段过滤。

### 接口与密钥（后台统一填写）

管理后台「🔑 接口与密钥」页集中管理所有外部接口凭证，保存到本机
`config/secrets.json`（gitignored、权限 600），页面只显示「已配置 / 未配置」，
**不回显明文**。

| 分组 | 字段 | 用途 |
|---|---|---|
| AI | 全局 DeepSeek API Key、默认 API 地址；模型专属 Key 在「AI 辅助 → 模型列表」填写 | AI 增强段；全局地址写入 `settings.ai.base_url`，模型专属 Key 写入 `secrets.json` 的 `ai_model_keys` |
| 翻译 | 百度 APPID / 密钥 | 唯一翻译渠道（腾讯云 TMT 已失效并清理） |
| 可选 API | Semantic Scholar API Key、GitHub Token | 提高接口频率限制，不填也能运行 |

规则：输入框留空表示保持原值；「清除」只删 `secrets.json` 里的值，`.env` 同名变量仍可回退；
「从 .env 导入已有密钥」可一键把环境变量迁移到后台管理。**后台保存的密钥优先于 `.env` 同名变量**，
保存后下一次管道运行生效，不需要重启后台。

相关接口：`GET /api/config/credentials`（只回状态，含 `ai_model_keys` 模型密钥是否已配置）、
`PUT /api/config/credentials`（`values` / `clear`，以及 `ai_model_keys` / `clear_ai_model_keys`）、
`POST /api/config/credentials/import_env`（仅返回导入了哪些字段）。
`POST /api/config/ai_test` 可带 `{"model":"模型名"}` 测试指定模型。模型专属 Key 与全局一样只返回配置状态、不回显明文；清除后回退全局密钥。

### 设置 (`config/settings.json`)

只保存非敏感项：去重阈值与天数、翻译超时与**翻译范围**、摘要长度分档、日更滚动窗口（`report.rolling`）与保留期。**分类定义已拆到独立正本 `config/categories.json`，不再写在这里。**

> **密钥一律不写入此文件。** 百度 / DeepSeek / Semantic Scholar /
> GitHub 的密钥统一在后台「🔑 接口与密钥」页填写，写入 `config/secrets.json`；
> 模型专属 Key 也存于 `secrets.json` 的 `ai_model_keys`，不写 settings。
> 也兼容 `.env` 环境变量。后台保存设置时会按白名单裁剪字段，未声明的键
> （含历史上的 `tencent_secret_*`）会被直接丢弃。

### 主题分类 (`config/categories.json`)

分类的**唯一正本**，评分、报告、后台排序都从这里派生：

| 字段 | 说明 |
|---|---|
| `name` | 完整分类名，**含序号前缀**（如 `① AI/LLM 安全`），评分结果与后台表单按它匹配 |
| `prefix` | 报告/后台展示用序号，`未分类` 为空 |
| `short` | 短名（数组、筛选条、收藏标签） |
| `color` | 前端主题色 |
| `report_visible` | 是否出现在报告页与筛选条；`⑦ 产业与商业动态` 为 `false`，仍参与评分、只在后台「待复核」可见 |
| `description` | 分类口径说明，供运营与后台展示 |

新增/重命名分类时同步改这一处；`settings.json` 的 `category_order` 与
`scoring_keywords.json` 的 `categories` 已删除，不要再加回去。

### 翻译范围 (`config/settings.json` 的 `translate.fields`)

默认 `["title", "ai_summary"]` —— 只翻译**标题**与报告「摘要」栏显示的抽取式摘要，
**正文（`full_body` / 被全文替换后的 `summary`）保持原文**。可选值：

| 值 | 含义 |
|---|---|
| `title` | 条目标题 |
| `ai_summary` | 报告「摘要」栏显示的抽取式摘要 |
| `summary` | 短摘要（RSS description）；开启后会把这段也翻译 |

> 该项没有后台界面控件，直接在 `config/settings.json` 修改；后台保存设置时会
> 原样保留该字段（不会被抹掉）。翻译步骤启动时会打印实际生效的范围。
>
> “是否需要翻译”按内容判断（不依赖 `language` 标记）：中文字符≥6 且占
> 非空白字符 15% 即视为已是中文。否则「Linux内核IPv4 TCP释放后重用漏洞」
> 这类中英混排标题会被送翻，接口识别出 zh→zh 后原样返回，反而被标成
> “翻译失败”。真原样返回时也按“原文已是中文”处理，并写入缓存不再白调。

### 翻译渠道 (`config/settings.json` 的 `translate.provider`)

**腾讯云 TMT 接口已失效**，系统仅保留百度翻译开放平台作为唯一渠道：
`translate.provider` 只接受 `baidu`（后台下拉也只有百度；旧配置里的 `tencent` 会被自动归一为 `baidu`）。

| 渠道 | 凭据（`config/secrets.json` 或环境变量） | 免费额度 | 限制 |
|---|---|---|---|
| 百度翻译开放平台 | `baidu_appid` / `baidu_key`（环境变量 `BAIDU_APPID` / `BAIDU_KEY`） | 标准版 5 万字符/月；**实名认证升级高级版后 100 万字符/月** | 标准版 1 QPS、单条 1000 字符；高级版 10 QPS |

> 本项目每周新增约 3 万字符（含复核条目），**标准版 5 万字符只够一周多**，
> 请务必实名升级高级版。译文缓存键带 `baidu:` 前缀，历史百度译文继续命中；
> 腾讯 SDK、`TMT_*` 环境变量与后台腾讯凭据项均已移除。

### 翻译额度控制 (`config/settings.json` 的 `translate` 段)

翻译按字符计费（百度翻译标准版 5 万字符/月，升级高级版后 100 万字符/月，超出按平台价目计费），
四个开关用来避免额度被白白消耗：

| 键 | 默认 | 作用 |
|---|---|---|
| `only_displayed` | `true` | 只翻**最终会上报告**的条目（复用 `select_display_items()` 的展示规则）；未上屏的条目不再送翻，实测可省约一半字符 |
| `cache_enabled` | `true` | 译文落盘缓存到 `data/state/translate_cache.json`，重跑不再重复计费 |
| `retry_times` | `3` | 单条失败重试次数（退避 1s/3s/7s）；额度用完、鉴权失败等不可重试错误会立即停止，不浪费调用 |
| `cache_max_entries` | `20000` | 缓存条数上限，超出后按最后使用时间保留最近的 N 条 |

> `data/state/` 与 `data/favorites/` 一样属于**跨轮持久状态**，不在
> `INTERMEDIATE_FILES` 里，开跑不会被清空。删 `data/` 时缓存一并丢失，
> 下次运行会重新计费。
>
> 翻译状态写入 `data/translation_status.json`，字段含 `status`
> （`ok` / `partial` / `unavailable` / `quota_exhausted` / `auth_failed`）、
> 本次消耗字符 `chars_used`、估算花费 `estimated_cost_yuan`、缓存命中数
> `cache_hits` 与跳过条数 `skipped_not_displayed`。

### 评分关键词 (`config/scoring_keywords.json`)

```json
{
  "强": [{"word": "CVE-2024-", "score": 30, "category": "③ 漏洞态势...", "content_type": "漏洞披露"}],
  "中": [{"word": "ransomware", "score": 15, "category": "② 威胁情报..."}],
  "弱": [{"word": "security", "score": 5}]
}
```

每个关键词可选字段：`word`(匹配词), `score`(权重), `category`(分类), `content_type`(内容类型), `region`(地域)。

### 收藏标签 (`config/favorite_tags.json`)

控制收藏时自动生成的标签，改完无需重启服务（每次收藏时读取）：

- `category_tags`：主题分类 → 标签短名；
- `topic_rules`：领域词表（勒索软件 / 供应链攻击 / 零日漏洞 / 数据泄露 等），每条 `tag` + `any` 关键词；
- `generic_keywords`：`漏洞 / 攻击 / 安全` 等泛词，不作为独立标签；
- `keyword_aliases`：把英文或别名词归一到一个标签；
- `max_tags` / `max_cve_tags` / `max_topic_tags` / `max_keyword_tags` / `max_tag_chars`：数量与长度上限。

用户手动编辑过的标签优先于自动标签，系统不会在后续收藏或重跑时覆盖。

### 全局设置 (`config/settings.json`)

```json
{
  "dedup": {
    "similarity_threshold": 75,    // 标题模糊去重阈值（0-100）
    "max_days": 7,                 // 文章过期天数
    "near_dup_hamming": 3,         // 正文 SimHash 近重复阈值（0-64，越小越严）
    "window_hours": 72,            // 近重复比对时间窗（小时）
    "ledger_ttl_days": 21,         // 发布台账保留天数（日更口径，3 周）
    "near_dup_enabled": true,      // 正文近重复合并总开关
    "ledger_enabled": true         // 跨周台账过滤总开关
  },
  "translate": {
    "provider": "baidu",          // 翻译渠道：仅 baidu（腾讯云 TMT 已失效，旧 tencent 自动归一）
    "timeout": 8,                  // 单条翻译超时（秒）
    "fields": ["title", "ai_summary"],  // 翻译范围：标题 + 摘要（正文不翻译）
    "only_displayed": true,       // 只翻最终上屏的条目（省额度）
    "cache_enabled": true,        // 译文落盘缓存（data/state/translate_cache.json）
    "retry_times": 3,             // 单条失败重试次数（额度/鉴权错误立即停止）
    "cache_max_entries": 20000    // 缓存条数上限
  },
  "summary": {
    "max_chars": 500,              // 摘要长度上限（字）
    "short_max_chars": 300,        // 下列分类单独用更短的档位
    "short_categories": ["④ 政策法规与标准框架", "⑤ 产业动态与技术趋势"],
    "min_chars": 80                // 低于此长度视为无效，退化为「原文节选」
  },
  "report": {
    "rolling": {
      "enabled": true,                // 日更滚动累加总开关
      "window_days": 14,              // 滚动窗口天数（首页只展示 first_seen 在窗口内的条目）
      "max_per_source": 0,            // 窗口内单信源最多展示条数（0 = 不限）
      "max_per_series": 0,            // 同源同系列最多展示条数（0 = 不限）
      "fresh_quota": 24,              // 新鲜度保底：最近 fresh_hours 内至少保留多少条
      "fresh_hours": 48,              // 新鲜条目时间窗（小时）
      "fresh_first": true             // 新鲜条目是否排在列表最前面
    }
  },
  "reader_profile": {
    "max_total_items": 0               // 首页最多展示条数（0 = 不限）
  },
  "quality": {
    "authority_multipliers": {"S": 1.2, "A": 1.1, "B": 1.0, "C": 0.85},
    "depth_bonus_max": 60,
    "commercial_penalty_max": 100,
    "series_penalty": 25,
    "quotas": {"max_per_source": 0}     // 当天选文/翻译的单源上限（0 = 不限）
  },
  "fetch": {
    "min_host_interval_seconds": 0.6,  // 同一主机两次请求的最小间隔（秒）
    "max_per_host_concurrency": 2,     // 同一主机并发上限（全局默认）
    "host_concurrency": {              // 按主机覆盖并发上限；公众号转码站
      "wechat2rss.xlab.app": 1         //   带宽有限，串行更稳
    },
    "feed_cache_gzip": true            // 抓取 XML 缓存 gzip 压缩（旧 .xml 自动兼容）
  },
  "fulltext": {
    "fallback_enabled": true,          // trafilatura 第二意见总开关
    "wayback_fallback": false,         // 直抓失败/挑战页/过短时经 safe_get 查 Wayback 快照（默认关）
    "timeout": 12,                     // 单请求硬截止（秒，含 DNS/连接/重定向/读取）
    "concurrency": 16                  // 全文抓取并发线程数
  },
  "images": {
    "enabled": true,                   // 正文图片本地化总开关
    "max_bytes": 5242880,              // 单张图片上限（字节）
    "max_per_article": 12,             // 单篇最多保留多少张图
    "timeout": 6,                      // 单张下载超时（秒）
    "concurrency": 8,                  // 下载并发；同一主机连续失败 3 张后本轮熔断，
                                       //   失败主机记入 data/state/image_host_failures.json（7 天）
    "retention_days": 14               // 本地图片保留天数（同时也是 retention 命令的默认值）
  }
}
```

### 日更与滚动窗口 (`config/settings.json` 的 `report.rolling` 段)

每天 08:00 跑一次管道，但报告内容不是“当天抓到的条目”，而是**近 `window_days` 天的累加结果**：

| 键 | 含义 | 默认 |
|---|---|---|
| `enabled` | 滚动累加总开关；关闭后回退为“只用本轮收录条目” | `true` |
| `window_days` | 滚动窗口天数，条目按 `first_seen`（首次出现时间）入选 | `14` |
| `max_per_source` | 窗口内单信源最多展示条数，避免高产信源霸榜；设 0 不限 | `0` |
| `max_per_series` | 同源同系列（`series_hit`）最多展示条数；设 0 不限 | `0` |
| `fresh_quota` | 新鲜度保底：先从最近 `fresh_hours` 内发布/入库的条目里按分数留出这么多条（同样受单源配额约束），剩余名额再按分数补齐；设 0 关闭 | `24` |
| `fresh_hours` | 新鲜条目时间窗（小时）；日期精度到天，按“发布日期优先、缺失时用 first_seen”判断 | `48` |
| `fresh_first` | 是否把新鲜条目排到列表最前面（同组内仍按分数降序） | `true` |

> **为什么需要新鲜度保底（2026-11-16）**：滚动窗口按分数排 120 条后，新条目（分数通常 80–110）几乎永远挤不过窗口里累积的高分旧条目。实测生产环境 2026-11-15、11-16 两天新增的 14 条收录条目**一条都没能上屏**，页面连续多天停在 11-12 附近的旧内容。保底机制保证每天至少能看到最近两天的稿件。

滚动库落盘在 `data/state/rolling_items.json`（不在开跑清理范围内）：

- 只收 `filter_decision != review` 的收录条目；同一条目再次出现时**以新快照为准，但保留最早的 `first_seen`**；
- 条目去重依次按 `item_id` → 规范化 URL → 标题三级兜底；
- 窗口外的条目不再展示，`python app.py retention` 会把对应的 `data_*.json` 与图片目录一起删掉（不备份）；
- 首页总条数由 `reader_profile.max_total_items` 控制；**当前设为 0（不限）**，14 天窗口内所有收录条目（评分 ≥ 阈值的 accepted 条目）全部上屏（2026-12-12 按用户要求放开）。

保留期与回滚：

- 默认保留 14 天（取自 `images.retention_days`，回退到 `report.rolling.window_days`），超期运行产物直接删除；
- **收藏快照（`data/favorites/`）永久保留**，不受清理影响；
- 回滚：`report.rolling.enabled=false` + 调度改回每周一次（已删数据不可恢复，回滚前先备份）。

### 摘要长度 (`config/settings.json` 的 `summary` 段)

报告「摘要」栏由 `pipeline/steps/llm_processor.py` 生成，长度与分档在这里调整：

| 键 | 含义 | 取值范围 |
|---|---|---|
| `max_chars` | 一般分类的摘要长度上限（字） | 100-2000 |
| `short_max_chars` | `short_categories` 里分类用的上限 | 100-2000 |
| `short_categories` | 使用短档位的分类名（需与 `config/categories.json` 的 `name` 一致，含序号前缀） | 字符串数组 |
| `min_chars` | 低于此长度的摘要视为无效，退化为「原文节选」 | 20-500 |

> 该项没有后台界面控件，直接改 `config/settings.json`；后台保存设置时会**原样保留**
> 这段配置（不会被抹掉）。生成摘要时会把实际生效的上限打印在运行日志里。
>
> 每条摘要还会写入来源标记 `ai_summary_kind`：`extractive`（自动提炼）、
> `fallback`（原文节选，例如原文只有寥寥几句）、`empty`（无可用文本）。
> 报告「摘要」栏右上角据此显示「自动提炼 / 原文节选」，读者不必猜这段是改写还是摘抄。

### AI 增强段 (`config/settings.json` 的 `ai` 段)

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `enabled` | `false` | 总开关；关闭时不产生任何 AI 调用 |
| `provider` / `model` | `deepseek` / `deepseek-flash` | 全局默认协议（`deepseek` 原生 / `openai` 兼容）与默认模型名 |
| `models` | `[]` | 模型清单：每项 `{name, label?, provider?, base_url?}`；后台「AI 辅助 → 模型列表」维护，单模型可覆盖协议/地址；专属 Key 存 `secrets.json` 的 `ai_model_keys` |
| `task_models` | `{}` | 按任务覆盖模型名（summary/digest/review/category/quality/dedup），从 `models` 选择；留空回退全局 `model`；模型（自定义路由时含协议/地址）进缓存键与账本 |
| `base_url` | `https://api.deepseek.com` | 全局默认 API 地址（可替换代理）；模型未单独配置时使用 |
| `thinking` | `false` | 关闭思考模式，控制输出 token |
| `temperature` | `0.2` | 非思考模式下的采样温度 |
| `timeout` / `max_retries` | `60` / `2` | 单次超时与仅对 429/5xx/网络错误的重试次数 |
| `concurrency` | `6` | 批处理并发数 |
| `daily_budget_yuan` | `3.0` | 当日硬上限；调用前预占、调用后按实际结算 |
| `max_input_chars` | `8000` | 单篇正文截断上限 |
| `cache_ttl_days` | `30` | 结果缓存有效期；0 表示不读缓存 |
| `tasks` | 六项均 `on` | 六项任务各自 `off` / `on`；旧配置里的 `shadow` 会被自动当作 `on` |
| `thresholds.review_min/max` | `50` / `85` | 灰区二审分数带 |
| `thresholds.quality_mark_below` | `70` | 正文质检低于此分进后台抽查队列 |
| `thresholds.category_min_confidence` | `0.75` | 分类复核自动改分类所需置信度 |
| `thresholds.dedup_auto_merge` | `0.9` | 自动合并所需置信度 |
| `thresholds.dedup_max_pairs` | `150` | 每日最多比较的边界对数 |

> **AI 摘要不设字数上限**：`validate_summary` 只校验完整句、套话、URL、证据句与数字事实，不再因超长回退；
> 提示词要求“长度按内容需要”。数字校验会把 `December 16` ↔ `12月16日`、`$58 million` ↔ `5800万`、
> `Seventy-three percent` ↔ `73%` 这类英译中写法视为等价，原文中确实不存在的数字仍会被拒绝。
>
> **正文质检的 score 方向**：`100` = 正文干净完整，`0` = 基本不可用；输入因 8000 字上限被截断时
> 会传 `article_truncated=true`，提示词明确不把输入截断算作正文 `truncated`。质检固定 `temperature=0`，
> 同一篇正文的分数应可复现。

翻译本期不接 AI：`pipeline/steps/translator.py` 仅保留百度渠道，`ai.tasks` 中没有翻译项。

### 正文清洗（步骤 5，`pipeline/steps/fulltext_extractor.py`）

摘要不足 300 字的文章会去抓原始网页，从导航/广告/评论框里认出真正的正文。清洗结果
直接决定**报告右栏「正文」栏读者看到的内容**，同时也是自动摘要的输入。规则：

| 环节 | 做法 | 为什么 |
|---|---|---|
| 定位正文 | 语义标签（`article`/`main`/`itemprop`）与常见正文类名全部参评，取「文本量达最大值 90% 以上者里 **HTML 最紧凑**的那个」 | 原先取第一个 `<article>` 就返回，页面里有多个文章小卡片时会抓错；只按"文本密度"打分又会偏爱又小又密的卡片 |
| 删模板 | **先定位正文，再删**；删除任何元素前，先看它是不是正文容器或其祖先，是就跳过 | 这是"模板选择器误伤正文"的根治手段：实测 `[class*="sidebar"]` 会命中 WordPress 给整页加的 `no-sidebar`，把 47,518 字正文删成 363 字 |
| 换行 | 只在块级标签（段落/标题/列表/表格行…）边界换行，内联标签之间不插换行 | 原先按**每个文本节点**换行，加粗/链接/行内代码会把一句话切成十几段；报告正文按换行分段，读者看到的就是碎句 |
| 行级过滤 | 分两档：整行即模板的（版权/登录/订阅/来源/标签/裸域名/时间元信息…）任何长度都丢；含"搜索、评论、订阅"等词的**只在短行（≤60 字）**时丢 | 长句里出现这些词属正常内容。实测把阈值放宽到 80 字，会把正常内容句一起删掉 |
| 重复收敛 | 同页重复 ≥3 次的整行只留一条；**同一行内连续重复 ≥3 次的短语**也收敛成一条 | 部分论坛把登录墙提示放在十几个行内 span 里重复，块级换行不会拆开它们，按整行比对抓不到 |

> 已知取舍：少数站点会在正文前残留一两行分类面包屑（如「分类：智能体安全」），
> 个别站点还会残留站内标签词（如 `Agent` / `AI` / `安全`，实测 102 篇中 2 篇）。
> 这两类都是站方给的分类信息，**没有再追加规则去清**——继续加规则的边际收益在下降、
> 误删正文的风险在上升。注意面包屑删除后个别条目的**分类**可能变化（评分不受影响）：
> 实测 163 条中 1 条因此从「① AI/LLM 安全」落到「④ 政策法规与标准框架」。

**改清洗逻辑后怎么做回归**（工作脚本在 `Output/文章清洗优化/Temp/`，gitignored）：

```bash
python Output/文章清洗优化/Temp/cache_html.py          # 1. 把真实页面缓存为固定基准
python Output/文章清洗优化/Temp/compare.py --old <改动前的备份>   # 2. 噪音行/行长/耗时
python Output/文章清洗优化/Temp/diff2.py 0 1 2 ...     # 3. 逐行核对被删内容有没有误伤正文
python Output/文章清洗优化/Temp/scoring_regression.py  # 4. 同一份 HTML 下评分与收录判定 A/B
```

第 3 步必须**逐行看**"旧版有、新版没有"的内容，确认删掉的都是导航/相关文章/作者简介/
聚合器元信息；第 4 步必须确认**没有条目被移出「收录」**。

### 正文结构化与图片本地化（步骤 5 / 9）

报告详情页原先只展示纯文本：标题层级、列表、代码块、表格在抽取阶段就丢了，图片也不存在，
模板只能按句号硬分段，读者看到的是“排版碎、没图”的正文。现在改为：

| 环节 | 做法 | 为什么 |
|---|---|---|
| 结构化抽取 | 复用“定位正文 → 去模板”的结果，序列化为 HTML；自研结果偏短或明显缺图时用 trafilatura 的 HTML 输出兜底 | 与纯文本链路共用同一套容器选择规则，不维护两套正文识别逻辑 |
| 白名单净化 | 只保留 `h1-h6/p/ul/ol/li/blockquote/pre/code/table/figure/img/a/strong/em/br/hr` 等语义标签；属性只留 `a[href]`、`img[src/alt/title]`、`td/th[colspan/rowspan]` | 正文来自外部网站，而报告页与后台配置接口同源；不净化就等于把 `/api/config/*` 写接口交给外部内容方 |
| 危险内容 | 剔除 `script/style/iframe/form/svg/video`、所有 `on*` 事件属性、`javascript:` 链接；`.svg` 图片与 1×1 跟踪像素直接丢弃 | SVG 可内嵌脚本；跟踪像素会泄漏读者 IP |
| 图片本地化 | 只对最终展示的条目下载正文图片，存 `reports/assets/img/<item_id>/`，正文改写为站内绝对路径 `/reports/assets/img/...`；单图 ≤5MB、单图超时 8s、单篇 ≤12 张，并发 8；`safe_get(total_timeout=8)` 对 DNS/连接/逐块读取做整体硬截止；日志输出图片步骤与下载耗时 | 热链图片会 404/被防盗链，离线打开与后续导出都不可用；不给被过滤掉的文章白下载。httpx 分阶段超时挡不住慢速滴流与多地址连接重试，必须整体硬截止 |
| 失败兜底 | 下载失败的图片保留原始 URL（带 `referrerpolicy=no-referrer`），前端 `onerror` 隐藏裂图 | 图片是锦上添花，单张失败不能阻断报告生成 |
| 清理 | 按 `images.retention_days` 清理过期图片目录，当前条目引用的目录始终保留 | 避免磁盘无限增长 |

配套约束：

- `content_html` **只用于展示**；评分、摘要、正文指纹仍走纯文本（`summary` / `full_body`），行为与改动前一致。
- 文本与 HTML 共用一次 `BeautifulSoup(html, "lxml")` 解析；2026-12-11 用 9 个真实站点页面逐字节回归，文本/HTML 长度、哈希与策略标签完全一致，单页解析耗时约 261ms→186ms。
- 渲染时优先用 `content_html`，为空（未抓到全文）才回退到旧的纯文本分段。
- 报告页加了 CSP：`img-src` 限定 `self/https/http/data`，`object-src 'none'`，作为净化之外的第二道保险。
- 移动端同样渲染结构化正文，表格在小屏可横向滚动。
- 图片目录与 `item_id`（规范化 URL 的 sha1 前 16 位）绑定，同一篇文章重跑不会重复下载。

### 摘要质量回归（`scripts/summary_quality_report.py`）

改动摘要逻辑后，用最近一次真实运行的产物做前后对比（**不要只看总数，要逐条看**）：

```bash
python scripts/summary_quality_report.py                      # 体检当前产物
python scripts/summary_quality_report.py 改前.json 改后.json   # 对比（含逐条差异样例）
```

输出半句截断率、网页噪声率、英文句子粘连处数、摘要与正文栏重复率、长度分布与来源标记分布。

## 环境变量

支持从项目根目录 `.env` 文件加载，也支持直接设置系统环境变量。

| 变量 | 用途 | 必填 |
|------|------|------|
| `BAIDU_APPID` | 百度翻译开放平台 APP ID（唯一翻译渠道） | 否（可在后台填写） |
| `BAIDU_KEY` | 百度翻译开放平台密钥 | 否（可在后台填写） |
| `CONFIG_USERNAME` | 管理后台 HTTP Basic Auth 用户名 | 否（留空不启用认证） |
| `CONFIG_PASSWORD` | 管理后台 HTTP Basic Auth 密码 | 否（留空不启用认证） |
| `SCHOLAR_API_KEY` | Semantic Scholar API 密钥 | 否（可在后台填写） |
| `GITHUB_TOKEN` | GitHub Personal Access Token | 否（可在后台填写） |
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥（AI 增强段） | 否（可在后台填写） |
| `DEEPSEEK_BASE_URL` | DeepSeek API 地址；仅在 settings 未填时回退 | 否 |
| `AI_DAILY_BUDGET_YUAN` | AI 日费用上限；仅在 settings 未填时回退 | 否 |
| `REPORT_LEGACY_DATA` | 过渡开关：设为 `1` 时额外写 all/review/cat 数据文件（默认只写 manifest + 单篇） | 否（仅 7 天过渡期使用） |

---

## 架构决策

- **模块化管道**：9 个步骤（AI 增强段在 6–7 步之间旁路运行，不编号）通过 JSON 文件传递数据，任意步骤可独立重启。文件位于 `data/` 目录
- **原子写入**：`utils.atomic_write()` 先写临时文件再 rename，防止写入崩溃导致 JSON 截断
- **失败即中止**：任一步骤失败都会中止运行且**不生成报告**（保留上一版），退出码非零；开跑前清空全部中间产物，杜绝“新信源告警 + 旧正文”的跨轮混用
- **摘要只做"摘"不做"编"**：抽取式摘要永远取自原文原句（按句边界收尾、附来源标记）；生成式改写是另一档改造，需外部模型与预算
- **评分替代分类器**：`scorer.py` 的词级评分模型替代了旧版的规则分类器，评分同时完成分类
- **两阶段过滤**：stage1 用标题+前200字快速预筛（减少全文抓取量），stage2 完整评分
- **预压缩**：`utils.precompress()` 为 HTML 与整份/分类数据生成 `.gz` 版本；单篇正文文件不生成 `.gz`，由 Caddy 传输层压缩
- **密钥统一后台填写**：所有外部接口密钥写 `config/secrets.json`，后台只回状态不回显明文；后台值优先 `.env`，保存后下次管道运行生效
- **移动端轻量化**：详情按单篇拆分 JSON 按需加载；初始 HTML 约 450KB（模板/样式/脚本），打开一篇只取约 20KB

---

## 开发指南

### 添加新信源

编辑 `config/source_config.yaml`，添加一条信源记录。RSS 类型最简配置只需 `name`、`url`、`type: rss`、`language`、`enabled`（字段名是 `url`，不是 `feed_url`）。保存时会做结构校验，缺少 `name` / `url` 或 YAML 语法错误会被拒绝。

历史停用源不要删：整块移到 `config/sources_retired.yaml` 留档。后台信源表保存时会保留每条的
完整原文块（`schedule` / `timeout` / `scraper_config` / `title_exclude` / `note` 等不会丢），
但仍建议改完跑一次 `python -c "import yaml; yaml.safe_load(open('config/source_config.yaml', encoding='utf-8'))"` 校验。

公众号类信源优先找官网 RSS；没有官网 RSS 时，可用安全内参作者聚合 API：
`url: https://www.secrss.com/api/articles?author=<公众号名>`、`type: api`、
`api_platform: secrss`。它返回该公众号最新 20 条的标题/摘要/时间，体积远小于
wechat2rss 的全文 RSS；只有官网和聚合都更新不及时、且全文价值高的公众号才保留
wechat2rss，并给该源单独设 `timeout`（例如 120~180 秒）。

### 修改评分关键词

编辑 `config/scoring_keywords.json` 后跑 `scripts/scoring_golden_test.py` 与 `scripts/classification_regression.py`；后台不再提供关键词/阈值可视化编辑，避免页面滑块与文件真实值不一致。

### 调试管道

```bash
# 跳过耗时步骤，快速验证报告生成
python app.py --run --skip-fetch

# 查看中间数据
cat data/parsed_items.json | python3 -m json.tool | head -50

# 摘要质量体检 / 改动前后回归对比
python scripts/summary_quality_report.py
python scripts/summary_quality_report.py 改前.json 改后.json

# 评分决策/顺序回归（改评分或词表前必跑）
python scripts/scoring_golden_test.py

# 正文近重复合并清单（人工抽检误合并率）
python scripts/dedup_report.py
```

### 红线

- 不要直接运行 `pipeline/utils/scraper.py` 或 `pipeline/orchestrator.py` — 始终通过 `app.py` 入口
- **任何密钥都不得写入 `config/` 下除 `secrets.json` 外的配置文件，也不得提交进版本库** — 翻译/AI/可选 API 密钥统一在后台「🔑 接口与密钥」页填写，落 `config/secrets.json`；`.env` 仍兼容
- AI 意见（`ai_category` / `content_quality` / `dedup_ai`）只能进后台，不得写入 `reports/`；待复核条目的精简 `ai_review` 是唯一例外，且报告页只能读、反馈写 `data/state/ai_feedback.jsonl`；AI 失败必须回退规则结果
- 评分阈值（stage1: 30, stage2: 80）改动需谨慎，影响报告条数质量
- `config/source_config.yaml` 中 `enabled: false` 的信源不要删除，留作记录
- `templates/weekly_report.html` 中的 `<!--DETAIL_PANEL_START-->` / `<!--DETAIL_PANEL_END-->` 是历史移动版转换标记；单 HTML 后窄屏由 CSS 隐藏详情栏，保留不影响渲染，不要删除
- 保留期清理**不得删除** `data/favorites/`（收藏是完整快照，永久保留），也不得删除最新一版报告数据；清理不备份，删了不可恢复
- 滚动库 `data/state/rolling_items.json` 不得加入 `INTERMEDIATE_FILES`（否则每天累加结果会被开跑清空）
- 翻译只保留百度渠道，不得重新引入腾讯云 TMT/SDK/`TMT_*` 凭据；分任务模型路由只改模型名，不另建 provider/密钥
- `GET /api/config/insights` 及后台「标注洞察」必须保持只读：不提供写接口、不修改 `data/state/`、不参与管道
- `pipeline/utils/feed_xml.py` 的修复/截断只在内存进行，不得回写 `feed_cache`；Wayback 回退必须经 `safe_get()`

---

## 深入文档

- [设计文档](docs/superpowers/specs/2026-06-22-security-weekly-report-design.md) — 分类体系、标签维度、布局规范
- [API 采集设计](docs/superpowers/specs/2026-06-30-api-collector-design.md) — API 采集通道设计
- [架构精简阶段 0：安全网与准入条件](docs/architecture-slimming-phase0.md) — 冻结样本、报告对比、确定性重放与阶段 1 门禁
- [AI 增强段运维手册](docs/ai_sidecar.md) — 六项能力、分级生效/回退、费用与数据边界
