# 作品引用追踪查询一致性优化设计

**日期：** 2026-08-18
**状态：** 已确认设计，待实施
**最近修订：** 2026-08-18（评审增量修订：补充与基线设计的覆盖规则、合格 Run 定义与 empty 映射、新作品未完成回看的展示取舍、unavailable 排序与嵌套明细范围、跨接口对账自动化断言）
**范围：** 作品引用追踪的部分统计语义、统一查询范围、读接口契约、前端展示、导出和测试
**不在范围：** 修改 URL 精确匹配规则、重建历史引用事实、替换异步投影架构、修改采集/分析 Run 生命周期、引入 LLM 统计

## 0. 文档关系与覆盖规则

本设计是 [作品引用投影并发与增量调度优化设计](./2026-08-15-work-citation-projection-concurrency-optimization-design.md) 在读取侧范围语义上的增量。投影数据面（URL 精确匹配、事件唯一键、`business_at/stat_date`、日桶重建）与投影任务面（Dispatcher、Actor、租约、重试、背压、Scheduler、水位推进）均保持不变。

发生冲突时，本设计覆盖基线设计中的以下规则：

1. 基线设计 §13.2「无成功快照：`citation_summary=null`，前端显示处理中，不得显示 0」在**作品列表与详情**中的逐作品 null 行为，改为本设计 §6.2 的共享范围对象语义：只要共享 `calculated_period` 非空，`citation_summary` 一律为对象，并按 §6.2 的展示取舍处理新作品未完成回看的情形。
2. 基线设计 §3.2「无有效快照时不得返回假零值」的跨接口执行方式，从"按作品隐藏数字"改为"统一共享范围 + 行级投影状态提示 + 前端展示规则"（§6.2）。
3. `allow_partial` 的 null/partial 决策职责由各读接口上收到 `resolve_citation_query_scope`，历史参数进入兼容废弃期（§7.5）。

其余规则继续有效：`coverage_start_at/coverage_through_at` 的计算口径（作品初始化上界与项目连续 Run 投影水位的交集）、`has_snapshot=completed_generation>0`、`is_current` 同时考虑作品代际与项目水位。它们不再参与共享统计数字的裁剪，只作为行级诊断状态输出。

## 1. 背景与问题

作品引用追踪使用异步投影：合格的监测引用事实先投影为 `geo_work_citation_event`，再重建
`geo_work_citation_daily`。投影任务存在正常的队列和发布延迟，因此调用方请求的时间范围可能晚于项目
连续投影水位。

当前投影读模式下，两个读接口采用了不同的范围门禁：

- `GET .../citation-tracking/summary` 直接按请求范围聚合已物化的事件表行；它返回项目 Run
  水位，但不以水位裁剪统计数字。
- `GET .../citation-tracking/works` 虽然先按同一事件表聚合每件作品，却会继续按每件作品的
  `coverage_start_at` / `coverage_through_at` 判断请求是否完整。范围不完整且
  `allow_partial=false` 时，将该作品的 `citation_summary` 改写为 `null`。

这会产生以下不可对账现象：

```text
summary.overview.citation_count = 88
works[].citation_summary = null（前端若以 0 兜底则显示全部为 0）
```

即使两者查询了相同项目、时间范围和平台，用户也不能从作品列表追溯概览数字的组成。该问题是
响应层的范围语义不一致，并非 `geo_work_citation_event` 或 `geo_work_citation_daily` 的确定性
聚合口径错误。

## 2. 已确认产品决策

1. 当请求范围尚未完全投影时，所有引用统计读接口统一返回**截至项目投影水位的部分统计**，而不是
   一个接口返回数字、另一个接口返回 `null`。
2. 所有部分统计必须显式返回实际统计区间和完整性状态；任何数字都不得被误解为请求范围内的最终值。
3. 在同一项目、同一时间/平台范围、无作品专属筛选且汇总所有分页时，概览与作品列表必须可对账：

   ```text
   summary.overview.citation_count
   = Σ works.items[].citation_summary.citation_count
   ```

4. `allow_partial` 不再决定 `summary` 与 `works` 是否采用不同统计范围。部分统计成为统一读契约，
   该历史参数进入兼容废弃期。

## 3. 目标与非目标

### 3.1 目标

- 为一次请求计算唯一的项目级实际统计范围（`calculated_period`）。
- 所有数值型读接口使用同一个 `calculated_period`、同一项目/租户边界和同一事件口径。
- 列表中每件作品的统计只表示该共享范围内已物化事件，不因单作品状态被改写为 `null`。
- 继续保留单作品投影状态，用于表达该作品的历史回扫是否充分，而不改变聚合数的含义。
- 在无可用连续投影范围时，所有相关接口一致声明“不可用”，而不是一边返回数字、一边返回空值。
- 保持异步投影、精确 URL 匹配、事件唯一键和日桶重建的现有事实来源与安全边界不变。

### 3.2 非目标

- 不将标题、域名或网页内容作为新的模糊匹配依据。
- 不把 `geo_work_citation_daily` 当作跨日期 Prompt 去重的唯一来源；范围内
  `citing_prompt_count` 仍须从事件表精确去重。
- 不因读取侧优化修改、删除或补造线上事实数据。
- 不承诺带 `keyword`、`source_keyword`、`link_status` 的作品子集之和等于未带作品筛选的项目概览。

## 4. 术语与不变量

| 名称 | 定义 |
| --- | --- |
| `requested_period` | 调用方传入、经项目时区解析后的左闭右开区间 `[start_at, end_at)`。未传时为项目时区最近 7 个自然日。 |
| `calculated_through` | 项目 Run 投影的连续可信水位；遇到第一个未完成、失配、`stale` 或失败的 Run 即停止。 |
| `calculated_period` | 本次统计实际使用的共享区间，是 `requested_period` 截止到 `calculated_through` 的前缀区间。 |
| `is_complete` | `calculated_period == requested_period`。 |
| `partial` | 存在非空 `calculated_period`，但其结束时间早于 `requested_period.end_at`。 |
| `unavailable` | 请求内没有非空、连续、可信的可计算区间；不返回任何接口独有的统计数字。 |
| 作品级覆盖 | `WorkProjectionRead.coverage_*` 描述单件作品回扫快照的可追溯范围，只用于诊断和提示，不再裁剪该次共享统计。 |
| 合格 Run | 通过发布门禁的 Run：未删除、`completed_at` 非空、分析完成或部分成功、事实完整性 `passed`、事实版本与当前版本一致。 |

在投影读模式下，所有统计均来自相同的事件关系：

```text
E = geo_work_citation_event
    WHERE project_id = :project_id
      AND business_at >= calculated_period.start_at
      AND business_at <  calculated_period.end_at
      AND platform_code IN (:platform_codes)  -- 未传则不限制
      AND 关联作品未软删除
```

在没有作品专属筛选时，`summary` 是对 `E` 的全局聚合，`works` 是对 `E` 按 `work_id` 分组后的
左连接；因此上述可对账不变量由同一关系自然保证。

## 5. 目标数据流

```mermaid
flowchart LR
  C["ObservationCitation\n原始引用事实"] --> M["URL 精确匹配"]
  W["TrackedWork + URL Alias"] --> M
  M --> E["WorkCitationEvent\n唯一 work_id + observation_id"]
  E --> D["WorkCitationDaily\n日期/平台稀疏日桶"]
  R["Run 投影状态"] --> S["resolve_citation_query_scope\n共享查询范围"]
  S --> Q["calculated_period"]
  E --> A["summary 全局聚合"]
  E --> L["works 按 work_id 分组"]
  E --> X["详情 / 证据 / 导出"]
  D --> T["趋势日桶"]
  Q --> A
  Q --> L
  Q --> X
  Q --> T
```

作品新增、导入、别名变更和删除仍只改变作品级投影请求；Run 完成/补录仍只改变 Run 级投影状态。
本设计只统一读取侧如何选择时间范围和如何暴露数据完整性。

## 6. 共享查询范围算法

新增单一服务函数，建议位于
`backend/app/geo_monitoring/services/work_citation_projection_read.py`：

```python
resolve_citation_query_scope(
    db,
    project_id: int,
    requested_start: datetime,
    requested_end: datetime,
) -> CitationQueryScope
```

它复用现有 Run 水位计算，不按作品逐条查询。返回对象至少包含：

```json
{
  "requested_period": {"start_at": "...", "end_at": "..."},
  "calculated_period": {"start_at": "...", "end_at": "..."},
  "is_complete": false,
  "status": "partial",
  "reason": "projection_range_incomplete",
  "calculated_through": "..."
}
```

### 6.1 计算规则

1. 复用现有 `_resolve_period` 解析 `requested_period`；所有区间坚持左闭右开和带时区时间戳。
2. 调用现有 Run 投影范围计算，得到连续 `calculated_through`、状态及过期原因。
3. 结果为 `empty` 且请求范围内没有合格 Run 时，范围是完整空集：
   `calculated_period=requested_period`、`is_complete=true`，数值统计可安全为 0。
   "没有合格 Run" 包括两种情况："范围内没有任何 Run"，以及"范围内有 Run 但全部未通过
   完整性门禁"——完整性失败的 Run 永远不会投影，空集是终态事实而非未计算。
4. 水位覆盖请求结束点，且无 `pending` / `stale` / 版本失配时：
   `calculated_period=requested_period`、`status=complete`。
5. 水位落在请求区间内部时：

   ```text
   calculated_period = [requested_start, calculated_through)
   status = partial
   is_complete = false
   ```

   所有接口均在这一段内查询，而不是在完整请求范围内查询后各自决定是否隐藏结果。
6. 水位不存在或 `calculated_through <= requested_start` 时：
   `status=unavailable`、`calculated_period=null`。所有统计读接口返回一致的不可用状态和
   `null` 指标；此时没有实际区间，不能把 0 伪装为“请求范围内没有引用”。

`reason` 使用稳定编码，第一期包括 `projection_range_incomplete`、`projection_pending`、
`projection_stale`、`projection_unavailable`。调用方展示中文文案，不依赖错误码字符串作为文案。

`query_scope.status` 与现有 `data_scope.projection_status` 在兼容期内并存，映射规则如下
（以本表为唯一权威）：

| `projection_status` | `query_scope.status` 判定 |
| --- | --- |
| `empty` | 请求范围内无合格 Run → `complete`（完整空集，真实 0） |
| `completed` | 水位覆盖请求结束点 → `complete` |
| `pending` / `stale` / `failed` | 存在连续水位且落在请求区间内 → `partial`；水位不存在或 `calculated_through <= requested_start` → `unavailable` |

### 6.2 单作品状态的处理

`WorkProjectionRead` 保留原字段和状态机：`status`、`has_snapshot`、`is_current`、
`coverage_start_at`、`coverage_through_at`、`projected_event_count` 等。它回答的是“这件作品
的回扫/清理任务是否健康”，不是“是否应从列表中抹掉已物化事件数”。

只要共享 `calculated_period` 非空，`works[].citation_summary` 必须是对象，统计该作品在共享
事件关系 `E` 中的值。单作品覆盖不足时，保留 `projection.is_complete=false` 作为行级提示，
但不得以 0 或 `null` 覆盖统计值。

**新作品未完成回看的展示取舍：** 新导入作品在回看窗口（`[window_start_at, requested_at)`）内
的历史事件在回看完成前尚未物化，共享范围内返回的 `citation_summary` 是其**已物化事件数**，
不等于该作品请求范围内的最终引用数，数值可能暂时偏低。这是有意取舍：跨接口可对账性与统一
范围语义优先于单作品保守显示。代价由行级 `projection` 状态补偿：`status=processing/failed`
且 `has_snapshot=false` 时，前端必须将"处理中/处理失败"提示与数字一起展示（或优先展示状态），
不得把该数字单独呈现为最终零值；对应契约测试见 §10.2「新导入未命中」用例。

## 7. 读接口契约

### 7.1 统一数据范围对象

新增公共 `CitationQueryScope`，并统一放在每个成功响应的 `data.query_scope`：

| 字段 | 含义 |
| --- | --- |
| `requested_period` | 调用方原始请求对应的实际时区区间。 |
| `calculated_period` | 本次所有数字实际采用的区间；`unavailable` 时为 `null`。 |
| `status` | `complete` / `partial` / `unavailable`。 |
| `is_complete` | 是否已完整覆盖 `requested_period`。 |
| `reason` | 非完整或不可用的稳定原因码；完整时为 `null`。 |
| `calculated_through` | 连续投影水位；无水位时为 `null`。 |

保留现有 `period`、`data_scope`、`projection` 字段以兼容既有消费者；`query_scope` 是唯一的
范围权威来源。现有 `data_scope.calculated_through` 继续保留一个发布周期，但其值必须与
`query_scope.calculated_through` 相同；新增字段均为加法变更。

### 7.2 `/summary`

- `data.period` 继续表示 `requested_period`，避免改变既有字段语义。
- `data.query_scope` 返回上述共享范围对象；它是概览、列表、详情、趋势、证据和导出共同的
  范围权威来源。
- `overview`、`source_performance` 统一按 `calculated_period` 聚合事件表。
- `status=partial` 时仍返回数值，但前端必须以 `calculated_period` 说明“数据截至”。
- `status=unavailable` 时，所有范围相关数值（`cited_work_count`、`citation_count`、
  `citing_prompt_count`、信源排行中的范围统计）为 `null`，不能返回与 `works` 不一致的局部数字。
- `tracked_work_count` 是库存指标，不受时间范围影响，继续返回整数。

### 7.3 `/works`

- 分页响应 `data` 顶层新增 `query_scope`；各页必须返回完全相同的对象。
- `items[].citation_summary` 在 `complete` 和 `partial` 时始终为对象，按共享
  `calculated_period` 统计；`unavailable` 时为 `null`。
- `items[].calculated_period` 保留一个发布周期，并始终镜像顶层 `query_scope.calculated_period`；
  后续大版本移除该冗余字段。
- `sort_by=first_cited_at|last_cited_at|citation_count` 必须使用同一共享范围聚合；排序结果与返回
  的 `citation_summary` 不能再使用不同时间范围。
- `items[].citation_summary` 内的嵌套明细（`platforms`、`citing_prompts_preview`、
  `remaining_prompt_count` 等）同样只统计共享 `calculated_period` 内的已物化事件，不得在子结构
  中放宽或更换范围。
- `status=unavailable` 时引用类排序无可统计范围：`first_cited_at|last_cited_at|citation_count`
  排序统一退化为 `created_at`（与默认排序一致），且不得因此返回错误或空列表。
- `keyword`、`source_keyword`、`link_status` 只缩小作品库存；启用这些筛选时，列表总和是概览的
  子集，不适用跨接口总数相等断言。

### 7.4 详情、趋势、证据与导出

| 接口/产物 | 目标行为 |
| --- | --- |
| `GET /works/{work_id}` | 使用共享范围；部分时返回同一 `query_scope` 和该范围的作品统计。 |
| `GET /works/{work_id}/trend` | 仅对 `calculated_period` 逐日补零；响应同时保留请求范围与实际范围。 |
| `GET /works/{work_id}/citations` | 仅分页共享范围内的 `WorkCitationEvent`，并附 `query_scope`。 |
| `GET /works/export` | 作品汇总、引用明细和导出元数据均使用共享范围；文件首页写明请求范围、实际范围和完整性。 |

`summary`、列表、详情、趋势、证据和导出不得各自重新裁剪范围，也不得让一个接口读取完整
`requested_period`、另一个接口读取部分范围。

### 7.5 `allow_partial` 的兼容策略

当前参数仅在部分接口上控制“范围不完整时返回部分统计还是返回 `null`”，是造成不一致的根源。

实施后：

1. 第一发布周期继续接受 `allow_partial`，但不再改变数据范围或统计结果；响应始终按本设计的
   共享范围返回。
2. 在 OpenAPI、接口文档和响应中将该参数标记为 deprecated，并在监测侧 change-note 说明。
3. 下一主版本移除该参数。若未来确有“严格最终数据”需求，新增明确的独立策略参数，不复用
   `allow_partial`；该需求不属于本次实现范围。

## 8. 实现边界与迁移步骤

### 8.1 服务边界

- 在投影读服务中实现 `resolve_citation_query_scope`，并让现有 Run 状态范围函数只作为其底层输入。
- 提供基于 `CitationQueryScope` 的事件过滤条件构造器；禁止各读取服务自行拼装
  `business_at` 边界。
- `get_projected_summary`、`load_projected_work_analytics`、作品排序、详情、证据、趋势和导出
  均接收同一 `CitationQueryScope`。
- 作品级 `resolve_projection_coverage` 仅序列化诊断状态，移除其对
  `citation_summary` 置 `null` 或重算不同区间的职责。

### 8.2 数据库与任务

- 不新增表、不修改事件/日表唯一约束、不执行 Alembic migration。
- 不修改 `geo_work_citation_event` 的 URL 精确匹配、`business_at`、`stat_date` 或事实版本规则。
- 不修改 Dispatcher、Actor、重试、租约、背压和 Scheduler；它们继续决定水位何时推进。

### 8.3 前端迁移

- 查询条件变化时，`summary` 与 `works` 继续并发请求，但以各自返回的 `query_scope` 校验并展示
  `calculated_period`；正常情况下它们必须相同。
- `status=partial` 时显示“统计截至 {calculated_period.end_at}”，统计数字可展示但不得标为最终。
- `status=unavailable` 时显示“当前范围正在计算”，不把 `null` 或缺失字段格式化为 0。
- 移除 `citation_summary?.citation_count ?? 0` 对缺失统计的兜底；仅当对象存在且
  `citation_count===0` 时显示真实零值。
- 作品行的 `projection` 继续展示回扫、失败、过期等行级提示，不能覆盖共享统计区间说明。

## 9. 错误处理、可观测性与安全

- 保持项目、租户、软删除、平台、时间格式和最大 366 天范围校验不变。
- `unavailable` 是成功响应中的数据状态，不以重试异常、500 或伪造零值表示。
- 保持 `projection_range_incomplete` 兼容，并逐步将展示依赖迁移到 `query_scope.status/reason`。
- 为每次范围解析记录结构化日志：项目 ID、请求范围、实际范围、状态、原因、Run 水位和耗时；
  不记录 URL、Prompt 正文或凭证。
- 新增监控指标：完整/部分/不可用响应计数、投影滞后秒数、跨接口对账测试失败计数。

## 10. 测试与验收

### 10.1 Red：先固定现有缺陷

新增失败测试，构造项目存在已物化引用事件、但 `calculated_through < requested_end` 的场景：

1. `/summary` 当前返回数值，而 `/works` 当前把同一作品统计置 `null`；该测试证明缺陷存在。
2. 前端契约测试确认 `null` 不能被解释为真实 0。

### 10.2 Green：统一范围回归

| 场景 | 断言 |
| --- | --- |
| 范围完整 | `query_scope.status=complete`；概览与全分页列表引用数相等。 |
| 水位落在请求中间 | 所有接口 `status=partial`、`calculated_period` 相同；概览与全分页列表引用数相等。 |
| 请求完全晚于水位 | 所有接口 `status=unavailable`；范围指标统一为 `null`，无单接口残留数字。 |
| 无合格 Run | `status=complete` 的完整空范围，相关数字均为真实 0。 |
| 平台筛选 | 概览、列表、详情、证据和导出均使用相同平台及实际区间。 |
| 列表排序 | 按引用数/首次/最后引用排序时，排序用值与响应 `citation_summary` 同范围。 |
| 作品筛选 | 列表总和可为概览子集，但 `query_scope` 不改变。 |
| 新导入未命中 | 在可用范围内返回其已物化事件数（可能为 0），投影状态不覆盖统计对象；前端按 §6.2 展示取舍规则展示。 |
| 作品回扫覆盖不足 | 统计仍来自共享事件集；行级 `projection` 透明报告覆盖不足。 |
| 导出 | 文件中的汇总、明细、范围元数据与 API 共享范围一致。 |

### 10.3 验收标准

1. 在无作品专属筛选且汇总全部分页时，概览和作品列表在每个完整或部分场景中均可对账。
2. `partial` 响应永远包含非空、左闭右开的 `calculated_period`；所有同一次筛选的读接口一致。
3. `unavailable` 不出现“概览有数字、列表无数字”或“前端将未知显示为 0”。
4. 现有事件匹配、日桶重建、租户隔离、平台筛选和时间语义无回归。
5. `allow_partial` 不再改变统计结果，且兼容/废弃行为有 API 测试和 change-note 记录。
6. 前端页面能清楚区分完整、部分和不可用统计，不把状态字段当作数字字段处理。
7. 跨接口对账断言进入自动化回归：无作品专属筛选时，循环取回 `works` 全部分页并求和
   `citation_summary.citation_count`，与 `summary.overview.citation_count` 在 `complete` 与
   `partial` 场景下相等；该断言同时作为 §9 对账监控指标的测试来源。

## 11. 文档与发布要求

实施功能分支应：

1. 更新 `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 的范围、`allow_partial`、
   `summary` 与 `works` 契约；功能分支按仓库规则以 change-note 承接总文档变更。
2. 新增 `docs/change-notes/work-citation-query-consistency.md`，记录契约变化、页面影响、测试、
   运行和部署影响。
3. 在 `test` 或指定文档集成分支中，将 change-note 集成到监测侧总 API 文档和原型映射。
4. 不需要数据库迁移；发布前确认投影 Scheduler 和 Worker 正常运行，并观察部分统计比例与水位滞后。

## 12. 风险与取舍

| 风险 | 应对 |
| --- | --- |
| 部分统计仍被误当作最终指标 | 顶层统一 `query_scope`、明确“截至”文案、导出元数据和前端测试共同约束。 |
| 新旧前端对 `citation_summary=null` 的处理不同 | 保留一个发布周期的兼容字段，发布说明明确迁移规则并使用契约测试覆盖。 |
| 不同接口各自实现范围裁剪后再次分叉 | 只允许共享范围服务产生 `calculated_period`，代码审核禁止读取服务重复拼接边界。 |
| 作品级覆盖提示与共享统计被混淆 | 明确 `projection` 是诊断元数据；统计含义只由顶层 `query_scope` 定义。 |
| 作品库存筛选造成与概览不可对账 | 文档和前端注明：关键词、信源、链接状态筛选后的列表为概览的子集。 |

## 13. 完成标准

本设计实施完成的标志是：在投影读模式下，所有作品引用统计接口都基于同一
`CitationQueryScope`；完整时返回请求范围统计，部分时返回同一实际范围统计，不可用时统一声明
不可用；不再出现 `summary` 已有引用数而 `works` 将构成这些引用的作品统计改写为 `null` 或由前端
显示为 0 的情况。
