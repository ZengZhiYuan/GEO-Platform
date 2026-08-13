# Dashboard Overview 目标品牌 comprehensive_rank 口径对齐设计

**日期：** 2026-08-13

**状态：** 已确认，已实施

**影响接口：** `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview`

**所属模块：** 数据大盘总览、竞品分析综合排名

## 1. 背景与问题

同一响应里，目标品牌会出现两个 `comprehensive_rank`：

| 字段 | 语义（产品预期） |
| --- | --- |
| `data.kpis.comprehensive_rank` | 目标品牌在当前筛选范围内的业务综合名次 |
| `data.competitor_preview.boards.mention_rate[].comprehensive_rank`（`is_target=true` 那一行） | 同一目标品牌在同一筛选范围内的业务综合名次 |

两者应是**同一个序数**。当前实现会在模力指数（`collection_source=molizhishu`）运行上给出不同值：KPI 往往更靠前（配置集内重编号），预览榜行仍是全品牌池名次。

这不是展示层取错行，也不是提及率榜排序把名次“挤偏”了。根因是同一接口内两次独立排名，且 `ranking_scope` 不一致。

## 2. 当前事实与根因

### 2.1 同一响应走了两条互不共享的计算链

```mermaid
flowchart TD
    Request["GET dashboard/overview"] --> Builder["_build_dashboard_overview_from_scope"]
    Builder --> Metrics["build_overview_metrics_payload"]
    Builder --> Competitor["get_competitor_analysis"]
    Metrics --> KPIRank["_resolve_target_rank\nranking_scope 固定 configured"]
    KPIRank --> KPI["kpis.comprehensive_rank"]
    Competitor --> CompRank["build_comprehensive_ranking\nmolizhishu → all\n官方采集 → configured"]
    CompRank --> Board["competitor_preview.boards.mention_rate[].comprehensive_rank"]
```

KPI 路径（`services/observation_readers.py`）：

- `build_overview_metrics_payload` 用 Metric Engine 算可见度 / 情感等确定性指标。
- 综合名次单独走 `_resolve_target_rank`，**无条件**调用 `build_comprehensive_ranking(..., ranking_scope="configured")`。
- 该函数不读取锚点 Run 的 `collection_source`，模力指数与官方采集一视同仁。

预览榜路径（`services/dashboard.py` → `services/competitor_analysis.py`）：

- Overview 复用 `get_competitor_analysis`，再由 `_competitor_preview_payload` 只投影 `boards.mention_rate`。
- 竞品服务按锚点 Run 的采集来源选择范围：
  - `molizhishu` → `ranking_scope="all"`（全观察品牌，含 provider-only / 未知品牌），响应 `comprehensive_rank_scope="all_observed"`。
  - 其他 → `ranking_scope="configured"`（仅目标品牌 + 启用竞品），响应 `comprehensive_rank_scope="configured"`。
- 配置榜每一行的 `comprehensive_rank` 来自同一张 `rank_by_brand_id`，**只切片、不按配置集重新编号**。

两条链都会调用 `build_comprehensive_ranking`，但 KPI 那次把模力指数的全品牌名次压缩成了配置集内名次。

### 2.2 为什么数值会不一样

`ranking_scope="configured"` 时，`sql_rank_histograms` 只保留 `RunBrandScope.is_configured=true` 的直方图，并为未观测配置品牌补零分桶，再在这个小集合上做 competition ranking。

`ranking_scope="all"` 时，直方图包含全部被观测到的品牌身份（配置品牌按 `brand_id`，未知品牌按归一化名）。未配置品牌只要 `rank_score` 不低于目标品牌，就会占用更靠前的名次；配置榜行仍写入这个**全局名次**，不会把目标从 `#2` 改写成 `#1`。

典型数据（与竞品分析既有契约同一场景）：

| 品牌 | 类型 | 全品牌池名次 | 配置集内名次 |
| --- | --- | --- | --- |
| 未知品牌 | provider-only | 1 | 不出现 |
| 目标品牌 | target | 2 | 1 |
| 竞品 A | competitor | 3 | 2 |

当前 Overview 会得到：

- `kpis.comprehensive_rank = 1`（配置集）
- `competitor_preview.boards.mention_rate` 目标行 `comprehensive_rank = 2`（全品牌池）

官方采集、或模力指数运行里没有任何未配置品牌排在目标之前时，两值碰巧相等，所以问题不是必现。

### 2.3 这是 Observation 切换后的回归

历史契约（`docs/change-notes/global-brand-comprehensive-ranking-trends.md`、接口文档）：

- Overview 的 `kpis.comprehensive_rank` **直接读取竞品分析结果**，不重新计算或重排。
- 模力指数使用全局品牌池名次；非模力指数使用配置集口径。
- 预览榜行与竞品分析对应行同值。

Observation 切换后：

- KPI 改由 `build_overview_metrics_payload` 自算，`_resolve_target_rank` 写死 `configured`。
- 原先保证两值相等的测试 `test_dashboard_overview_comprehensive_rank_matches_competitor_analysis_molizhishu` 被标为 `obsolete` 并 skip，没有等价回归接上。
- Overview 不再返回 `comprehensive_rank_scope`，前端无法从响应里分辨 KPI 用的是哪套池。

竞品分析接口内部仍然自洽：它的 `kpis.comprehensive_rank` 与四个配置榜行来自同一张名次表。问题只发生在 Dashboard 把「自算 KPI 名次」和「投影竞品榜名次」拼进同一个 JSON。

### 2.4 次要风险（本次不作为主因，整改时一并收口）

1. **平台卡** `platforms[].analysis.comprehensive_rank` 同样走 `_resolve_target_rank`，模力指数下也会把单平台全品牌名次压成配置集名次。接口文档仍写“复用单平台快照”，与 Observation 实时重算现状不符；本次 P1 对齐口径，不改字段名。
2. **竞品调用失败被吞掉**时，预览榜变空数组，KPI 仍可能带着配置集名次。对齐后：预览失败则 KPI 名次也置 `null`，避免半残响应。
3. **趋势 / 报告**里的 `_build_comprehensive_rank_trend_items` 与 `reports/observation_context.py` 也写死 `configured`。它们不是本接口出参，本次不改；在「非目标」里列明。

## 3. 方案比较与选型

### 3.1 方案 A：同一响应内以竞品分析名次为唯一事实来源（采用）

Overview builder 在 `get_competitor_analysis` 成功返回后，用其目标品牌名次覆盖 `kpis.comprehensive_rank`；覆盖来源必须与预览榜同一张表（`kpis.comprehensive_rank` 或 `mention_rate` 中 `is_target=true` 行，二者在竞品服务内已经相等）。

同时把 `_resolve_target_rank` 改为按锚点 Run 的 `collection_source` 选择 `ranking_scope`（与竞品服务同一规则），供平台卡继续使用，避免只修顶层 KPI、平台卡仍压缩名次。

优点：

- 恢复 Observation 切换前的产品契约：同一 HTTP 响应里两个字段不可能再分叉。
- 不改公开路径、字段名、榜单结构；不新增表。Overview 缓存 `shape` 升为 `overview_preview_v3`，使旧分叉名次缓存失效。
- 模力指数继续展示全品牌池名次（与竞品分析、全品牌榜一致），官方采集继续配置集名次。
- 竞品服务已处理 `prompt_ids` / 平台 / 期间 Run 池，KPI 名次自动跟随同一筛选。

代价：

- Overview 整体 KPI 名次依赖竞品调用成功；失败时名次为 `null`（与空预览一致，可接受）。
- `_resolve_target_rank` 仍会算一次平台卡名次，整体 KPI 那次结果会被覆盖。允许保留这次调用（改动更小），或在 builder 里跳过整体名次计算（微优化，非必须）。

### 3.2 方案 B：只改 `_resolve_target_rank` 的 ranking_scope

让 KPI 自算时也按 `molizhishu → all / 其他 → configured` 选择范围，预览榜逻辑不动。

不作为主方案。两次独立 `build_comprehensive_ranking` 在筛选范围、锚点 Run、异常路径上仍可能漂移；无法用“同一张名次表”保证同响应相等。平台卡可以沿用这个 helper 修正，但顶层 KPI 仍应以方案 A 覆盖。

### 3.3 方案 C：把预览榜名次改成配置集重编号，去迁就当前 KPI

让 `mention_rate` 行在模力指数下也改用 `configured` 名次，使两值都变成 `#1`。

不采用。这会破坏竞品分析既有契约（目标全局 `#2` 不得被配置榜滤成 `#1`），并与全品牌榜、接口文档中的「模力指数用全局品牌池」冲突。Dashboard 预览是竞品服务的投影，不应单独发明一套名次。

## 4. 目标行为

同一 `dashboard/overview` 响应内，下列值必须相等（同为 `int` 或同为 `null`）：

- `data.kpis.comprehensive_rank`
- `data.competitor_preview.boards.mention_rate` 中 `is_target=true` 行的 `comprehensive_rank`
- 内部 `get_competitor_analysis` 返回的 `kpis.comprehensive_rank`

口径按采集来源：

| 锚点 Run `collection_source` | ranking_scope | 目标品牌名次含义 |
| --- | --- | --- |
| `molizhishu` | `all` | 自然样本池内全部观察品牌（含未知 / provider-only）的 competition ranking |
| 其他 / 空载 | `configured` | 仅目标品牌 + 当前启用未删除竞品；未观测配置品牌补零分桶 |

筛选范围与现网 Overview 一致：已选 Run（单 Run 或 daily-latest 期间池）× `platform_codes` × `prompt_ids`。名次随该交集重算，不读历史 `brand_comprehensive_rank` 快照填 KPI。

边界：

| 场景 | `kpis.comprehensive_rank` | 预览目标行 |
| --- | --- | --- |
| 无合格 Run | `null` | 榜为空，无目标行 |
| 有 Run、竞品聚合成功、目标有名次 | 与预览目标行相同的正整数 | 有 `is_target=true` 行 |
| 有 Run、竞品聚合成功、无有效自然样本不分发名次 | `null` | 目标行 `comprehensive_rank=null` |
| 竞品聚合抛错被 Overview 捕获 | `null` | `mention_rate=[]` |
| 官方采集、无未配置品牌 | 两值相等（配置集名次） | 同左 |
| 模力指数、未知品牌全局第 1、目标第 2 | 两值均为 `2` | 不得把 KPI 写成 `1` |

`mention_rate` 榜仍按提及率排序，**不**按 `comprehensive_rank` 重排；名次是行字段，不是列表下标。

本次不向 Overview 增加 `comprehensive_rank_scope` 字段（避免无产品需求的契约膨胀）。名次语义以竞品分析服务为准；需要范围枚举时走竞品分析接口。

## 5. 实现要点

### 5.1 文件与职责

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/services/dashboard.py` | 竞品结果写回 `kpis.comprehensive_rank`；竞品失败时置 `null` |
| `backend/app/geo_monitoring/services/observation_readers.py` | `_resolve_target_rank` 按锚点 `collection_source` 选择 `ranking_scope`（平台卡） |
| `backend/app/geo_monitoring/services/competitor_analysis.py` | 不改公开竞品契约；可抽公共 `ranking_scope` 选择函数供两处复用 |
| `backend/tests/geo_monitoring/test_dashboard_api.py` | 新增 / 恢复同响应相等与模力指数不压缩的回归 |
| `docs/change-notes/` | 功能分支记录契约澄清与测试；不改两份监测总文档 |

禁止平行实现第二套综合排名算法。`compute_comprehensive_brand_ranks` / `build_comprehensive_ranking` 保持唯一计算入口。

### 5.2 覆盖规则

在 `_build_dashboard_overview_from_scope` 中，`kpis` 已由 `build_overview_metrics_payload` 生成、`competitor_data` 已返回之后：

1. 若 `competitor_data["boards"]["mention_rate"]` 存在 `is_target=true` 行，则 `kpis["comprehensive_rank"]` 取该行的 `comprehensive_rank`（可为 `null`）。
2. 否则回退 `competitor_data.get("kpis", {}).get("comprehensive_rank")`。
3. 竞品调用进入现有 `except` 分支时，预览为空，同时把 `kpis["comprehensive_rank"]` 设为 `null`。

优先取预览目标行，是为了让「同响应两字段」在代码上就是同一来源，而不是“再读一遍竞品 KPI 碰巧相等”。

不把竞品服务的 `mention_rate` / `average_rank` / `share_of_voice` 回填 Overview KPI。那些字段继续走 Metric Engine，避免再次出现 Observation 切换前的口径串扰。

### 5.3 `_resolve_target_rank` 与平台卡

```text
anchor = get_run(db, scope.eligible.anchor_run_id)
ranking_scope = "all" if anchor.collection_source == "molizhishu" else "configured"
ranks = build_comprehensive_ranking(db, scope, ranking_scope=ranking_scope)
```

查找顺序保持现有：先 `row.is_target`，再目标 `Brand.id`。`ranking_scope="all"` 时目标可能因未被观测而不在结果中，此时返回 `null`（与竞品榜注入缺失名次一致），不得回退到 `configured` 再算一遍。

`ranking_scope` 选择与 `competitor_analysis.get_competitor_analysis` 使用同一函数，避免两处各写一份 `is_molizhishu` 判断。建议放到 `brand_ranking_engine.py`（或竞品模块的既有常量旁），入参为 `collection_source: str | None`，返回 `"all" | "configured"`。

平台卡继续对每个 `platform_scope` 调用该 helper：单平台模力指数名次也是该平台观察池的全品牌名次，不再是配置集内名次。

### 5.4 缓存

Overview 已有 `cache_aside_get_or_build`。Observation 缓存键为 `data_fingerprint + scope_meta_fingerprint + params hash`，**不含**排名算法版本；标准 7/30 天窗口 TTL 为 7 天。本次改变 KPI 名次来源后，若仍用 `overview_preview_v2`，缓存开启时大盘时间筛选会继续脏读分叉名次。

因此将 `shape` 升为 `overview_preview_v3`，并同步 `_CANONICAL_ENDPOINT_PARAMS["dashboard_overview"]` 与预热 Actor `_WARM_ENDPOINTS`，使 API 与预热写入同一新键、旧 v2 键自然过期。

### 5.5 明确不改

- 不改 URL、Query、`kpis` / `competitor_preview` 字段名与层级。
- 不把另外三类竞品榜加回 Overview。
- 不改 `GET /competitor-analysis`、全品牌榜、provider-brand-rankings 的公开契约。
- 不改 `/trends?metric_code=comprehensive_rank`、报告模板的 `ranking_scope="configured"`（另案）。
- 不写 `brand_comprehensive_rank` 快照，不新增迁移。
- 不修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（当前不在 `test` / 文档集成分支）；功能分支只写 change-note，并注明总文档里 KPI「模力指数用全局池」本就是正确描述，实现曾偏离。

## 6. 测试

TDD：先补失败测试，再改实现。使用 `backend/.venv`。

### 6.1 必须新增（Observation 夹具，不复活已 skip 的 Answer 种子）

1. **同响应不变式（官方采集与模力指数各一条）**  
   `overview["kpis"]["comprehensive_rank"]` 等于 `mention_rate` 中 `is_target` 行的 `comprehensive_rank`，并等于内部 `get_competitor_analysis` 的 `kpis.comprehensive_rank`。

2. **模力指数不压缩**  
   未知品牌全局第 1、目标第 2：Overview KPI 与预览目标行均为 `2`，不得为 `1`。

3. **竞品失败**  
   mock `get_competitor_analysis` 抛错：预览 `mention_rate=[]` 且 `kpis.comprehensive_rank is None`。

4. **官方采集仍为配置集**  
   无 provider-only 品牌时两值相等且为目标在配置集内的名次（通常为 `1` 或与竞品相对名次一致）。

5. **平台卡 P1**  
   模力指数单平台：`platforms[0].analysis.comprehensive_rank` 与该平台过滤后的竞品目标名次相同，不得用配置集名次。

### 6.2 回归范围

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "comprehensive_rank or competitor_preview"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_competitor_analysis_api.py -k "comprehensive_rank"
```

不得为了让新测试通过而 skip 或放宽竞品分析「全局名次不被配置榜压缩」的既有断言。

## 7. 验收

- 同一 Overview 响应中，目标品牌 KPI 名次与 `mention_rate` 目标行名次恒等。
- 模力指数场景下该名次是全品牌池名次，与竞品分析 / 全品牌榜一致。
- 官方采集场景下该名次是配置集名次，行为与现网一致。
- `prompt_ids` / `platform_codes` / 期间 Run 筛选不引入新的名次分叉。
- 无无关文件改动；不提交密钥；监测侧 change-note 已写。

## 8. 文档

功能分支新增 `docs/change-notes/dashboard-overview-comprehensive-rank-consistency.md`，说明：

- 根因：KPI 写死 `configured`，预览沿用竞品服务的采集来源分支。
- 契约：两字段同值；模力指数不压缩。
- 测试命令与影响范围。
- 总文档在集成时只需核对 15.2 节已有「模力指数用全局池」表述，无需改字段表（除非集成时发现仍写“直接读快照”的过时平台卡说明）。
