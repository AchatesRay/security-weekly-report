# 配置参考

> 适用对象：需要修改 `config/` 文件或排查配置项的维护者。
> 读完做什么：按字段说明修改配置；改信源/评分后按 README「改完怎么验证」跑回归。

## 目录

- [信源配置](#cfg-sources)
- [接口与密钥](#cfg-credentials)
- [设置概览](#cfg-settings-overview)
- [主题分类](#cfg-categories)
- [翻译范围](#cfg-translate-fields)
- [翻译渠道](#cfg-translate-provider)
- [翻译额度控制](#cfg-translate-quota)
- [评分关键词](#cfg-scoring)
- [收藏标签](#cfg-favorite-tags)
- [全局设置](#cfg-global-settings)
- [日更与滚动窗口](#cfg-rolling)
- [摘要长度](#cfg-summary)
- [AI 增强段](#cfg-ai)
- [正文清洗](#cfg-cleaning)
- [正文结构化与图片本地化](#cfg-content-images)
- [摘要质量回归](#cfg-summary-quality)

<a name="cfg-sources"></a>
## 信源配置 (`config/source_config.yaml`)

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
> `pipeline/utils/scraper.py` 会先转成 ISO 时间再交给下游；带装饰性前导符号、
> 月日不补零且带时分的绝对日期（如看雪「・2026-9-28 12:26」）会先去掉前导符号，
> 再由 `parse_datetime_utc()` 解析为 UTC；仍解析不了的文本才置空（不丢条目）。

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

<a name="cfg-credentials"></a>
## 接口与密钥（后台统一填写）

管理后台的「翻译与 API 密钥」页（翻译与可选 API）和「AI 设置」页（AI 全局与模型专属凭证）集中管理所有外部接口凭证，保存到本机
`config/secrets.json`（gitignored、权限 600），页面只显示「已配置 / 未配置」，
**不回显明文**。

| 分组 | 字段 | 用途 |
|---|---|---|
| AI | 后台「AI 设置」页：全局 DeepSeek API Key、默认 API 地址；模型专属 Key 在「2. 模型列表」逐行填写 | AI 增强段；全局地址写入 `settings.ai.base_url`，模型专属 Key 写入 `secrets.json` 的 `ai_model_keys` |
| 翻译 | 后台「翻译与 API 密钥」页：百度 APPID / 密钥 | 唯一翻译渠道 |
| 可选 API | Semantic Scholar API Key、GitHub Token | 提高接口频率限制，不填也能运行 |

规则：输入框留空表示保持原值；「清除」只删 `secrets.json` 里的值，`.env` 同名变量仍可回退；
「从 .env 导入已有密钥」可一键把环境变量迁移到后台管理。**后台保存的密钥优先于 `.env` 同名变量**，
保存后下一次管道运行生效，不需要重启后台。

相关接口：`GET /api/config/credentials`（只回状态，含 `ai_model_keys` 模型密钥是否已配置）、
`PUT /api/config/credentials`（`values` / `clear`，以及 `ai_model_keys` / `clear_ai_model_keys`）、
`POST /api/config/credentials/import_env`（仅返回导入了哪些字段）。
`POST /api/config/ai_test` 可带 `{"model":"模型名"}` 测试指定模型。模型专属 Key 与全局一样只返回配置状态、不回显明文；清除后回退全局密钥。

<a name="cfg-settings-overview"></a>
## 设置概览 (`config/settings.json`)

只保存非敏感项：去重阈值与天数、翻译超时与**翻译范围**、摘要长度分档、日更滚动窗口（`report.rolling`）、质量与权威分级（`quality`）、抓取并发与缓存（`fetch`）、全文回退（`fulltext`）、图片本地化（`images`）、输出预压缩（`output`）及 AI 增强（`ai`，见「AI 增强段」）。**分类定义已拆到独立正本 `config/categories.json`，不再写在这里。**

> **密钥一律不写入此文件。** 百度 / DeepSeek / Semantic Scholar /
> GitHub 的密钥在后台「翻译与 API 密钥」页填写，写入 `config/secrets.json`；
> 模型专属 Key 也存于 `secrets.json` 的 `ai_model_keys`，不写 settings。
> 也兼容 `.env` 环境变量。后台保存设置时会按白名单裁剪字段，未声明的键会被直接丢弃。

<a name="cfg-categories"></a>
## 主题分类 (`config/categories.json`)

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

<a name="cfg-translate-fields"></a>
## 翻译范围 (`config/settings.json` 的 `translate.fields`)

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

<a name="cfg-translate-provider"></a>
## 翻译渠道 (`config/settings.json` 的 `translate.provider`)

系统仅保留百度翻译开放平台作为唯一渠道（腾讯云 TMT 接口已失效并整体移除）：
`translate.provider` 只接受 `baidu`，旧配置里的 `tencent` 会自动归一为 `baidu`。

| 渠道 | 凭据（`config/secrets.json` 或环境变量） | 免费额度 | 限制 |
|---|---|---|---|
| 百度翻译开放平台 | `baidu_appid` / `baidu_key`（环境变量 `BAIDU_APPID` / `BAIDU_KEY`） | 标准版 5 万字符/月；**实名认证升级高级版后 100 万字符/月** | 标准版 1 QPS、单条 1000 字符；高级版 10 QPS |

> 本项目每周新增约 3 万字符（含复核条目），**标准版 5 万字符只够一周多**，
> 请务必实名升级高级版。译文缓存键带 `baidu:` 前缀，历史百度译文继续命中。

<a name="cfg-translate-quota"></a>
## 翻译额度控制 (`config/settings.json` 的 `translate` 段)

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

<a name="cfg-scoring"></a>
## 评分关键词 (`config/scoring_keywords.json`)

顶层分为三档词表（`strong` / `medium` / `weak`），每档为 `{"weight": 分值, "keywords": [...]}`：

```json
{
  "strong": {
    "weight": 30,
    "keywords": [
      {"text": "AI models", "type": "core", "categories": ["① AI/LLM 安全"]}
    ]
  },
  "medium": {"weight": 15, "keywords": []},
  "weak": {"weight": 5, "keywords": []}
}
```

每个关键词条目字段：

- `text`（必填）：匹配词；
- `type`（可选）：`core` / `normal`（`medium` 档用于 `pairing_rules` 梯度计分，缺省按 `normal`）；
- `categories`（可选）：归属主题分类列表；
- `content_types`（可选）：归属内容类型列表；
- `note`（可选）：人工备注，不参与计分。

同文件还包含 `pairing_rules`（中/弱词梯度系数）、`category_weights`、`content_type_weights`、`content_types`、`position_multipliers`、`thresholds`、`content_caps`、`negative_filters`、`ambiguity_rules`、`commercial_filters` 等配置。改词表后必须跑 `scripts/scoring_golden_test.py` 与 `scripts/classification_regression.py`。

<a name="cfg-favorite-tags"></a>
## 收藏标签 (`config/favorite_tags.json`)

控制收藏时自动生成的标签，改完无需重启服务（每次收藏时读取）：

- `category_tags`：主题分类 → 标签短名；
- `topic_rules`：领域词表（勒索软件 / 供应链攻击 / 零日漏洞 / 数据泄露 等），每条 `tag` + `any` 关键词；
- `generic_keywords`：`漏洞 / 攻击 / 安全` 等泛词，不作为独立标签；
- `keyword_aliases`：把英文或别名词归一到一个标签；
- `max_tags` / `max_cve_tags` / `max_topic_tags` / `max_keyword_tags` / `max_tag_chars`：数量与长度上限。

用户手动编辑过的标签优先于自动标签，系统不会在后续收藏或重跑时覆盖。

<a name="cfg-global-settings"></a>
## 全局设置 (`config/settings.json`)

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
    "provider": "baidu",          // 翻译渠道：仅 baidu（旧 tencent 自动归一）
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
  },
  "output": {
    "precompress": false              // 是否另写 .gz 预压缩副本（默认关；由 Caddy 传输层压缩）
  }
}
```

> `quality.source_tiers`：权威等级优先取 `overrides[源名]`，其次取 `source_config.yaml` 的逐源 `tier`，再按 `default_by_group[group]` 取默认档，都未命中按 `B`；等级经 `authority_multipliers` 换算成倍率（缺省 `1.0`）。
> `output.precompress=true` 时报告同时写 `.gz` 预压缩；当前配置为 `false`，关闭时服务端只认比原文件新的 `.gz`。

<a name="cfg-rolling"></a>
## 日更与滚动窗口 (`config/settings.json` 的 `report.rolling` 段)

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

<a name="cfg-summary"></a>
## 摘要长度 (`config/settings.json` 的 `summary` 段)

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
> 每条摘要还会写入来源标记 `ai_summary_kind`：`ai_rewrite`（AI 重写，报告显示「AI 提炼」）、
> `extractive`（自动提炼）、`fallback`（原文节选，例如原文只有寥寥几句）、`empty`（无可用文本）。
> 报告「摘要」栏右上角据此显示「AI 提炼 / 自动提炼 / 原文节选」，读者不必猜这段是改写还是摘抄。

<a name="cfg-ai"></a>
## AI 增强段 (`config/settings.json` 的 `ai` 段)

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `enabled` | `false` | 总开关；关闭时不产生任何 AI 调用。代码默认 `false`；仓库入库的 `config/settings.json` 示例已设为 `true`，线上以实际运行配置为准 |
| `provider` / `model` | `deepseek` / `deepseek-flash` | 全局默认协议（`deepseek` 原生 / `openai` 兼容）与默认模型名 |
| `models` | `[]` | 模型清单：每项 `{name, label?, provider?, base_url?}`；后台「AI 设置 → 模型列表」维护，单模型可覆盖协议/地址；专属 Key 存 `secrets.json` 的 `ai_model_keys` |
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
| `thresholds.review_min/max` | `50` / `85` | 待复核建议分数带 |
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

<a name="cfg-cleaning"></a>
## 正文清洗（步骤 5，`pipeline/steps/fulltext_extractor.py`）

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

**改清洗逻辑后怎么做回归**：

```bash
python -m unittest tests.test_fulltext_extract -v   # 1. 正文定位/块级换行/注释与侧栏契约
python scripts/scoring_golden_test.py               # 2. 评分决策与顺序未回归
python scripts/classification_regression.py         # 3. 分类 50 条冻结样本未回归
```

涉及真实页面抽取效果时，再做人工 A/B（样例与临时脚本放 `Output/`，不入库）：

1. **固定基准**：抓取 5–10 个代表性页面（含 WordPress 侧栏、论坛、公众号转码页），把同一份 HTML 保存为本地基准，确保改动前后输入完全一致。
2. **对比噪音/耗时**：用改动前、后两版 `pipeline.steps.fulltext_extractor` 分别处理同一批基准 HTML，记录每页输出字数、行数、耗时与噪音命中（导航/相关文章/作者简介/聚合器元信息）。
3. **逐行核对**：对同一页做逐行 diff，确认「旧版有、新版没有」的每一条都是模板噪音而非正文，并抽 3 篇以上检查段落没有被切碎。
4. **确认无收录移出**：用同一批条目跑 `scripts/scoring_golden_test.py` 与 `scripts/classification_regression.py`，确认没有条目从「收录」掉出。

<a name="cfg-content-images"></a>
## 正文结构化与图片本地化（步骤 5 / 9）

报告详情页原先只展示纯文本：标题层级、列表、代码块、表格在抽取阶段就丢了，图片也不存在，
模板只能按句号硬分段，读者看到的是“排版碎、没图”的正文。现在改为：

| 环节 | 做法 | 为什么 |
|---|---|---|
| 结构化抽取 | 复用“定位正文 → 去模板”的结果，序列化为 HTML；自研结果偏短或明显缺图时用 trafilatura 的 HTML 输出兜底 | 与纯文本链路共用同一套容器选择规则，不维护两套正文识别逻辑 |
| 白名单净化 | 只保留 `h1-h6/p/ul/ol/li/blockquote/pre/code/table/figure/img/a/strong/em/br/hr` 等语义标签；属性只留 `a[href]`、`img[src/alt/title]`、`td/th[colspan/rowspan]` | 正文来自外部网站，而报告页与后台配置接口同源；不净化就等于把 `/api/config/*` 写接口交给外部内容方 |
| 危险内容 | 剔除 `script/style/iframe/form/svg/video`、所有 `on*` 事件属性、`javascript:` 链接；`.svg` 图片与 1×1 跟踪像素直接丢弃 | SVG 可内嵌脚本；跟踪像素会泄漏读者 IP |
| 图片本地化 | 只对最终展示的条目下载正文图片，存 `reports/assets/img/<item_id>/`，正文改写为站内绝对路径 `/reports/assets/img/...`；单图 ≤5MB、单图超时 6s、单篇 ≤12 张，并发 8；`safe_get(total_timeout=6)` 对 DNS/连接/逐块读取做整体硬截止；日志输出图片步骤与下载耗时 | 热链图片会 404/被防盗链，离线打开与后续导出都不可用；不给被过滤掉的文章白下载。httpx 分阶段超时挡不住慢速滴流与多地址连接重试，必须整体硬截止 |
| 失败兜底 | 下载失败的图片保留原始 URL（带 `referrerpolicy=no-referrer`），前端 `onerror` 隐藏裂图 | 图片是锦上添花，单张失败不能阻断报告生成 |
| 清理 | 按 `images.retention_days` 清理过期图片目录，当前条目引用的目录始终保留 | 避免磁盘无限增长 |

配套约束：

- `content_html` **只用于展示**；评分、摘要、正文指纹仍走纯文本（`summary` / `full_body`），行为与改动前一致。
- 文本与 HTML 共用一次 `BeautifulSoup(html, "lxml")` 解析；2026-12-11 用 9 个真实站点页面逐字节回归，文本/HTML 长度、哈希与策略标签完全一致，单页解析耗时约 261ms→186ms。
- 渲染时优先用 `content_html`，为空（未抓到全文）才回退到旧的纯文本分段。
- 报告页加了 CSP：`img-src` 限定 `self/https/http/data`，`object-src 'none'`，作为净化之外的第二道保险。
- 移动端同样渲染结构化正文，表格在小屏可横向滚动。
- 图片目录与 `item_id`（规范化 URL 的 sha1 前 16 位）绑定，同一篇文章重跑不会重复下载。

<a name="cfg-summary-quality"></a>
## 摘要质量回归（`scripts/summary_quality_report.py`）

改动摘要逻辑后，用最近一次真实运行的产物做前后对比（**不要只看总数，要逐条看**）：

```bash
python scripts/summary_quality_report.py                      # 体检当前产物
python scripts/summary_quality_report.py 改前.json 改后.json   # 对比（含逐条差异样例）
```

输出半句截断率、网页噪声率、英文句子粘连处数、摘要与正文栏重复率、长度分布与来源标记分布。
