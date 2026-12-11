# 列表 `new` 标记 + 移动端列表日期 Development Plan

## User Request

- 原始需求（2026-11-21）：
  1. 「增加一个功能，当日新增的文章添加一个 new 标记。」
  2. 「移动端列表把日期加上」
- 已澄清信息（AskUser 答复）：
  1. **`new` 判定口径**：`first_seen` = 报告日期（条目今天首次进入滚动库）。不用 `published_date`，也不做「两者任一」兜底。
  2. **显示范围**：桌面 + 移动端**列表行**都显示 `new`。阅读层标题不加班。
  3. **移动端日期格式**：`M.D`（如 `11.21`），复用模板已有的 `shortDate()`。
- 用户偏好/约束：
  - 简短需求、直接实现，未要求额外交互设计。
  - 仓库硬约束：改功能必须同步 `AGENTS.md` 与 `README.md`；不改评分/摘要/翻译链路；不碰 `data/state/rolling_items.json` 的既有字段语义。

## Goal

在报告列表行对上屏条目显示「当日新增」`new` 标记（桌面与移动版一致），并让移动端列表每行显示发布日期（`M.D`），不改动评分、排序、摘要、翻译与滚动库结构。

## Non-Goals

- 不改变滚动窗口、排序、单源配额、新鲜度保底的任何逻辑。
- 不改变 `first_seen` 的写入语义，也不把 `is_new` 持久化进 `data/state/rolling_items.json`。
- 不在阅读层标题/详情页加 `new`（用户已明确只要求列表）。
- 不改 `published_date`、`_is_fresh()`、`layout_window()` 的口径。
- 不做相对时间（今天/昨天）、不改桌面列表的日期样式。
- 不动 `mobile_converter.py` 的字段剥离逻辑（`is_new` 是新增的标量字段，不需要额外放行）。

## Current Codebase Facts

### 相关文件与位置

| 文件 | 事实 |
|---|---|
| `pipeline/steps/report_generator.py:499` | `def build_brief_items(items, cat_index)`：把报告 JSON 压成模板字段（`id/ai/source/date/cat/...`），其中 `x = dict(item)` 保留 `first_seen`、`published_date`。 |
| `pipeline/steps/report_generator.py:897` | 唯一调用点 `brief_items=build_brief_items(json_items, cat_index)`，`json_items = accepted_items + json_review`。 |
| `pipeline/steps/report_generator.py:827` 附近 | `edition = get_edition(now)` 为本地日期 `%Y-%m-%d`，即报告日。 |
| `pipeline/utils/rolling_store.py` | `merge_items()` 给新条目写 `first_seen = 当天本地日期`，旧条目保留最早 `first_seen`；窗口裁剪按 `first_seen`。因此 `first_seen` 就是「首次进入滚动库的日期」这一事实来源。 |
| `data/state/rolling_items.json` | 已实测存在 `"first_seen": "2026-11-11"`、`"last_seen": ...` 等字段；条目是 `build_json_items` 快照 + 上述两字段。 |
| `reports/Security_Reports.html:598` | `var _allItems = [...]` 内已实测含 `"first_seen":"2026-11-14"`，说明列表 JSON 里前端可以直接拿到 `first_seen`。 |
| `templates/weekly_report.html:899` | `rowHtml(item, i)` 生成单行：`row-num` + `row-main`（`row-title` / `row-meta` / `row-summary`）+ `row-date`。桌面/移动共用。 |
| `templates/weekly_report.html:906-910` | `row-meta` 依次渲染 `catDot`、`source`、`content_type`、`badge-lead`（头条）、`badge-review`（待复核）。 |
| `templates/weekly_report.html:914` | `row-date` 用 `shortDate(item.date)`（`M.D`）。 |
| `templates/weekly_report.html:203-210` | 桌面 `.row` 为 `grid-template-columns:28px minmax(0,1fr) 38px`，`.row-date` 正常显示。 |
| `templates/weekly_report.html:453,460` | 移动端（`max-width:960px`）`.row` 是 `22px minmax(0,1fr)` 两列，且 `.row-date{display:none}` —— 这就是「移动端列表没有日期」的直接原因。 |
| `templates/weekly_report.html:604-612` | `_currentWeek` 注入报告 edition；`D.meta.edition` 同值。 |
| `pipeline/steps/mobile_converter.py:33-38` | `MOBILE_SKIP_FIELDS` 只剥离 `full_body/content_html/html`，`first_seen` 与新增的 `is_new` 都会保留在移动版 `_allItems` 里。 |
| `scripts/daily_publish.sh` | 发布会把当日 HTML 原样复制为稳定链接与日归档；归档页是静态快照，`new` 标记随生成日固定。 |

### 关键数据语义（已核对代码）

- `first_seen`：条目**首次进入滚动库**的本地日期；同一 `item_id` 后续重跑只刷新快照，不刷新 `first_seen`。
- 待复核条目（`filter_decision == "review"`）**不进入**滚动库，`build_json_items()` 产出的 `first_seen` 为空串 → 不会命中 `new`。这是既定口径，不是缺陷。
- `report.rolling.enabled=false` 时 `window_items = json_today`，无 `first_seen` → 列表不会出现 `new`；此时系统本就退回「只发当天」，不再需要「新增」标记。
- `item.date`（模板字段）= `published_date[:10] or first_seen[:10]`，桌面 `row-date` 已经在用。

### 既有模式

- 列表行标记都用小号描边 pill：`.badge-lead` / `.badge-review`（`font-size:8.5px`、`border-radius:3px`、`flex:0 0 auto`）。
- 语义派生字段统一在 `report_generator.build_brief_items()` 完成（例如 `date`、`dup`、`dec`），前端只做展示。
- 验证靠「渲染后看产物」，仓库没有模板单测；专项回归脚本按约定放 `Output/`（gitignored）。

## Proposed Design

### 推荐方案（B）

**服务端派生 `is_new` 布尔字段 + 模板渲染徽标 + 移动端放开 `row-date` 列。**

1. `build_brief_items()` 增加 `edition` 参数，逐条计算：

   ```python
   "is_new": bool(edition and (item.get("first_seen") or "")[:10] == edition),
   ```

   只写进模板注入的 `brief_items`，**不写回滚动库**：`update_store()` 早在渲染前就把快照写入 `rolling_items.json`，而 `build_brief_items()` 的返回值只用于 `template.render()`，不落盘。

2. 调用点改为 `build_brief_items(json_items, cat_index, edition)`。

3. 模板 `rowHtml()` 在 `catDot(item)` 之后插入徽标：

   ```js
   + (item.is_new ? '<span class="badge-new">new</span>' : '')
   ```

   放在 `source` 之前：`row-meta` 是 `nowrap + overflow:hidden`，靠后的徽标在窄屏会被裁掉；放在最前面可保证可见。

4. 新增 `.badge-new` 样式（与 `.badge-lead` 同族，`flex:0 0 auto`），用 `--accent` 系配色，深浅色主题自适应。

5. 移动端媒体查询内：

   - `.row{grid-template-columns:22px minmax(0,1fr) auto}`（原为两列）
   - `.row-date{display:none}` → 改为 `.row-date{display:block;font-size:10px;padding-top:4px;text-align:right}`

   这样移动端列表行尾显示 `M.D` 日期，结构与桌面一致，桌面样式零改动。

### 关键行为

- 报告日当天首次入库的条目 → 列表行出现 `new`；次日重新生成时 `first_seen` 仍为昨天 → 不再显示 `new`。
- 同一份 HTML 再次重渲染（同一天）`new` 集合稳定，不会因为重跑而漂移。
- 归档页保持生成当天的 `new` 状态（静态快照，符合预期）。
- 移动端列表每行显示 `M.D`；`item.date` 为空时该列宽度趋近 0，仅多一个 `gap`，不影响布局。

### 错误处理与兼容性

- `first_seen` 缺失 / 格式异常 → `is_new` 为 `false`，不抛异常（`[:10]` 取前 10 位，非 ISO 也只会不相等）。
- 旧数据/旧归档页：模板同时兼容没有 `is_new` 字段的 `_allItems`（`item.is_new` 为 `undefined` → 不渲染徽标），不会报错。
- 收藏合成的条目（`_makeFavoriteItem`）没有 `is_new` → 不显示 `new`，符合「收藏不代表今日新增」。
- 无渲染层缓存问题：`precompress()` 会重建 `.gz`，沿用现有逻辑。
- 移动端列表日期列占宽约 30–34px，标题仍是 3 行 clamp；`row-meta` 里的徽标优先于 `content_type` 显示。

## Planned File Structure

- 修改：`pipeline/steps/report_generator.py`
  - 职责变化：`build_brief_items()` 增加 `edition` 入参并派生 `is_new`；调用点传 `edition`。仅此一处逻辑。
  - 对外接口：`build_brief_items(items: list[dict], cat_index: dict[str, int], edition: str = "") -> list[dict]`（新增参数带默认值，保持向后兼容）。
- 修改：`templates/weekly_report.html`
  - 职责变化：新增 `.badge-new` 样式；`rowHtml()` 渲染徽标；移动端媒体查询放开 `.row-date` 并改为三列网格。
  - 不改动 `<!--DETAIL_PANEL_START/END-->` 标记，不改 `mobile_converter` 依赖的任何结构。
- 修改：`AGENTS.md`
  - §4「移动端」条目补一句列表日期与 `new` 口径；§5 决策表新增一行说明「`new` 按 `first_seen` 当日、渲染时派生、不写回滚动库」及其原因。
- 修改：`README.md`
  - 「功能特性」与「移动端适配」两节补充列表日期 / `new` 标记说明。
- 新增（不入库，gitignored）：`Output/新标记回归/check_new_flags.py`
  - 职责：回归 `is_new` 派生口径、渲染产物中的徽标/移动端日期样式、以及 `is_new` 未污染滚动库。
- 不新增：数据字段、配置项、迁移脚本。

## Alternatives Considered

- **方案 A：纯模板 JS 派生**（`rowHtml` 里比较 `item.first_seen` 与 `_currentWeek`）
  - 优点：改动只有模板一个文件。
  - 缺点：口径逻辑落在模板 JS 里，与服务端「报告日 / `first_seen`」语义分散；后续若阅读层或收藏页也要用，需重复实现。
- **方案 B：服务端派生 `is_new` + 模板渲染（推荐）**
  - 优点：单一事实来源；模板只做展示；可被回归脚本直接断言。
  - 代价：`build_brief_items()` 多一个参数，注入 JSON 每条多一个布尔字段（体积可忽略）。
- **方案 C：把 `is_new` 持久化进滚动库快照**
  - 不推荐：`rolling_items.json` 里写死的 `is_new` 次日仍是 `true`，会变成「永久 new」；而滚动库按 `first_seen` 裁剪的既有决策正是为了避免这种「置顶/常驻」。
- **移动端日期放在 `row-meta` 行尾**（而非第三列）
  - 不推荐：`row-meta` 已是 `white-space:nowrap; overflow:hidden`，`来源 + 类型 + 头条/待复核`在 360px 宽度下已接近满行；追加日期会被裁掉。第三列 `auto` 宽度更稳定。

## Acceptance Criteria

- [x] 报告日当天首次进入滚动库的条目，在桌面与移动版列表行都显示 `new` 徽标（小号描边 pill，深浅色主题均可见）。
- [x] 非当日新增条目（`first_seen` 早于报告日）不显示 `new`；`first_seen` 为空的待复核条目也不显示 `new`。
- [x] 移动端（≤960px）列表每行显示 `M.D` 日期（例如 `11.21`），桌面列表日期样式与位置不变。
- [x] `data/state/rolling_items.json` 中不出现 `is_new` 字段，滚动库结构不变。
- [x] 同一天重复 `python app.py --run --skip-fetch`，`new` 集合不变化。
- [x] `python -m py_compile (git ls-files '*.py')` 通过。
- [x] `AGENTS.md` 与 `README.md` 已同步描述该行为与口径。

## Implementation Plan

### 实施项 1：先建立可重复的回归检查（失败优先）

**Files:**
- Test: `Output/新标记回归/check_new_flags.py`（新增，gitignored）

- [x] Step 1: 新建 `Output/新标记回归/check_new_flags.py`，内容包含四段断言：

  ```python
  import json
  import sys
  from datetime import datetime, timedelta
  from pathlib import Path

  ROOT = Path(__file__).resolve().parents[2]   # Output/新标记回归/ → 项目根
  sys.path.insert(0, str(ROOT))

  from pipeline.steps.report_generator import build_brief_items
  from pipeline.steps.mobile_converter import _extract_json_array

  edition = datetime.now().strftime("%Y-%m-%d")
  yday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

  def one(first_seen, ed=edition):
      item = {"item_id": "chk1", "title": "t", "category": "① AI/LLM 安全",
              "first_seen": first_seen}
      return build_brief_items([item], {"① AI/LLM 安全": 0}, ed)[0]

  # 1) 派生口径
  assert one(edition)["is_new"] is True, "当日 first_seen 应标记 new"
  assert one(yday)["is_new"] is False, "隔日 first_seen 不应标记 new"
  assert one("")["is_new"] is False, "缺 first_seen 不应标记 new"
  assert one(edition, "2026-01-01")["is_new"] is False, "edition 不匹配不应标记"

  # 2) 渲染产物：徽标与移动端日期样式
  desk = (ROOT / "reports/Security_Reports.html").read_text(encoding="utf-8")
  mob = (ROOT / "reports/Security_Reports_mobile.html").read_text(encoding="utf-8")
  for name, doc in (("desktop", desk), ("mobile", mob)):
      assert ".badge-new{" in doc, f"{name} 缺少 .badge-new 样式"
      assert 'class="badge-new">new<' in doc, f"{name} 的 rowHtml 未渲染 new 徽标"
  assert ".row-date{display:none}" not in mob, "移动端仍隐藏 row-date"
  assert "grid-template-columns:22px minmax(0,1fr) auto" in mob, "移动端 row 未改成三列"

  # 3) 数据一致性：accepted 中 is_new=true 的条数 == 当日 first_seen 条数
  items, _, _ = _extract_json_array(desk, "var _allItems = ")
  actual = sum(1 for x in items
               if x.get("dec") != "review" and x.get("is_new"))
  data_path = ROOT / f"reports/data_{edition}.json"
  expected = 0
  if data_path.exists():
      accepted = json.loads(data_path.read_text(encoding="utf-8"))
      expected = sum(1 for x in accepted if (x.get("first_seen") or "")[:10] == edition)
  assert actual == expected, f"new 条数不一致：页面 {actual} / 数据 {expected}"

  # 4) is_new 不得写入滚动库
  store = json.loads((ROOT / "data/state/rolling_items.json").read_text(encoding="utf-8"))
  assert all("is_new" not in x for x in store.get("items", [])), "is_new 污染了滚动库"

  print(f"[OK] new={actual}/{expected}，徽标与移动端日期检查通过")
  ```

- [x] Step 2: 运行 `python "Output/新标记回归/check_new_flags.py"`，确认失败：阶段 1 断言先因 `build_brief_items()` 不接受第 3 个参数（`TypeError`）失败；若先修参数再跑，则渲染断言因缺少 `.badge-new` 失败。
- [x] Step 3: 记录失败输出作为起点（不必保留）。

### 实施项 2：服务端派生 `is_new`

**Files:**
- Modify: `pipeline/steps/report_generator.py`

- [x] Step 1: 修改签名与文档字符串（约 499 行）：

  ```python
  def build_brief_items(items: list[dict], cat_index: dict[str, int],
                        edition: str = "") -> list[dict]:
  ```

  文档字符串补一句：`edition` 为报告日（`%Y-%m-%d`），用于派生 `is_new`（`first_seen` 是否等于报告日），仅为展示字段、不落盘。

- [x] Step 2: 在 `x.update({...})` 字典中加一行（放在 `"dec": ...` 之后）：

  ```python
  "is_new": bool(edition and (item.get("first_seen") or "")[:10] == edition),
  ```

- [x] Step 3: 调用点（约 897 行）改为：

  ```python
  brief_items=build_brief_items(json_items, cat_index, edition),
  ```

- [x] Step 4: 运行 `python "Output/新标记回归/check_new_flags.py"`，确认第 1 段断言通过、渲染相关断言仍失败（模板尚未改）。

### 实施项 3：模板渲染徽标与移动端日期

**Files:**
- Modify: `templates/weekly_report.html`

- [x] Step 1: 在 `.badge-lead` 之后（约 227 行）新增：

  ```css
  .badge-new{
    color:var(--accent);background:rgba(var(--accent-rgb),.08);
    border:1px solid rgba(var(--accent-rgb),.32);border-radius:3px;
    padding:0 4px;font-size:8px;font-weight:600;letter-spacing:.06em;
    line-height:1.5;flex:0 0 auto;
  }
  ```

- [x] Step 2: `rowHtml()` 中（约 906 行）在 `catDot(item)` 后拼接徽标：

  ```js
  html += '<div class="row-meta">' + catDot(item)
       + (item.is_new ? '<span class="badge-new">new</span>' : '')
       + '<span class="src">' + esc(item.source) + '</span>';
  ```

- [x] Step 3: 移动端媒体查询内（约 453 行）把 `.row` 改为三列：

  ```css
  .row{grid-template-columns:22px minmax(0,1fr) auto;gap:9px;padding:13px 20px}
  ```

- [x] Step 4: 同段（约 460 行）把 `.row-date{display:none}` 替换为：

  ```css
  .row-date{display:block;font-size:10px;padding-top:4px;text-align:right}
  ```

- [x] Step 5: 运行 `python app.py --run --skip-fetch`（约 1–2 分钟；本机会按既有情况静默降级全文抓取/翻译，属已知现象）。确认输出包含 `[REPORT] 日报生成完成` 与 `[CONVERT] 移动版`。
- [x] Step 6: 运行 `python "Output/新标记回归/check_new_flags.py"`，确认全部断言通过。

### 实施项 4：同步文档

**Files:**
- Modify: `AGENTS.md`
- Modify: `README.md`

- [x] Step 1: `AGENTS.md` §4「移动端」条目末尾补：列表每行显示发布日期（`M.D`，移动端行尾同列）；当日新增条目在列表行显示 `new` 徽标（判定口径 `first_seen == 报告日`，`is_new` 由 `report_generator.build_brief_items()` 渲染时派生，不写回滚动库）。
- [x] Step 2: `AGENTS.md` §5 决策表末尾新增一行：

  `| 列表 \`new\` 标记按 \`first_seen\` 当日、渲染时派生（不写回滚动库） | \`first_seen\` 是「首次进入窗口」的唯一事实来源；按 \`published_date\` 判定会把晚抓的旧文误标为新。写回滚动库会让次日仍显示 \`new\`（永久置顶）；待复核条目不入库、无 \`first_seen\`，因此不打标 |`

- [x] Step 3: `README.md`「功能特性」的「双栏阅读工作台」条目补：列表行显示发布日期，当日新增条目带 `new` 标记。
- [x] Step 4: `README.md`「移动端适配」小节在「按需加载」条目附近补一条：`移动端列表行尾显示 M.D 日期；当日新增条目（first_seen 等于报告日）显示 new 徽标，桌面版一致`。
- [x] Step 5: 确认两处文档与实现一致（日期格式、口径、显示范围），无残留「移动端无日期」表述。

### 实施项 5：收尾验证

- [x] Step 1: `python -m py_compile (git ls-files '*.py')`，确认无语法错误。
- [x] Step 2: `python app.py --run --skip-fetch` 再跑一次，对比两次 `reports/Security_Reports.html` 中 `"is_new":true` 的条数应相同（同日稳定）。
- [x] Step 3: 人工核对（见 Verification 的「手动验证」）。

## Verification

- 单测 / 回归脚本：
  - `python "Output/新标记回归/check_new_flags.py"` —— 覆盖派生口径、徽标渲染、移动端日期样式、条数一致性、滚动库未被污染。
- 端到端：
  - `python app.py --run --skip-fetch` —— 桌面与移动版都重新生成，`[REPORT]`/`[CONVERT]` 正常输出。
  - `python -m py_compile (git ls-files '*.py')`。
- 手动验证（桌面）：
  - 打开 `reports/Security_Reports.html`，列表行 meta 中当日新增条目显示 `new`；日期列仍为桌面原样（右对齐 `M.D`）。
- 手动验证（移动）：
  - 桌面浏览器开发者工具切到 390×844（或直接用手机 UA 访问后台），打开 `reports/Security_Reports_mobile.html`：每行标题右侧显示 `M.D` 日期；`new` 徽标在来源名前；点开阅读层不受影响。
- 本地若「当日新增」为 0 条（`--skip-fetch` 复用上次数据、全部命中已有 `item_id`，`first_seen` 保持旧日期），属预期；用下面的可逆手段做视觉确认：
  1. 备份：`Copy-Item data/state/rolling_items.json "Output/新标记回归/rolling_items.json.bak" -Force`
  2. 用一个 Python 片段把某条目的 `first_seen` 改成当天并写回（保持 LF：`read_bytes().replace(b'\r\n', b'\n')`）。
  3. `python app.py --run --skip-fetch` 后目视确认徽标与移动端日期。
  4. 还原：`Move-Item "Output/新标记回归/rolling_items.json.bak" data/state/rolling_items.json -Force`，再重渲染一次。

## Risks and Rollback

- **风险 1：移动端 meta 行拥挤**。`row-meta` 为 `nowrap + overflow:hidden`，徽标放在 `source` 之前且 `flex:0 0 auto`，最坏情况只是裁掉 `content_type`，`new` 始终可见。
- **风险 2：日期列挤占标题宽度**。`M.D` 约 30px，标题仍保留 3 行 clamp；若实测过窄，可把移动端字号降到 9.5px 或改为 `text-align:left`，不改变网格结构。
- **风险 3：口径误解**。待复核条目与 `rolling.enabled=false` 场景不打 `new`，已在文档中写明；如用户后续要求覆盖，只需扩展 `is_new` 派生条件，不动模板。
- **风险 4：本地验证用例为 0**。见 Verification 的可逆验证步骤，不依赖线上数据。
- **回滚**：还原 `pipeline/steps/report_generator.py` 与 `templates/weekly_report.html`（`git checkout -- <file>`），再 `python app.py --run --skip-fetch` 重渲染；文档改动一并还原。滚动库无结构变更，无需数据回滚。

## Handoff Notes

- 必须遵守的实施约束：
  - 只在 `build_brief_items()` 派生 `is_new`，**不要**写进 `build_json_items()`、`rolling_store`、分类 JSON 或单篇 JSON。
  - 不要改 `first_seen` / `published_date` / `_is_fresh()` / `layout_window()` 的任何口径。
  - 不要删除 `<!--DETAIL_PANEL_START/END-->` 标记，不要动 `mobile_converter.py` 的剥离字段集合。
  - `new` 文本按用户原话小写；徽标放在 `row-meta` 的 `catDot` 之后，保证窄屏不被裁。
  - 桌面 `.row-date` 样式与位置保持原样，只改移动端媒体查询内的规则。
  - 改完必须同步 `AGENTS.md` 与 `README.md`（仓库硬约束）。
  - 本地改 JSON 时注意 LF（`read_bytes().replace(b'\r\n', b'\n')`）。
- 不得擅自改变的设计决定：
  - `new` 判定 = `first_seen[:10] == edition`，不做 `published_date` 兜底、不做「两者任一」。
  - `new` 只在列表行，不在阅读层标题。
  - 移动端日期固定 `M.D`（`shortDate()`），不做相对时间。
  - 待复核条目不打 `new`。
- 若实施时发现 plan 与代码事实冲突（例如 `build_brief_items` 已有其他调用方、`first_seen` 未出现在 `_allItems`）、范围越界或关键需求不明，应停止并说明，不要自行猜测或改设计。
