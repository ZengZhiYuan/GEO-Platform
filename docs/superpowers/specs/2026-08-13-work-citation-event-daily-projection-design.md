# 作品引用事件与日汇总投影开发设计

**日期：** 2026-08-13

**状态：** 已确认

**分支：** `dev-feat/zzy-optimize_work_citation_tracking_logic`

**范围：** 作品引用事件持久化、按日聚合、趋势查询、Run 发布投影、失败采集补录后的历史重算、作品与 URL 别名历史回算、查询迁移、上线与对账

**不在范围：** 新建 AI 采集流程、修改第三方 Provider 协议、使用 LLM 计算确定性指标、自动重生成既有报告文件、改变作品 URL 精确匹配规则

## 1. 背景与问题

当前作品引用追踪以 `geo_observation_citation` 为唯一引用事实源。查询时将项目内有效的
`geo_tracked_work_url_alias` 与引用事实按版本化 URL 匹配键实时连接，再关联
`geo_observation`、`geo_monitor_run`、Prompt、平台和品牌事实，计算概览、作品汇总、信源排行与引用证据。

现有设计能够保证确定性和可审计性，但随着以下数据持续增长，项目级实时查询会逐渐面临性能和超时风险：

- `geo_tracked_work` 与 `geo_tracked_work_url_alias` 的作品库存持续增长；
- `geo_observation` 与 `geo_observation_citation` 持续累积；
- 页面需要查询 7、30、90 天或更长时间范围；
- 概览需要 `JOIN + DISTINCT + GROUP BY`；
- 作品列表支持按首次引用时间排序；
- 新增“每个作品按天展示引用次数趋势”的需求；
- 多用户同时刷新概览、作品列表、趋势和导出。

版本化哈希索引能够快速缩小 URL 匹配候选，但不能消除大时间范围内实时去重、聚合、排序和多表门禁连接的成本。因此，本设计把当前查询时临时形成的“作品引用事件”持久化，并在其上建立稀疏的日汇总投影。

## 2. 已确认决策

1. 新增作品引用事件事实表和作品引用日汇总表，不只新增一张单层快照表。
2. 引用事件粒度固定为 `work_id + observation_id`；同一回答命中同一作品的多条 Citation 只产生一个引用事件。
3. 日汇总粒度固定为 `work_id + stat_date + platform_code`，支持日期趋势与任意平台组合求和。
4. 不给无引用作品写零值日记录；趋势缺失日期由查询层补零。
5. 日汇总只承载可安全聚合的指标；跨日期、跨平台的精确 Prompt 去重由事件事实表计算。
6. 普通 Run 与补录后 Run 使用同一投影入口：只有分析完成且事实完整性门禁通过后才能发布投影。
7. 失败采集补录接口本身不直接重算。只有实际恢复 Observation、完成强制重分析并重新通过完整性门禁后，才重建该 Run 的引用投影。
8. 统计业务归属时间统一使用冻结的 `MonitorRun.completed_at`，不得使用补录落库时间覆盖历史周期。
9. Run 投影采用“完整替换该 Run 事件 + 重建受影响日桶”，禁止直接在旧汇总值上做 `+N/-N`。
10. 新作品、新 submitted/redirect/canonical 别名支持定向历史回算，不要求等待新的监测 Run。
11. 所有统计继续由 SQL/Python 确定性计算；LLM、Provider 品牌字段和网页元数据不得生成或覆盖引用计数。
12. 本功能新增三张投影表中的所有时间戳列统一使用 PostgreSQL `TIMESTAMPTZ`；SQLAlchemy ORM 统一声明为 `DateTime(timezone=True)`，应用写入带时区时间。`stat_date` 是业务自然日而非时间戳，继续使用 `DATE`。

## 3. 目标与非目标

### 3.1 目标

1. 将作品引用概览、列表、趋势和导出汇总从原始大表实时连接迁移到投影表。
2. 保留精确的作品、回答、Prompt、平台和 Run 追溯关系。
3. 支持每件作品按项目业务日期查询引用次数趋势。
4. 支持补录、晚到 callback、Run 重分析和算法升级后的历史修正。
5. 重复 API、重复 Actor 消息和并发 callback 不得造成重复计数。
6. 新增作品或 URL 别名后能够回算约定历史范围内的既有引用。
7. 投影延迟、失败、版本和水位可观测、可重试、可对账。
8. 页面统计、引用证据和导出使用一致的业务时间口径。

### 3.2 非目标

- 不改变 `geo_observation_citation` 的引用事实真源地位。
- 不把命中的 Citation 详情、引用摘要或完整品牌集合复制到日汇总表。
- 不在采集或分析数据库长事务内执行项目级历史聚合。
- 不使用 JSON 数组保存 Prompt ID 集合来模拟精确去重。
- 不因补录修改原 Run 的 `started_at/completed_at/finished_at`。
- 不因投影重算伪造旧的 `created_at/updated_at` 审计时间。
- 第一阶段不强制引入表分区；是否分区依据生产行数和查询计划决定。

## 4. 术语与时间语义

### 4.1 四类时间

| 名称 | 建议字段 | 数据库类型 | 来源 | 语义 |
| --- | --- | --- | --- | --- |
| 监测业务归属时间 | `business_at` | `TIMESTAMPTZ` | `MonitorRun.completed_at` | 该引用属于哪个监测周期 |
| 业务日期 | `stat_date` | `DATE` | `business_at` 按项目时区换算 | 日趋势与日汇总分桶；它不是时间戳 |
| 来源事实到达时间 | `source_collected_at` | `TIMESTAMPTZ` | `Observation.collected_at` | 回答实际成功写入本地的时间 |
| 投影处理时间 | `projected_at/rebuilt_at` | `TIMESTAMPTZ` | 当前数据库时间 | 事件或日桶何时被计算/修正 |

### 4.2 时间戳类型规范

本功能新增表中的时间戳列全部采用 PostgreSQL `TIMESTAMP WITH TIME ZONE`（简称 `TIMESTAMPTZ`），不得使用 `TIMESTAMP WITHOUT TIME ZONE`。对应 ORM 字段统一使用：

```python
mapped_column(DateTime(timezone=True), ...)
```

具体要求：

1. 应用层只向这些字段写入 timezone-aware `datetime`，禁止写入 naive datetime；
2. 数据库内部以绝对时间语义保存，API 输出 RFC 3339/ISO 8601 且必须带 `Z` 或明确 UTC offset；
3. `business_at` 从现有 Run 时间读取时，必须通过项目统一时间工具解释和转换，禁止在 SQL/应用中静默把 naive 值当作本机时区；
4. `stat_date` 必须由 `business_at` 转换到 `MonitorProject.timezone` 后截取自然日，不能先转 UTC 再直接取日期；
5. `CURRENT_TIMESTAMP`、租约截止时间和审计时间均以 `TIMESTAMPTZ` 语义生成与比较；
6. `stat_date` 是业务维度键，只包含年月日，必须继续使用 `DATE`，不得为了“全部时间字段”而改成当天零点 `TIMESTAMPTZ`。

当前失败采集补录会把 `Observation.collected_at` 写为补录成功落库时间，但明确保持
`MonitorRun.completed_at` 和 `finished_at` 不变。因此 `Observation.collected_at` 只适合表示事实到达时间，不能继续作为作品引用趋势的业务归属时间。

### 4.3 统一归属规则

所有普通采集、晚到 callback 和手工补录恢复的作品引用事件统一采用：

```text
business_at = MonitorRun.completed_at
stat_date = DATE(business_at AT TIME ZONE MonitorProject.timezone)
```

不得只对补录数据采用 Run 时间、普通数据仍采用 Observation 时间。否则同一 Run 可能跨日期拆分，且普通数据与补录数据使用不同口径。

可发布 Run 如果缺少 `completed_at`，投影任务必须失败并记录 `missing_run_completed_at`，不得回退到当前时间、`Observation.collected_at` 或 Actor 执行时间。

### 4.4 补录示例

```text
Run 原完成时间：  2026-08-10 18:30:00+08:00
手工补录时间：    2026-08-13 10:00:00+08:00
投影重算时间：    2026-08-13 10:05:00+08:00
日汇总归属日期：  2026-08-10
```

补录可以把 8 月 10 日某作品的 `citation_count` 从 8 修正为 11，但不得在 8 月 13 日新增 3 次业务引用。

## 5. 总体架构

```text
ObservationCitation（唯一原始引用事实）
        +
TrackedWorkUrlAlias（作品可审计 URL 集）
        │
        │ Run/作品定向投影
        ▼
geo_work_citation_event
作品 × Observation 精确引用事件
        │
        │ 受影响桶确定性重建
        ▼
geo_work_citation_daily
作品 × 业务日期 × 平台日汇总
```

另增加一个轻量运行状态表 `geo_work_citation_projection_state`，用于 Run 级投影认领、版本、水位、失败重试和可观测性。前两张表是业务读模型，状态表是异步投影控制面。

## 6. 数据模型

### 6.1 `geo_work_citation_event`

一行表示“一件有效追踪作品在一条可发布 Observation 中至少被引用一次”。建议字段如下：

| 字段 | 类型 | 空值 | 说明 |
| --- | --- | --- | --- |
| `id` | BigInteger | 否 | 项目统一主键 |
| `tenant_id` | BigInteger | 是 | 复用现有租户语义 |
| `project_id` | BigInteger | 否 | 项目隔离与查询 |
| `work_id` | BigInteger | 否 | `geo_tracked_work.id` |
| `observation_id` | BigInteger | 否 | `geo_observation.id` |
| `run_id` | BigInteger | 否 | `geo_monitor_run.id` |
| `prompt_id` | BigInteger | 否 | 精确 Prompt 去重 |
| `platform_code` | String(32) | 否 | 平台筛选与日汇总维度 |
| `business_at` | `TIMESTAMPTZ` | 否 | 冻结的 Run 完成时间 |
| `stat_date` | Date | 否 | 项目时区业务日期 |
| `source_collected_at` | `TIMESTAMPTZ` | 是 | Observation 实际成功落库时间 |
| `matched_citation_count` | Integer | 否 | 该回答内命中作品的 Citation 事实条数，必须大于 0 |
| `projection_version` | Integer | 否 | 作品引用投影算法版本 |
| `source_fact_schema_version` | Integer | 否 | 来源 Run 事实 Schema 版本 |
| `created_at/updated_at` | `TIMESTAMPTZ` | 否 | 真实投影审计时间 |

核心约束：

```text
UNIQUE(work_id, observation_id)
CHECK(matched_citation_count > 0)
CHECK(projection_version > 0)
CHECK(source_fact_schema_version > 0)
```

推荐索引：

```text
(project_id, run_id)
(project_id, stat_date, platform_code, work_id)
(work_id, stat_date, platform_code, business_at)
(work_id, prompt_id, stat_date)
(observation_id)
```

`matched_citation_count` 与 `citation_count` 含义不同：前者表示同一回答内命中了多少条 Citation 事实，后者表示去重后的作品引用事件数。页面现有“引用次数”继续使用事件数。

### 6.2 `geo_work_citation_daily`

一行表示“一件作品在一个项目业务日期、一个平台上的日汇总”。建议字段如下：

| 字段 | 类型 | 空值 | 说明 |
| --- | --- | --- | --- |
| `id` | BigInteger | 否 | 项目统一主键 |
| `tenant_id` | BigInteger | 是 | 租户隔离 |
| `project_id` | BigInteger | 否 | 项目隔离 |
| `work_id` | BigInteger | 否 | 追踪作品 |
| `stat_date` | Date | 否 | 项目时区业务日期 |
| `platform_code` | String(32) | 否 | 平台维度 |
| `citation_count` | Integer | 否 | 当日该平台的作品引用事件数 |
| `matched_citation_count` | Integer | 否 | 当日该平台命中的 Citation 事实总数 |
| `daily_citing_prompt_count` | Integer | 否 | 当日该平台去重 Prompt 数 |
| `first_cited_at` | `TIMESTAMPTZ` | 否 | 当日该平台最早业务归属时间 |
| `last_cited_at` | `TIMESTAMPTZ` | 否 | 当日该平台最晚业务归属时间 |
| `projection_version` | Integer | 否 | 汇总算法版本 |
| `rebuilt_at` | `TIMESTAMPTZ` | 否 | 最近一次确定性重建时间 |
| `created_at/updated_at` | `TIMESTAMPTZ` | 否 | 真实数据库审计时间 |

核心约束：

```text
UNIQUE(work_id, stat_date, platform_code)
CHECK(citation_count > 0)
CHECK(matched_citation_count >= citation_count)
CHECK(daily_citing_prompt_count > 0)
CHECK(first_cited_at <= last_cited_at)
```

推荐索引：

```text
(project_id, stat_date, platform_code, work_id)
(work_id, stat_date, platform_code)
(project_id, platform_code, stat_date)
```

日表只保存存在引用的稀疏行。删除最后一个事件后，对应日桶应物理删除；不得给每件作品每天预写零值记录。

### 6.3 `geo_work_citation_projection_state`

一行表示一个 Run 当前作品引用投影的处理状态。建议字段如下：

| 字段 | 说明 |
| --- | --- |
| `tenant_id/project_id/run_id` | 投影作用域，`run_id` 唯一 |
| `status` | `pending/running/completed/stale/failed` |
| `projection_version` | 目标投影版本 |
| `source_fact_schema_version` | 本次读取的事实版本 |
| `source_integrity_checked_at` | `TIMESTAMPTZ`；对应的完整性校验时间 |
| `project_timezone_snapshot` | 生成 `stat_date` 时使用的项目时区 |
| `dispatch_token` | 队列投递和消费幂等令牌 |
| `lease_until` | `TIMESTAMPTZ`；Worker 崩溃后的租约恢复边界 |
| `attempt_count` | 尝试次数 |
| `projected_event_count` | 最近成功生成的事件数 |
| `error_code` | 脱敏错误码，不保存原始异常或敏感数据 |
| `processed_at` | `TIMESTAMPTZ`；最近成功完成时间 |
| `created_at/updated_at` | `TIMESTAMPTZ`；运行状态审计时间 |

状态表同时承担可靠投递水位：事实完整性通过的事务将状态写为 `pending`，Scheduler 扫描并投递；即使提交后即时消息投递失败，后续扫描仍可补偿，不依赖一次性的进程内回调。

## 7. 引用事件生成规则

### 7.1 Run 资格

只有同时满足以下条件的 Run 可以发布作品引用投影：

```text
MonitorRun.is_deleted = false
MonitorRun.completed_at IS NOT NULL
MonitorRun.analysis_status IN ('completed', 'partial_success')
MonitorRun.fact_integrity_status = 'passed'
MonitorRun.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
```

Observation 继续满足：

```text
Observation.project_id = Run.project_id
Observation.status = 'success'
Observation.is_valid = true
Observation.collected_at IS NOT NULL
```

Citation 继续满足：

```text
ObservationCitation.is_citation = true
```

作品和别名必须属于同一项目、同一租户且未软删除。

### 7.2 URL 匹配

匹配继续复用现有统一条件，不建立第二套 URL 规则：

1. 新事实按 `url_match_version + url_match_hash + normalized_url` 精确匹配；
2. 哈希用于索引缩小候选，完整规范化 URL 用于最终相等校验；
3. 历史无哈希 Citation 仅使用现有完整规范化 URL 兼容条件；
4. submitted、redirect、canonical 三类有效别名均可命中；
5. 同一 `work_id + observation_id` 的多别名、多 Citation 命中合并为一个事件；
6. `matched_citation_count` 保存去重后的实际 Citation 行数，不按别名连接行数重复累计。

### 7.3 确定性聚合

事件按以下字段分组生成：

```text
work_id, observation_id, run_id, prompt_id, platform_code
```

业务时间来自 Run，不来自 Citation、Observation 更新或 Actor 当前时间。所有数值由数据库事实确定，任务重试不得改变结果。

## 8. 普通 Run 的投影触发

### 8.1 触发点

Run 首次完成分析并通过事实完整性门禁时，在同一数据库事务内 Upsert：

```text
geo_work_citation_projection_state.status = pending
projection_version = CURRENT_WORK_CITATION_PROJECTION_VERSION
source_fact_schema_version = run.fact_schema_version
source_integrity_checked_at = run.fact_integrity_checked_at
```

事务提交后由 Scheduler/Dispatcher 投递独立 `work_tracking` 队列 Actor。投影 SQL 不进入分析完成事务，第三方 HTTP 与本功能无关。

### 8.2 Actor 建议入口

```text
rebuild_run_work_citation_projection(run_id, dispatch_token)
```

Actor 通过原子状态更新认领任务，设置有限租约；重复消息、过期 token 和已完成同版本任务直接 no-op。Scheduler 定期回收过期 `running` 和扫描 `pending/failed` 可重试任务。

## 9. 失败采集补录后的重算

### 9.1 不能在补录 API 调用时重算

`POST /api/geo-monitoring/runs/{run_id}/backfill-failed-collections` 只认领补录任务并异步查询晚到结果。调用时无法确定是否恢复了 Observation，也无法保证分析与完整性已经完成，因此不得直接更新作品引用事件或日汇总。

### 9.2 正确时序

补录实际恢复至少一个 Observation 后：

1. 复用现有 callback/Observation 唯一写入路径写回答和 Citation；
2. 完整重算 ProviderBatch 与 MonitorRun 采集聚合；
3. 保持 Run 原 `completed_at/finished_at` 不变；
4. 将 `fact_integrity_status` 置为 `pending`，清理旧完整性结果；
5. 将作品引用投影状态标为 `stale`，旧成功投影可作为最后成功版本读取；
6. 强制重新分析 Run；
7. 分析结束并重新通过完整性门禁后，将投影状态置为 `pending`；
8. 按 Run 当前完整事实替换该 Run 全部作品引用事件；
9. 重建旧事件和新事件共同影响的原业务日期桶；
10. 投影完成后更新状态和水位。

补录未恢复任何 Observation、第三方结果仍为处理中或只确认真实失败时，不触发作品引用投影重算。

### 9.3 时间字段要求

本节涉及的新增投影表时间戳字段均使用 `TIMESTAMPTZ`。这里的“保持不变”表示不改变字段值和业务语义，不表示使用无时区类型。既有 Run、Observation、Attempt 字段如当前物理类型尚非 `TIMESTAMPTZ`，实施计划必须明确安全迁移或统一转换边界；禁止在投影表中继续复制无时区类型。

补录重算不得修改：

- `MonitorRun.started_at/completed_at/finished_at`；
- `geo_tracked_work.created_at`；
- 已有事件的业务归属规则；
- 日汇总 `stat_date`。

补录后允许并要求真实更新：

- `Observation.collected_at` 与 `CollectionAttempt.finished_at`；
- 新增或被替换投影行的 `created_at/updated_at`；
- 日汇总的 `updated_at/rebuilt_at`；
- 投影状态的 `processed_at`。

例如 `stat_date=2026-08-10` 的日汇总可在 `updated_at=2026-08-13` 被修正。业务归属日期与审计更新时间不得混为一谈。

## 10. Run 级幂等替换算法

禁止对日表直接执行 `citation_count = citation_count + recovered_count`。建议固定采用以下流程：

1. 校验 Run、租户、完整性版本、投影版本和 `completed_at`；
2. 获取项目级投影写锁，避免 Run 重建与作品历史回算交叉覆盖；
3. 读取该 Run 旧事件对应的全部桶键；
4. 基于当前完整事实计算该 Run 新事件集合；
5. 在事务内删除该 Run 旧事件并批量插入新事件；
6. 取得“旧桶键 ∪ 新桶键”；
7. 从 `geo_work_citation_event` 对每个受影响桶重新执行 `COUNT/SUM/COUNT DISTINCT/MIN/MAX`；
8. 有事件的桶 Upsert `geo_work_citation_daily`；
9. 已无事件的旧桶物理删除；
10. 将状态更新为 `completed` 并提交。

项目级写锁可以使用 PostgreSQL 事务级 advisory lock，锁键由固定命名空间和 `project_id` 组成。它只串行化同一项目的投影写入，不影响不同项目，也不阻塞页面读请求。SQLite 测试使用串行执行验证相同业务语义。

如果步骤 5～9 任一步失败，事件替换、日桶重建和状态完成不得部分提交。旧成功投影继续保留或整体回滚，Scheduler 后续重试。

## 11. 作品与 URL 别名的历史回算

### 11.1 新增作品

作品及 submitted 别名提交成功后，异步投递：

```text
backfill_work_citation_projection(work_id, projection_version)
```

任务只扫描该作品全部有效别名与约定历史范围内的可发布 Run，不重算其他作品。历史范围默认与产品最大查询窗口一致；如要求全历史，必须单独评估事实保留期和容量。

### 11.2 新增 redirect/canonical 别名

链接检查成功新增有效别名后，对该作品投递同一定向回算。任务按作品当前完整别名集重建该作品历史事件，而不是只追加新别名的命中，以便处理别名并发和算法版本变化。

### 11.3 删除作品

作品与别名软删除后，页面查询立即通过有效作品条件隐藏数据；异步清理该作品事件并重建/删除对应日桶。投影数据是可重建读模型，允许物理删除，不把软删除行长期保留在高频聚合表中。

### 11.4 并发

Run 重建、作品历史回算、别名回算和删除清理统一获取相同的项目级投影写锁。所有事件写入仍受 `UNIQUE(work_id, observation_id)` 约束，数据库唯一键是最终幂等裁决者。

## 12. 日汇总指标口径

| 指标 | 计算方式 | 是否可跨日/平台直接累加 |
| --- | --- | --- |
| `citation_count` | `COUNT(event)` | 是 |
| `matched_citation_count` | `SUM(event.matched_citation_count)` | 是 |
| `daily_citing_prompt_count` | 单桶 `COUNT(DISTINCT prompt_id)` | 否 |
| `first_cited_at` | `MIN(event.business_at)` | 跨桶取最小值 |
| `last_cited_at` | `MAX(event.business_at)` | 跨桶取最大值 |
| `cited_work_count` | 范围内 `COUNT(DISTINCT work_id)` | 不能累加每天值 |
| `citing_prompt_count` | 范围内事件表 `COUNT(DISTINCT prompt_id)` | 不能累加每天或平台值 |

例如同一个 Prompt 在两天都引用同一作品，两天的 `daily_citing_prompt_count` 均为 1，但两天范围内精确的 `citing_prompt_count` 仍为 1。因此范围去重必须读取体量更小、索引更适配的事件事实表，不能将日表数值相加。

## 13. 查询与接口迁移

### 13.1 现有接口数据源

| 功能 | 目标数据源 |
| --- | --- |
| `tracked_work_count` | `geo_tracked_work` |
| `cited_work_count` | 日表/事件表范围内 `DISTINCT work_id` |
| `citation_count` | 日表 `SUM(citation_count)` |
| `citing_prompt_count` | 事件表 `COUNT(DISTINCT prompt_id)` |
| 每件作品引用汇总 | 日表按 `work_id` 聚合 |
| 首次/末次引用 | 日表 `MIN/MAX` |
| 平台分布 | 日表按 `platform_code` 聚合 |
| 信源排行 | 日表关联当前有效作品，按 `normalized_domain` 聚合 |
| 首次引用时间排序 | 日表或事件表预聚合后排序 |
| 引用证据分页 | 事件表分页，再回查当前页 Citation/Brand |
| 导出作品汇总 | 日表 |
| 导出引用明细 | 事件表批量读取后回查证据 |

`eligible_run_count`、`eligible_observation_count` 等数据范围指标包含未命中任何作品的 Observation，不能从作品事件表推导。它们继续读取监测事实，或后续由通用监测运行汇总能力优化，不得为了复用作品日表而改变含义。

### 13.2 时间筛选

作品引用页面、趋势、证据和导出统一按 `business_at/stat_date` 筛选，不再按补录后的 `Observation.collected_at` 决定业务日期。

现有 API 接受带时区的 `start_at/end_at`。对于项目时区自然日对齐的范围，优先读取日表；对于任意小时级边界，有两种实现选择：

1. 第一阶段直接从事件表精确计算整个范围；
2. 后续优化为“完整内部日期读日表 + 首尾非完整日期读事件表”，并保证区间无重叠。

不得把任意时间边界粗略截断成日期后返回近似值。

### 13.3 每作品日趋势接口

建议新增：

```text
GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/trend
GET /api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/trend
```

参数复用现有命名：

```text
start_at
end_at
platform_codes
```

第一阶段仅支持 `granularity=day`。响应建议为：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "work_id": 123,
    "period": {
      "start_at": "2026-08-01T00:00:00+08:00",
      "end_at": "2026-08-08T00:00:00+08:00"
    },
    "timezone": "Asia/Shanghai",
    "projection": {
      "status": "completed",
      "version": 1,
      "updated_at": "2026-08-13T10:05:00+08:00"
    },
    "items": [
      {
        "date": "2026-08-01",
        "citation_count": 3,
        "citing_prompt_count": 2,
        "matched_citation_count": 4
      },
      {
        "date": "2026-08-02",
        "citation_count": 0,
        "citing_prompt_count": 0,
        "matched_citation_count": 0
      }
    ]
  }
}
```

查询层必须按请求范围补齐零值日期。多个平台合并时，`citation_count` 可求和，`citing_prompt_count` 必须在事件表中按日期重新精确去重，不能累加平台日桶。

### 13.4 证据时间字段

引用证据建议新增：

```text
monitoring_at       = event.business_at
source_collected_at = event.source_collected_at
is_late_arrival     = source_collected_at > monitoring_at（仅作展示/审计提示）
```

现有 `collected_at` 字段如需兼容，应继续表示 Observation 实际落库时间；筛选与排序改用明确的 `monitoring_at`。接口文档必须避免再将二者统称为“引用时间”。

## 14. 投影可见性与最终一致性

异步投影允许 Run 完成到引用页面更新之间存在短暂延迟。查询响应的 `data_scope` 建议增加：

```text
projection_status
projection_version
projection_updated_at
calculated_through
has_stale_projection
```

补录恢复后到新投影成功前，推荐继续展示最后一次成功投影，同时返回 `has_stale_projection=true`，前端提示“数据正在补录更新”。不得把旧投影标成最新完整数据。

不建议同时读取旧日表并实时补算未投影 Run，除非使用严格的不重叠 Run 水位；否则容易重复计数。第一阶段接受秒级或分钟级最终一致性，以明确水位换取稳定性和可审计性。

## 15. 项目时区变化

`stat_date` 依赖项目时区。实现时必须二选一并写入产品约束：

1. 有监测事实后禁止直接修改项目时区；或
2. 修改时区后把项目全部作品引用投影标为 stale，并异步重建全部事件日期和日桶。

本设计推荐方案 2，同时在投影状态保存 `project_timezone_snapshot`。查询发现当前时区与快照不一致时不得静默混用两种日桶。

## 16. 故障恢复与对账

### 16.1 Scheduler 补偿

定时扫描：

- `pending` 且未持有有效 dispatch token；
- 超出租约的 `running`；
- 可重试的 `failed`；
- 已通过完整性门禁但没有当前投影版本状态的 Run；
- 完整性校验时间晚于最近投影来源水位的 Run。

### 16.2 自动对账

建议提供只读 dry-run 对账脚本，按项目、Run 或日期检查：

1. 原始事实实时匹配事件数与事件投影是否一致；
2. 事件表聚合与日表是否一致；
3. 日表是否存在零值、孤儿作品、无事件桶或版本混用；
4. `business_at/stat_date` 是否符合 Run 完成时间和项目时区；
5. 投影 completed 水位是否对应 passed 的完整性版本。

修复模式必须显式 `--apply`，默认 dry-run；使用当前 `DATABASE_URL` 前必须遵循生产备份、审批和租户范围约束。

## 17. 迁移、回填与发布顺序

实施时基于当时实际 Alembic head 分配新 revision，不在设计阶段硬编码 revision ID。推荐发布顺序：

1. 新增三个 ORM 模型、迁移、索引、Actor、Scheduler 与投影服务；所有新增时间戳列在 PostgreSQL DDL 中显式生成为 `TIMESTAMPTZ`，ORM 使用 `DateTime(timezone=True)`；
2. 保持现有实时查询，投影功能开关默认关闭；
3. 部署后创建空表，不立即切换读取；
4. 对 `geo_observation_citation.url_match_hash` 执行既有 dry-run 并确认回填门禁；
5. 按项目、Run 时间窗口分批构建事件事实；
6. 从事件事实构建日汇总；
7. 执行原始事实 → 事件 → 日表三层对账；
8. 使用脱敏生产量级数据执行 7/30/90/366 天压测；
9. 先灰度趋势和单作品查询，再切换概览、列表与导出汇总；
10. 保留实时旧查询作为短期受控回滚路径，但生产响应不得混用两套计数；
11. 稳定后删除无消费者的旧实时聚合分支。

回填任务必须可断点续跑、按项目限流，不在单一长事务内扫描全部历史。应用回滚不默认 downgrade 或删除投影数据。

## 18. 配置与功能开关

建议增加独立配置，具体命名在实施计划确认：

```text
WORK_CITATION_PROJECTION_ENABLED=false
WORK_CITATION_PROJECTION_READ_ENABLED=false
WORK_CITATION_PROJECTION_BATCH_SIZE
WORK_CITATION_PROJECTION_LEASE_SECONDS
WORK_CITATION_PROJECTION_SCAN_SECONDS
WORK_CITATION_PROJECTION_MAX_ATTEMPTS
WORK_CITATION_PROJECTION_BACKFILL_DAYS=366
```

写投影与读投影使用不同开关，支持先后台构建和对账，再切换 API 读取。生产开启读取前必须确认迁移、回填、对账、查询计划与容量验收通过。

## 19. 安全与生产约束

- 所有投影查询和写入保持项目、租户边界，不允许仅凭 `work_id/run_id` 绕过访问范围。
- 投影 Actor 不调用 LLM 或第三方采集接口。
- 投影任务不在数据库长事务内执行外部 HTTP。
- 错误状态只保存脱敏错误码和有限摘要，不写入 Provider token、原始异常载荷或回答全文。
- 页面证据仍从原始 Citation/Brand 事实按当前页批量读取，投影表不是新的回答内容存储。
- 唯一索引、项目级写锁和状态 token 共同处理并发，应用内先查后写不能替代数据库约束。
- 大导出继续保留作品数和事件数上限；是否改为异步导出另立设计。

## 20. 测试策略

### 20.1 模型与迁移

- 三张表约束、唯一键、索引和 Alembic upgrade/offline SQL；
- PostgreSQL 离线 SQL 明确包含 `TIMESTAMP WITH TIME ZONE`，不得生成 `TIMESTAMP WITHOUT TIME ZONE`；
- ORM 所有新增时间戳列均为 `DateTime(timezone=True)`，拒绝或显式规范化 naive datetime；
- `stat_date` 保持 `DATE`，并验证跨 UTC 日期、夏令时和固定 offset 下的项目自然日归属；
- PostgreSQL 与 SQLite 条件差异；
- 单 head、无迁移环和 metadata 可见性；
- 重复事件、零值日桶、非法状态和非法版本写入失败。

### 20.2 事件匹配

- submitted、redirect、canonical 命中；
- 多别名、多 Citation 只产生一个事件；
- `matched_citation_count` 不因别名连接重复；
- 历史无哈希 Citation 兼容；
- 非 Citation、无效 Observation、未通过完整性 Run 不进入事件；
- 项目和租户隔离。

### 20.3 普通 Run 投影

- 完整性 passed 后才置 pending；
- 重复消息幂等；
- Run 重分析后完整替换；
- 旧事件删除、新事件新增、日桶并集重建；
- Actor 中途失败整体回滚并可重试；
- 过期租约恢复。

### 20.4 补录专项

- 调用补录 API 时不立即重算；
- 无恢复不触发投影；
- 有恢复先重新分析和完整性校验，再投影；
- 补录 Observation 的 `source_collected_at` 为补录时间；
- `business_at/stat_date` 仍来自原 Run `completed_at`；
- 补录后更新旧日期日桶，不生成补录日期业务桶；
- 同一 Run 多次补录每次完整替换，不重复累计；
- callback 先到、补录先到和重复 Actor 最终结果一致；
- 补录期间旧成功投影返回 stale 水位。

### 20.5 作品与别名回算

- 新作品能够命中历史有效 Run；
- 新 canonical/redirect 能补回历史引用；
- 重复别名任务不重复事件；
- 删除作品后事件和日桶清理；
- 与 Run 重建并发时项目级锁保证最终一致。

### 20.6 API 与统计口径

- 概览、列表、详情、证据、趋势和导出使用相同业务时间；
- 日趋势缺失日期补零；
- 单平台和多平台筛选；
- 跨日、跨平台 Prompt 精确去重；
- 任意小时边界不被粗略截断；
- 投影版结果与现有实时查询在冻结样本上完全一致；
- `eligible_observation_count` 不因只统计命中事件而缩小。

### 20.7 性能与容量

- 热门项目 7/30/90/366 天 `EXPLAIN (ANALYZE, BUFFERS)`；
- 单作品趋势、概览、首次引用排序和证据分页；
- 多用户并发刷新；
- 单 Run 大批量匹配；
- 历史回填限流与数据库锁影响；
- HashAggregate/Sort 是否落盘及索引命中情况。

## 21. 文档影响

实现产生接口、字段或行为变化时，按监测域规则：

1. 新增 `docs/change-notes/<topic>.md`，记录契约、页面、测试、生命周期、配置和部署影响；
2. 更新本设计对应的实施计划；
3. 更新 `docs/geo-monitor/作品引用追踪前端对接接口文档.md`；
4. 更新 `docs/geo-monitor/采集任务生命周期说明.md` 中普通 Run 与补录后的投影触发；
5. 更新 `docs/geo-monitor/设计文档.md` 的作品引用确定性读取设计；
6. 更新 ER 图、数据流转说明、README 和 `.env.example`；
7. 总 API 文档与原型/API 映射由 `test` 或指定集成分支依据 change-note 同步。

## 22. 验收标准

1. 同一 `work_id + observation_id` 永远至多一条有效事件。
2. 普通 Run、重分析 Run 和补录 Run 使用同一投影发布门禁。
3. 补录恢复的数据计入原 Run 完成日期，不计入手工补录日期。
4. 重复补录、重复消息和 callback 竞态不改变最终计数。
5. 日汇总能够重建，不依赖不可逆的累加操作。
6. 跨日期、跨平台 Prompt 计数保持精确，不将日去重数直接相加。
7. 新作品和新 URL 别名能够按约定范围回算历史引用。
8. 概览、作品列表、趋势、证据和导出使用统一业务时间与统计口径。
9. 投影延迟、stale、失败、版本和最新水位对 API 与运维可见。
10. 三层对账通过，投影版与冻结样本实时计算结果一致。
11. 生产量级 7/30/90/366 天查询满足既定 API 延迟和数据库资源阈值。
12. 功能开关默认关闭，回填、对账和容量验收前不切换生产读取。

## 23. 实施前待量化参数

以下参数不改变本设计方向，但必须在实施计划中依据生产容量确认具体值：

- API P95/P99 延迟目标；
- 单项目最大追踪作品数；
- 单 Run 最大 Observation/Citation 数；
- 历史回算默认范围与事实保留期；
- Actor 批次、租约、扫描周期和最大重试次数；
- 投影 stale 时前端提示和允许展示时长；
- 是否以及何时对事件表、日表按月分区；
- 项目时区修改的产品权限与重建 SLA。

这些容量参数确认后再形成实施计划和 Red-Green TDD 任务拆分。本设计本身不授权执行数据库迁移、历史回填或生产开关切换。
