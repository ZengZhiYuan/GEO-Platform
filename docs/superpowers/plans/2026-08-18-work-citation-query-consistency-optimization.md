# 作品引用追踪查询一致性优化实施计划

> **For Codex:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task by task.

**Goal:** 在投影读模式下，以项目级连续投影水位生成唯一的实际统计区间，使 `summary`、`works`、详情、趋势、证据和导出使用同一事件关系；完整、部分和不可用状态可辨识、可对账，且不再由 `allow_partial` 造成接口间不同结果。

**Architecture:** 在投影读层引入内部不可变的 `ResolvedCitationQueryScope`（携带可用于 SQL 的时区时间）及其公共响应模型 `CitationQueryScope`。范围解析器是唯一可以决定 `calculated_period` 的入口；事件筛选、聚合、排序、趋势、证据与导出都接收该对象。作品级 `projection` 继续描述回扫诊断状态，但不得再改写共享区间中的引用统计。`unavailable` 是带明确范围元数据的成功响应，不伪造零值。

**Tech Stack:** FastAPI、Pydantic v2、SQLAlchemy 2.0、SQLite pytest fixtures、openpyxl、项目既有结构化 logging。

**Spec:** [作品引用追踪查询一致性优化设计](../specs/2026-08-18-work-citation-query-consistency-optimization-design.md)；读取侧基线及未被本设计覆盖的投影规则见 [作品引用投影并发与增量调度优化设计](../specs/2026-08-15-work-citation-projection-concurrency-optimization-design.md)。

**Global Constraints:**

- 当前工作树已有用户修改的 `docs/geo-monitor/设计文档.md`；实施期间不得修改、格式化或覆盖该文件。
- 不新增表、不写 Alembic migration，不修改 URL 精确匹配、事件唯一键、`business_at/stat_date`、Run 生命周期、Dispatcher、Actor、Scheduler、租约、重试或背压。
- 所有范围均为项目时区下的左闭右开区间 `[start_at, end_at)`；复用 `_resolve_period` 的输入校验（含 366 天上限）和项目/租户/软删除边界。
- 仅 `ResolvedCitationQueryScope` 可以确定统计时间边界；任何读服务不得重新裁剪 `requested_period`，也不得以作品级 coverage 改写统计数。
- 投影读开关关闭时保留现有实时读路径，并构造 `complete` 的等效 scope（`calculated_period=requested_period`），作为可回滚兼容行为；投影读开关开启时必须使用新解析器。
- 不新增假指标 SDK。当前仓库没有 Prometheus/OpenTelemetry 写入设施时，复用结构化日志输出稳定指标事件，由现有日志采集端提取计数与水位延迟；不得引入仅进程内有效的计数器。
- `allow_partial` 在一个发布周期内继续被 API 接受，但不影响任何结果；下一主版本才移除。所有新增响应字段为加法变更。
- 前端目录当前只有监测首页占位实现，未包含作品引用追踪页面或其测试。此计划不臆造前端页面；以 API 契约测试、专业接口文档和 change-note 作为前端交付物，并把真实前端迁移列为上线前的独立消费方验收。
- 代码修改后，如仓库出现 `.codegraph/`，按仓库规则执行 `codegraph status`、`codegraph sync`、`codegraph status`；当前工作树没有该索引时跳过。

## 文件结构与职责

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_monitoring/work_citation_schemas.py` | 新增公共 `CitationQueryScope`；把不可用状态下允许为 `null` 的范围指标明确为可空；为各读取响应挂接顶层范围对象。 |
| `backend/app/geo_monitoring/services/work_citation_projection_read.py` | 实现项目级范围解析、合格 Run/空集判定、共用事件条件和 projected 聚合入口；将作品 coverage 限定为诊断序列化。 |
| `backend/app/geo_monitoring/services/work_citation_tracking.py` | 将 summary、列表、详情、证据、趋势、导出行读取全部改为消费同一 scope；统一不可用与排序回退语义。 |
| `backend/app/geo_monitoring/services/work_citation_files.py` | 复用列表和明细的 scope，在工作簿首页写入请求区间、实际区间、完整性与原因。 |
| `backend/app/geo_monitoring/api/work_citation_tracking.py` | 返回包含 `query_scope` 的分页/证据响应；将遗留 `allow_partial` 标为 deprecated 且仅兼容接收。 |
| `backend/tests/geo_monitoring/test_work_citation_projection_api.py` | 覆盖 scope 三态、跨接口对账、排序、分页、平台和作品级状态的主回归。 |
| `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` | 覆盖 API/OpenAPI 兼容、导出元数据、导入新作品和 Excel 内容。 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | 更新专题接口契约、字段含义、前端渲染规则和 deprecated 参数说明。 |
| `docs/change-notes/work-citation-query-consistency.md` | 记录监测侧契约变化、页面影响、兼容期、验证、无迁移与发布观察要求。 |

## 实施任务

### 1. 先把现有不一致行为固定为红灯 API 契约

**Files:**

- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Step 1 — 写会在当前代码失败的跨接口用例。**

基于现有 `_seed_run_state`、`_seed_work_state`、`_seed_works_citation_facts` 等 fixture，构造：请求区间内有已物化事件、但连续水位落在 `requested_end` 前。调用同一项目、时间和平台条件下的 `summary` 与 `works`，断言目标契约：

```python
assert summary["query_scope"]["status"] == "partial"
assert summary["query_scope"]["calculated_period"] == works["query_scope"]["calculated_period"]
assert summary["overview"]["citation_count"] == sum(
    item["citation_summary"]["citation_count"] for item in all_work_pages
)
```

将现有 `test_works_projection_out_of_range_defaults_to_null_and_range_incomplete` 改名为表达新行为的测试；保留它的 fixture 语义以直接证明旧代码会把列表项改为 `null`。用 `page_size=1` 读取多页，确保不变量不是只对首页成立。

**Step 2 — 写三态和兼容参数的红灯测试。**

新增或扩展下列测试，并在当前实现上运行它们确认失败：

- `complete`：水位覆盖请求结束点，`calculated_period == requested_period`，概览与所有列表页引用数相等。
- `partial`：水位位于区间中间；summary、works、详情、趋势、证据的 `query_scope` 完全相同。
- `unavailable`：水位不存在或不超过请求开始点；范围统计为 `null`，列表保留作品库存且每项 `citation_summary is None`，而不是把未知值写成 0。
- `empty`：请求内无合格 Run（包括没有 Run，以及 Run 全部未通过完整性门禁）；这是完整空集，`status=complete` 且范围统计为真实 0。
- 对 `allow_partial=true` 和 `false` 发出相同请求，断言 body 中统计、scope 和排序完全一致；OpenAPI 中参数标记为 deprecated。

**Step 3 — 运行红灯验证。**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "projection and (range or partial or scope)"
```

Expected: 新契约用例失败，失败原因是没有 `query_scope`、`works` 在不完整范围返回 `citation_summary=null`，或 `allow_partial` 仍改变输出；既有无关测试不应被修改来掩盖失败。

### 2. 建立唯一的范围领域对象和公共响应契约

**Files:**

- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_read.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`

**Step 1 — 先为纯范围解析添加直接服务测试。**

在现有投影 API 测试文件中增加最小的 service-level 断言（复用同一 SQLite session fixture），覆盖合格 Run 的连续水位、首个 `pending/stale/failed/版本失配` 截止、无合格 Run 的完整空集，以及 `calculated_through <= requested_start` 的不可用情形。每个测试确认内部 `calculated_start/end` 与公共 payload 的 ISO 字符串一致、没有右端点包含错误。

**Step 2 — 定义两个职责分离的类型。**

在 `work_citation_projection_read.py` 定义 frozen `ResolvedCitationQueryScope`，持有用于 SQL 的 `requested_start`、`requested_end`、`calculated_start|None`、`calculated_end|None`、`status`、`reason`、`calculated_through|None`，以及 `is_complete` 与 `has_calculated_period` 便捷属性。它提供唯一的 `to_payload()` 序列化入口。

在 `work_citation_schemas.py` 新增公共 Pydantic `CitationQueryScope`：

```python
class CitationQueryScope(BaseModel):
    requested_period: CitationTrackingPeriod
    calculated_period: CitationTrackingPeriod | None
    status: Literal["complete", "partial", "unavailable"]
    is_complete: bool
    reason: str | None
    calculated_through: str | None
```

为 `CitationTrackingSummaryData`、`CitationTrackingPage`、`TrackedWorkDetail`、`WorkCitationEvidencePage` 和 `WorkCitationTrendData` 增加顶层 `query_scope`。列表分页的 `total` 仍是库存数量 `int`；仅证据分页在 `unavailable` 时将其范围总数覆写为 `int | None`。趋势在不可用时返回空 `items`，不生成“全 0”日期桶。

将 `CitationTrackingOverview` 的 `cited_work_count`、`citation_count`、`citing_prompt_count` 改为 `int | None`，保留 `tracked_work_count: int`。信源排行中属于请求范围的计数同样可空，发布作品库存数保持整数。`WorkCitationSummary` 只在没有计算区间时整体为 `None`，在 complete/partial 时始终是完整对象（各计数可为真实 0）。

**Step 3 — 实现 `resolve_citation_query_scope`。**

在 `work_citation_projection_read.py` 实现：

```python
def resolve_citation_query_scope(
    db: Session,
    project_id: int,
    requested_start: datetime,
    requested_end: datetime,
) -> ResolvedCitationQueryScope: ...
```

它复用现有 Run 水位计算和合格 Run 门禁，而非逐作品查询；明确区分：

1. 请求范围内没有合格 Run（含所有 Run 失败完整性门禁）→ `complete` 的完整空集；
2. 连续水位覆盖结束点且没有 pending/stale/失配 → `complete`；
3. 水位在范围内部 → `partial`，实际区间为请求前缀；
4. 无水位或不超过开始点 → `unavailable`，实际区间为 `None`。

只使用设计定义的稳定 reason：`projection_range_incomplete`、`projection_pending`、`projection_stale`、`projection_unavailable`。将旧 `get_projection_scope` 收敛为解析器的底层输入，保留其兼容字段；保证 `data_scope.calculated_through` 在兼容期镜像 `query_scope.calculated_through`。

**Step 4 — 提供唯一的事件条件构造器。**

重构 `_event_range_conditions` 或新增等价 helper，使其接收 `ResolvedCitationQueryScope`，并且仅在 `has_calculated_period` 时产出：项目 ID、未软删作品、`business_at >= calculated_start`、`business_at < calculated_end` 和可选平台条件。`unavailable` 由调用方显式跳过聚合，不把 `None` 变成请求全区间。

**Step 5 — 运行范围单元与模式序列化测试。**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "scope or empty or unavailable"
```

Expected: 三态、ISO 时间、左闭右开边界和 response schema 均通过；之前写入的跨接口红灯仍可能失败，直到任务 3 完成。

### 3. 把 summary 与 works 收敛到同一事件关系和同一排序值

**Files:**

- Modify: `backend/app/geo_monitoring/services/work_citation_projection_read.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`

**Step 1 — 把 projected 聚合函数改为接受 scope。**

将 `get_projected_summary` 和 `load_projected_work_analytics` 的 `start_at/end_at` 参数替换为同一个 `ResolvedCitationQueryScope`，并通过任务 2 的条件构造器筛选 `geo_work_citation_event`。`summary` 对事件关系 `E` 全局聚合，列表以同一 `E` 按 `work_id` 聚合后左连接当前作品库存；保留当前跨日期 prompt 从事件表精确去重的实现，不用日表替代。

`unavailable` 不查询或展示范围事件：summary 的范围字段返回 `None`，列表仍按库存返回作品与 `total`，所有 `citation_summary=None`。`complete`/`partial` 必须为每个未删除作品构造 `WorkCitationSummary`，即使该作品在 `E` 内没有事件，也要返回真实 0 与空平台/提示列表。

**Step 2 — 让服务一次解析并传递 scope。**

在 `get_summary` 与 `list_works` 内先调用 `_resolve_period`，再只调用一次 `resolve_citation_query_scope`。把 scope 接给所有聚合和 payload 生成；非投影读开关路径构造 requested=calculated 的 `complete` scope，继续使用原始事实聚合。

为避免元组扩展造成导出或调用方漏接，令 `list_works` 返回私有 `WorkCitationListResult(items, total, query_scope)` dataclass（或等价命名结果对象），由 API 和导出共同使用。路由不要继续用无法加入额外元数据的通用 `paginate`，而要显式 `success({"items", "total", "page", "page_size", "query_scope"})`，保持现有分页字段不变。

**Step 3 — 移除作品 coverage 对统计的否决。**

保留 `resolve_projection_coverage` 对 `WorkProjectionRead` 的序列化以及 `coverage_*`、`is_current`、`is_complete`、`has_snapshot`、错误码的诊断含义；删除其把 `citation_summary` 置空、将不同作品按不同区间分组后再次聚合的分支。`TrackedWorkListItem.calculated_period` 在一个发布周期内始终镜像顶层 scope，详情同理。

当新导入作品仍 `processing/failed` 且 `has_snapshot=false` 时，只要 scope 可计算也返回其在 `E` 内的对象统计（可能是 0），同时原样返回投影状态；测试不得允许状态覆盖引用对象。

**Step 4 — 同范围排序与不可用回退。**

在 scope 可计算时，`citation_count`、`first_cited_at`、`last_cited_at` 的 SQL 聚合/排序使用与返回 `citation_summary` 完全相同的条件。scope 为 `unavailable` 时，三种引用类排序统一降级为 `created_at`（再以 ID 作为稳定 tie-breaker），不报错、不清空库存列表。`keyword`、`source_keyword`、`link_status` 只能限制库存集合，不能改变 scope。

**Step 5 — 运行跨接口与性能回归。**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "summary or works or sort or pagination or partial"
```

Expected: 红灯对账测试转绿；已有批量读取/无 N+1 测试仍通过，且数据库查询数不会因新增 scope 被按作品放大。

### 4. 将详情、趋势、证据和导出行统一接入共享范围

**Files:**

- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Step 1 — 为所有次级读取补充红灯覆盖。**

在同一部分范围场景下，分别调用 `GET /works/{id}`、`/trend`、`/citations` 与导出接口，先断言它们与 summary/works 的 `query_scope` 相同；现有代码缺少 scope 或仍用请求全区间时应失败。再加入平台筛选、精确边界和 `unavailable` 测试。

**Step 2 — 详情和证据使用同一个 scope。**

在 `get_work_detail`、`list_work_citations` 和 `get_export_citation_rows` 内遵循“解析一次、传入一次”的方式：接收或解析 `ResolvedCitationQueryScope` 后，所有事件行、平台、Prompt 预览及 remaining count 使用相同条件。证据响应顶层增加 `query_scope`；不可用时响应 `items=[]`、范围 `total=None`、保留 `projection` 诊断信息，绝不把未知证据总数表现为 0。

**Step 3 — 趋势只为实际区间补零。**

`get_work_citation_trend` 对 `scope.calculated_period` 产生日桶，保持现有精确 `business_at`、平台过滤和 prompt 去重；不要对请求尾部未投影日期补 0。响应保留 `period=requested_period`，另加 `query_scope`。不可用时 `items=[]`，完整空集时才生成请求区间内真实全 0 日桶。

**Step 4 — 统一导出生成链。**

`build_export_workbook` 从 `WorkCitationListResult` 接收 scope，并把同一 scope 传给明细导出函数，不允许它重新依据 start/end 解析。创建首张 `查询范围` 工作表（置于 `作品汇总` 前），固定写入：请求开始、请求结束、实际开始、实际结束、状态、是否完整、原因、计算水位、平台筛选；日期使用 ISO 带时区文本。随后两张既有工作表只写实际区间数据：部分范围的“尾段”不混入明细；不可用时作品汇总的范围统计单元格为空、引用明细为空。

更新 `test_export_contains_summary_and_citation_detail_sheets` 以验证新首张元数据表及原有两张表仍存在，补充断言 Excel 文本不包含 URL/Prompt 以外的敏感信息，并保留公式注入转义测试。

**Step 5 — 运行次级接口回归。**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "detail or citations or trend or export"; backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "export"
```

Expected: 所有读产物都报告同一 scope；平台、时间边界、日桶与 Excel 公式安全测试持续通过。

### 5. 完成 API 兼容、可观测性和前端交付契约

**Files:**

- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_read.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Add: `docs/change-notes/work-citation-query-consistency.md`

**Step 1 — 将兼容参数明确标为废弃而非删除。**

为 works 和 detail 的 `allow_partial` 使用 FastAPI `Query(..., deprecated=True, ...)`，描述为“已废弃；始终返回 `query_scope` 所示的统一实际统计范围”。路由仍可向服务传入该值，但服务签名要删除其对范围/结果的任何条件分支；可在兼容期保留未使用形参并注明删除版本。扩展 OpenAPI 测试，确认两个 API 前缀均暴露 deprecated 标志。

**Step 2 — 记录安全的结构化范围事件。**

在 `resolve_citation_query_scope` 的出口记录一次结构化日志，字段固定为：`event=work_citation_query_scope_resolved`、`project_id`、requested/calculated 开始结束、status、reason、calculated_through、耗时毫秒；不记录 URL、Prompt、用户输入原文或凭证。对 complete/partial/unavailable 与水位滞后秒数输出可被日志平台提取的数值字段；以跨接口对账 pytest 成功/失败作为 CI 指标来源，不新增虚假的进程内监控器。为 logger payload 写单元测试，确认字段完整且敏感字符串不进入事件。

**Step 3 — 更新前端消费契约和发布记录。**

在专题对接文档中给出 complete/partial/unavailable 的响应示例、`requested_period` 与 `calculated_period` 的区别、`null` 与真实 0 的渲染规则、作品行 `projection` 的诊断用途、新导入作品“已物化数可能偏低”的展示取舍、筛选后不适用概览对账及 `allow_partial` 的废弃期。文档应要求前端：

- partial 显示“统计截至 `calculated_period.end_at`”；
- unavailable 显示计算中，不能将缺失范围字段格式化为 0；
- 仅在 `citation_summary` 对象存在且数值为 0 时显示真实零；
- processing/failed 的行级投影提示与数字同时显示或优先显示。

新增 change-note，写清接口加法字段、废弃参数、没有迁移/无配置变更、当前前端代码库没有可改的引用追踪页面、需要前端消费方按上述契约验收，以及上线后要观察 partial/unavailable 比例和水位滞后。不要在功能分支修改 `docs/API接口文档.md` 或 `docs/原型功能_API映射整合精简版.md`；在 `test` 或指定文档集成分支再由 change-note 同步。

**Step 4 — 执行文档与 OpenAPI 验证。**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "openapi or allow_partial or scope"
git diff --check
```

Expected: `allow_partial` 仍可调用但不影响输出，OpenAPI 标识弃用；文档链接、示例字段与 diff 均无格式错误。

### 6. 做全量专项验证、发布演练和交付审查

**Files:**

- Verify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Verify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Verify: `backend/tests/geo_monitoring/`
- Verify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Verify: `docs/change-notes/work-citation-query-consistency.md`

**Step 1 — 执行专项和监测域回归。**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

Expected: 全部通过。若第一个命令与第二个命令有相同失败，先按失败定位，不为通过测试而弱化跨接口不变量。

**Step 2 — 进行 API 数据不变量审查。**

用测试 fixture 覆盖全部分页，并逐项人工核对：

```text
无作品专属筛选 + complete/partial：
summary.overview.citation_count
== sum(page.items[*].citation_summary.citation_count)

unavailable：
summary 与 works 的 query_scope 都为 unavailable；
所有范围统计为 null；作品库存 total 仍为整数。
```

同时确认带平台筛选仍可对账，带 keyword/source_keyword/link_status 时 scope 不变但列表可为概览子集。

**Step 3 — 做发布前边界检查。**

确认没有 migration、没有 scheduler/worker 行为变更、没有明文凭证；投影读开关关闭的实时回退路径保持原测试通过。发布演练中检查 Scheduler/Worker 正常运行，并从结构化日志观察部分/不可用比例和水位滞后；若持续 unavailable，不以 API 回滚掩盖，而先排查 Run 完整性与投影队列。

**Step 4 — 检查工作树与文档集成边界。**

Run:

```powershell
git diff --check
git status --short
```

Expected: 无 whitespace 错误、无乱码或敏感信息；仅包含本计划所列实现文件与文档。再次确认不触碰用户已有的 `docs/geo-monitor/设计文档.md`。功能分支不创建迁移、不提交、不推送；总 API/原型文档的同步仅在指定集成分支执行。

## 前端消费方上线前验收清单（当前工作树外）

当前 `frontend/` 尚无作品引用追踪界面，无法在此工作树实施或运行页面测试。接口消费者接入时必须在其实际前端项目完成下列验收后再发布：

1. 同一查询条件并发请求 summary/works，校验并展示相同的 `query_scope`；若不一致，显示数据状态异常而不是混合展示数字。
2. `partial` 显示实际截止时间；`unavailable` 显示“正在计算”且禁用将 null 归零的格式化逻辑。
3. 新导入且回扫未完成的作品，同时显示已物化数与 `projection` 状态，不能把数值当作最终统计。
4. 在无作品专属筛选时，开发/测试环境以全分页列表对账概览；在库存筛选开启时标明“筛选子集”。

## 实施计划自检

- 设计 §0–§8 的覆盖规则、共享 scope、空集、三态、单作品状态、六类读产物和 `allow_partial` 均有对应任务。
- 设计 §9 的安全日志与指标映射、§10 的 Red/Green/全分页对账、§11 的 change-note/文档集成、§12 的风险缓解均被列为可验证步骤。
- 未遗留待办占位、占位实现或不具名的“后续处理”；无法在当前仓库执行的前端页面改造已明确为独立消费方验收，而非伪造前端改动。
