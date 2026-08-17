# 作品引用投影并发与增量调度优化设计

**日期：** 2026-08-15

**最近修订：** 2026-08-16

**状态：** 已按 P0/P1/P2 风险审查修订，待最终评审

**分支：** `dev-feat/zzy-optimize_work_citation_tracking_logic`

**适用范围：** 单项目每日集中导入 300 个新作品、存量作品 Run 增量投影、作品及别名历史回看、失败恢复、并发写入、状态可见性、容量验收和生产发布

**基线设计：** `docs/superpowers/specs/2026-08-13-work-citation-event-daily-projection-design.md`

**不在范围：** 修改 Citation 原始事实口径、改变 URL 精确匹配算法、使用 LLM 计算引用指标、每天全量重算所有存量作品、按项目单独配置回看天数、在本设计阶段执行代码修改或生产回填

## 1. 文档关系与覆盖规则

本设计是在 2026-08-13 作品引用事件与日汇总投影设计上的并发和调度增量。基线设计中事件表、日表、业务时间、确定性聚合、Run 发布门禁和引用指标口径继续有效。

发生冲突时，本设计覆盖基线设计中的以下内容：

1. Run、作品、别名和删除任务不再使用“同项目项目级投影写锁”，统一改为作品行锁协议。
2. `geo_work_citation_projection_state` 继续保持 Run 级状态表，不改造成 Run/Work 多态表。
3. 新增独立的作品级状态表 `geo_work_citation_work_projection_state`。
4. 作品历史回看与 Run 缺失状态补偿拆成两个配置，默认分别为 30 天和 180 天。
5. 存量作品日常更新采用 Run 增量投影，不执行每日全库存 30 天回扫。
6. Actor、Scheduler、租约、重试、在途上限和容量验收参数以本设计为准。
7. 60 秒轮询仅作为故障兜底；正常吞吐依靠事务后即时唤醒和 Actor 完成后即时补位。
8. 投影任务的有效运行上限等于实际 8 个投影线程，不再预派发 16 个带执行租约的任务。

## 2. 背景与问题

当前作品历史回算以“单作品 × 单项目 × 单次任务”为处理单元，但写入阶段仍使用项目级 advisory lock。同一项目集中导入 300 个不同作品时，查询可以并行，最终写事务却会被项目锁串行化；若历史事实查询没有在 SQL 中限制时间，还会先扫描较大范围再由 Python 过滤。

同时，作品投影目前缺少独立的持久状态。若只在导入或采集任务完成后直接向 Broker 投递一次消息，将存在以下风险：

- 同项目 300 个不同作品在项目锁上排队，8 个线程无法充分利用；
- 历史事实扫描范围过大，单任务执行时间和数据库压力不可控；
- Broker 消息发送失败或 Worker 崩溃后缺少可靠补偿水位；
- 重复消息、别名变化、Run 投影和作品回算并发时难以判断哪一代结果有效；
- 新作品尚未完成首次投影时，API 可能把“未计算”错误显示为零；
- 将作品回看天数直接改为 30 天会意外缩短 Run 缺失状态补偿范围；
- 每天全量回扫存量作品会随作品库存增长而线性放大任务量。

## 3. 已确认目标和容量边界

### 3.1 业务负载

- 最坏场景按同一个项目每天一次性新增 300 个不同作品计算。
- 每个新作品首次历史回看默认 30 天，使用全局配置，可由运维调整。
- `work_tracking` 投影 Worker 基线为 2 个进程 × 每进程 4 个线程，共 8 个执行线程。
- 存量作品继续接收每天新增 Run 的引用指标，不因优化新作品导入而遗漏。
- 作品导入接口立即返回，不等待历史投影完成；作品记录创建后立即可见。

### 3.2 服务等级目标

- 同项目 300 个新作品中至少 285 个在 15 分钟内完成首次投影。
- 无故障容量场景下，300 个作品全部在 30 分钟内成功完成；失败状态只表示故障已显式暴露，不能计入容量成功数。
- 正常 Run 增量投影不得被新作品初始化长期饿死。
- 无有效快照时不得返回假零值；存在旧快照时不得因新一代投影失败而丢失旧结果。
- 重复投递、Worker 重启、租约过期和并发别名变化不得产生重复事件或不可恢复的部分写入。

### 3.3 性能预算

在 8 个执行线程下，单作品 Actor 的目标为：

- P95 不超过 20 秒；
- P99 不超过 60 秒；
- Actor 硬超时 300 秒；
- 单条 SQL `statement_timeout` 为 120 秒；
- 作品行锁 `lock_timeout` 为 5 秒。
- 存在 pending 积压和可用执行槽位时，补位延迟不超过 5 秒。

P95 为 20 秒时，8 个线程连续工作理论处理能力约为每分钟 24 件，即 15 分钟约 360 件。285 件/15 分钟按该预算需要约 6.33 个持续工作线程，因此集中导入期间至少为 P1 保留 7 个活动槽位，并为 P0 保留 1 个槽位。该预算要求 Actor 完成后即时补位；若仅每 60 秒一次、每轮最多派发 16 件，15 分钟理论上限只有 240 件，无法达标。最终是否达标以第 17 节容量测试为准。

## 4. 方案选择

### 4.1 采用方案

采用“持久作品状态 + 单作品 Actor + 作品行锁 + SQL 时间过滤 + Scheduler 补偿”的组合方案：

```text
导入/别名/删除事务
        │
        ▼
WorkProjectionState pending（可靠任务源）
        │ 即时 kick + 60 秒兜底：配额、租约、活动槽位
        ▼
单作品 Actor ── 锁外暂存计算 + SQL 内限定历史时间窗口
        │
        ▼
短时锁定 TrackedWork 行 ── 校验输入版本 / 原子替换 Event / 重建 Daily / 完成状态
```

### 4.2 未采用方案

1. **继续使用项目级 advisory lock：** 实现简单，但同项目 300 个作品写入仍会串行，无法发挥 8 个线程的并行能力。
2. **每个作品导入后直接发送一次 Broker 消息：** 无持久认领、租约和水位，消息发送失败或 Worker 崩溃后恢复能力不足。
3. **每天全量回扫全部存量作品 30 天：** 工作量随库存持续增长，且与 Run 增量投影重复计算。
4. **把现有 Run 状态表改成多态状态表：** 会破坏 `run_id` 唯一约束和 Run 专属水位字段，使迁移、查询和状态机更复杂。

## 5. 总体架构

系统保留两条互补的数据推进通道：

### 5.1 新作品与作品变更通道

1. 导入事务创建作品、submitted 别名和作品状态 `pending`。
2. 首次URL检查与最长120秒防抖尽量合并redirect/canonical别名。
3. 即时kick/60秒兜底按P1保留配额和全局活动上限认领作品状态。
4. Work Actor锁外暂存、短锁校验后执行配置范围内的历史初始化或重建。
5. Actor提交后即时补位；后续不再每天为该作品重复回扫30天。

### 5.2 存量作品 Run 增量通道

1. 新 Run 分析完成且事实完整性通过后写入 Run 状态 `pending`。
2. 同事务递增项目 `source_generation`，提交后即时kick。
3. 同项目Run barrier停止派发新Work任务，已有Work自然排空。
4. Run Actor只匹配该Run的Citation与当前有效作品别名。
5. Actor替换该Run事件并重建受影响日桶，解除barrier并即时补位，使全部存量作品获得本次新增指标。

### 5.3 边界衔接

Work Actor 使用固定半开区间：

```text
[window_start_at, requested_at)
```

其中 `requested_at` 在状态请求事务中冻结。该时点之前完成的历史 Run 由 Work Actor 处理；该时点及之后发布的 Run 由 Run 增量通道处理。重试必须复用同一代请求冻结的边界，避免结果随重试时间漂移。

## 6. 状态表设计

### 6.1 保留 Run 级状态表

现有 `geo_work_citation_projection_state` 保持 Run 级语义，原因如下：

- `run_id` 非空且唯一，是当前认领和读取水位的核心；
- `source_fact_schema_version`、`source_integrity_checked_at`、`project_timezone_snapshot` 均为 Run 专属快照；
- Scheduler、Run Actor、读取水位、回填脚本和现有测试均依赖其 Run 语义；
- 改成 `subject_type + subject_id` 多态表会弱化数据库外键和唯一约束，并增加所有现有路径的迁移风险。

Run 与 Work 可以共享状态枚举、认领函数、租约和重试工具，但不共享同一张表。

### 6.2 新增作品级状态表

新增 `geo_work_citation_work_projection_state`，一行表示一件作品当前最新一代历史投影或清理请求。

| 字段 | 约束/语义 |
| --- | --- |
| `id` | 项目统一主键 |
| `tenant_id` | 沿用现有租户可空语义 |
| `project_id` | 非空，项目隔离 |
| `work_id` | 非空且唯一，外键指向 `geo_tracked_work` |
| `operation` | `rebuild` 或 `purge` |
| `request_reason` | `new_work/alias_changed/manual_retry/version_upgrade/reconcile/delete` |
| `priority` | P1/P2/P3；P0 保留给 Run 状态 |
| `status` | `pending/dispatched/running/completed/stale/failed` |
| `requested_generation` | 每次有效请求递增 |
| `completed_generation` | 最近成功提交的请求代数；无快照时为 0 |
| `window_start_at` | 本代历史查询下界，`TIMESTAMPTZ` |
| `requested_at` | 本代历史查询上界和冻结时点，`TIMESTAMPTZ` |
| `projection_version` | 目标作品引用投影版本 |
| `dispatch_not_before` | 新作品首次投影防抖下界，`TIMESTAMPTZ` |
| `dispatch_token` | 本次认领令牌，重复或过期消息不可完成状态 |
| `lease_until` | dispatched 时为消息交付租约，running 时为执行租约，`TIMESTAMPTZ` |
| `attempt_count` | 当前代实际进入 `running` 的执行次数；仅 `dispatched` 交付失败不累计 |
| `next_retry_at` | 下一次可自动认领时间，`TIMESTAMPTZ` |
| `projected_event_count` | 最近成功快照的事件数；真实零允许为 0 |
| `coverage_start_at` | 最近成功历史初始化的可信覆盖下界 |
| `source_generation_snapshot` | 最近成功计算使用的项目来源代数 |
| `processed_at` | 最近一次处理结束时间 |
| `completed_at` | 最近成功提交时间 |
| `error_code` | 稳定、脱敏的错误码 |
| `created_at/updated_at` | 审计时间，`TIMESTAMPTZ` |

核心约束：

```text
UNIQUE(work_id)
CHECK(requested_generation >= 1)
CHECK(completed_generation >= 0)
CHECK(completed_generation <= requested_generation)
CHECK(status IN ('pending', 'dispatched', 'running', 'completed', 'stale', 'failed'))
CHECK(operation = 'purge' OR window_start_at < requested_at)
CHECK(priority IN (1, 2, 3))
```

推荐索引：

```text
(status, priority, next_retry_at, requested_at)
(lease_until) WHERE status IN ('dispatched', 'running')
(project_id, status, requested_at)
```

所有时间戳列遵循基线设计的 `TIMESTAMPTZ` 和 timezone-aware datetime 约束。

### 6.3 状态语义

- `pending`：存在未认领的新一代请求。
- `dispatched`：Scheduler 已生成 token 并把消息交给 Broker，但 Actor 尚未确认开始；持有短消息交付租约。
- `running`：Actor 已通过 token CAS 确认开始，并从确认时点设置完整执行租约。
- `completed`：`completed_generation == requested_generation`，当前代已原子提交。
- `stale`：存在旧成功快照，但新一代请求尚未成功；旧数据仍可读。
- `failed`：本次尝试失败。`next_retry_at` 非空且尝试次数未耗尽时可自动重试，否则为终态失败，等待人工重试或新一代请求。

`has_snapshot` 不单独存储，由 `completed_generation > 0` 推导。状态不得仅凭事件行是否存在判断快照，因为“成功计算但没有引用”是合法的零事件快照。

### 6.4 新增项目级投影控制状态

新增轻量表 `geo_work_citation_project_projection_state`，一项目一行，用于解决锁外计算输入校验、项目内 P0 屏障和每日维护断点，不承载业务指标：

| 字段 | 语义 |
| --- | --- |
| `project_id` | 唯一，项目作用域 |
| `source_generation` | Run 进入/退出可发布状态、事实版本或完整性水位变化时原子递增 |
| `run_barrier_active` | 同项目存在已认领、等待排空或执行中的 P0 Run 时为 true |
| `run_barrier_run_state_id` | 当前屏障服务的 P0 RunState；同项目同一时刻只允许一个屏障所有者 |
| `run_barrier_token` | 当前 P0 屏障所有者；只有持有同一 token 的 Run Actor 可以续租或解除 |
| `run_barrier_lease_until` | 屏障租约截止时间，防止 Worker 异常退出后项目永久停止派发 Work |
| `last_maintenance_at` | 最近成功完成每日维护时间 |
| `maintenance_token/lease_until` | 04:00 维护单实例租约 |
| `run_cursor_completed_at/run_cursor_id` | 缺失 RunState 扫描断点 |
| `work_cursor_id` | 缺失 WorkState 扫描断点 |
| `reconcile_watermark_at` | 每日增量一致性检查水位 |

`source_generation` 必须与事实完整性状态变更在同一事务递增。Work Actor 在锁外暂存前读取该值，进入短写事务后再次校验；发生变化即丢弃暂存结果并重排，防止 Run 事实变化后用旧输入覆盖新投影。

`run_barrier_active` 不能作为无租约的永久布尔开关。Scheduler 选中一个 P0 候选后，先以 `run_state_id + token + lease` 原子建立屏障，此时 RunState 仍保持 `pending`，既不占活动槽位，也不启动 Actor 超时；每次即时 kick/60秒兜底都会续租并检查同项目活动 Work。Work 排空后，Scheduler 才在同一短事务把该 RunState 改为 `dispatched`，并沿用屏障 token。Actor 运行期间续租，成功、终态失败或主动放弃时使用 token CAS 解除。P0 进入退避等待的 `failed` 状态时不保持屏障，待下次可重试后再建立。60 秒兜底必须回收过期屏障，并核对屏障所属 RunState 与 token，避免 Scheduler/Worker 崩溃或配置热更新造成项目级永久饥饿。

## 7. 状态创建和代际控制

### 7.1 新作品导入

作品、submitted 别名和 WorkState 必须在同一数据库事务创建：

```text
operation = rebuild
request_reason = new_work
priority = P1
status = pending
requested_generation = 1
completed_generation = 0
requested_at = 数据库当前时间
window_start_at = requested_at - WORK_CITATION_WORK_BACKFILL_DAYS
dispatch_not_before = requested_at + WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS
```

导入事务不执行历史匹配，也不等待 Broker 投递。事务提交后作品立即可见。默认防抖 120 秒，用于合并 submitted URL 与首次链接检查发现的 redirect/canonical 别名，减少同一作品连续执行两次 30 天回算。

首次链接检查在防抖期内完成时，在作品行锁下更新同一代输入并把 `dispatch_not_before` 提前到当前时间；首次检查明确失败时也允许立即使用 submitted URL 继续。超过 120 秒尚未完成检查时，轻量派发器直接按 submitted URL 处理，不允许链接检查无限阻塞引用投影。若链接检查在投影已经开始后才新增别名，则正常递增 generation，再执行一次必要的定向重建。

### 7.2 别名变化、版本升级与对账修复

所有会改变作品匹配集合的操作必须先按主键锁定 `geo_tracked_work` 行，再修改别名并更新状态：

1. `requested_generation += 1`；
2. 更新 `requested_at/window_start_at/projection_version`；
3. 设置 `operation=rebuild`；
4. 根据原因设置 P2 或 P3；
5. 清空旧 token、租约、重试时间和错误码；
6. 设置合适的 `dispatch_not_before`；人工重试、删除和已完成链接检查的别名变化默认立即可派发；
7. 有旧快照时进入 `stale`，无旧快照时进入 `pending`。

### 7.3 删除与恢复

- 作品软删除时，在同一作品行锁下创建更高代 `operation=purge` 请求。
- Purge Actor 删除该作品全部 Event，并重建或删除受影响 Daily 桶。
- 若作品在 purge 完成前恢复，则再递增 generation 并改回 `rebuild`；Actor 只能提交其认领代仍为当前代的结果。

### 7.4 代际完成条件

Actor 认领时冻结：

```text
claimed_generation
claimed_operation
claimed_window_start_at
claimed_requested_at
claimed_projection_version
dispatch_token
```

完成事务只能在以下条件同时满足时把状态置为 `completed`：

```text
state.requested_generation = claimed_generation
state.dispatch_token = claimed dispatch_token
state.status == running
```

若 generation、项目 `source_generation` 或 dispatch token 任一变化，当前 Actor 不得覆盖新请求状态；其暂存结果整体丢弃或不进入替换阶段，由即时补位/60 秒兜底处理最新一代。

## 8. SQL 时间过滤与查询计划

### 8.1 过滤必须下推数据库

Work Actor 不得先读取项目全部历史候选再在 Python 中判断日期。历史匹配 SQL 必须包含：

```sql
run.project_id = :project_id
AND run.completed_at >= :window_start_at
AND run.completed_at < :requested_at
AND run.analysis_status IN ('completed', 'partial_success')
AND run.fact_integrity_status = 'passed'
AND run.fact_schema_version = :current_fact_schema_version
AND observation.status = 'success'
AND observation.is_valid = true
AND citation.is_citation = true
```

URL 匹配继续复用版本化 hash 缩小候选并用完整规范化 URL 最终判等。Python 只负责结果整形、分桶键生成和应用层校验，不承担历史范围裁剪。

PostgreSQL 生产路径不得继续使用 `.all()` 把全部匹配事件加载到 Python 后逐个创建 ORM 对象。采用同连接临时暂存表或等价 CTE：

1. `INSERT ... SELECT` 把去重事件写入任务级临时表；
2. `DELETE ... RETURNING` 取得旧事件及旧桶键；
3. `INSERT ... SELECT` 从暂存表批量写入 Event；
4. 以旧桶键和新桶键并集一次聚合重建 Daily；
5. 单条语句或数据库驱动参数超过安全阈值时按 1000 行批量写入，但保持同一原子事务。

SQLite 测试可保留兼容的 Python/ORM 路径，但 PostgreSQL 容量验收必须走集合式实现。现有 Daily 桶重建本身已按键集合聚合，不需要改成逐桶查询。

### 8.2 区间与重试确定性

所有 Work Actor 重试复用状态中冻结的 `[window_start_at, requested_at)`。不得在每次重试时重新调用“当前时间减 30 天”，否则慢任务或多次重试会遗漏左边界数据并重复吸收右边界数据。

### 8.3 索引策略

第一阶段复用现有 URL hash 索引和 Run 项目/周期索引，不在缺少执行计划证据时盲目增加复合索引。实现阶段必须使用脱敏生产量级数据执行：

```text
EXPLAIN (ANALYZE, BUFFERS)
```

若查询计划仍发生大范围顺序扫描或排序落盘，再根据实际谓词和连接顺序增加最小复合/部分索引。索引验收需同时记录写放大和迁移锁影响。

首次 URL 检查轻量候选使用部分索引：

```text
(next_check_at, id) WHERE is_deleted=false AND last_checked_at IS NULL
```

每日周期复查继续复用/调整 `next_check_at` 索引；WorkState 派发索引必须把 `dispatch_not_before` 放入候选路径，避免扫描尚处于防抖期的 300 条状态。

## 9. 统一作品行锁协议

### 9.1 锁粒度

投影数据写入不再获取项目级 advisory lock。所有修改某件作品 Event/Daily 的路径统一先执行：

```sql
SELECT id
FROM geo_tracked_work
WHERE id = :work_id AND project_id = :project_id
FOR UPDATE;
```

不同作品可以并发写入；同一作品的 Work、Run、别名和删除任务自动串行。

### 9.2 Work Actor

Work Actor 只锁一件作品，但不得在作品行锁内执行最长 120 秒的历史匹配。采用“锁外暂存、锁内校验与交换”：

1. Actor 通过 token CAS 从 `dispatched` 转为 `running`，此时才增加 `attempt_count` 并设置 360 秒执行租约；仅交付租约过期不消耗执行尝试次数；
2. 读取 claimed generation、完整有效别名和项目 `source_generation`；
3. 不持有作品行锁，在 SQL 内把冻结窗口的新事件写入任务级临时暂存；
4. 开启短写事务，固定按“TrackedWork → WorkState → Event/Daily”顺序加锁；
5. 复核 generation、token、租约、别名输入和项目 `source_generation`；
6. 校验不一致则丢弃暂存并把最新一代恢复为可调度，不进入数据替换；
7. 校验一致后删除该作品冻结窗口旧事件并从暂存批量插入新事件；purge 则删除全部事件；
8. 取得旧桶键与新桶键并集，一次聚合重建 Daily；
9. CAS 完成 WorkState并提交；
10. 提交后立即调用轻量 dispatch kick 补充空闲槽位。

任何步骤失败时，Event、Daily 和状态完成标记必须整体回滚。回滚完成后，Actor 使用独立短事务按 generation + token CAS 记录 `failed/error_code/next_retry_at`；若该代已被更新，请求失败记录不得覆盖更新的一代。

### 9.3 Run Actor

Run Actor 可能影响多件作品，使用以下顺序避免死锁：

1. Scheduler 已为该 P0 建立 token + lease barrier，停止为该项目派发新的 P1/P2/P3 Work 任务，并在同项目 `dispatched/running` Work 均排空后才投递 Run Actor；
2. Run Actor 启动时复核屏障 `run_state_id + token` 和同项目活动 Work 数均符合条件；不符合时不进入锁外计算，由 Scheduler 重新排空；其他项目不受影响；
3. 读取该 Run 旧事件涉及的 `work_id`，并在锁外根据当前 Citation/别名暂存新候选事件；
4. 取新旧作品集合并集、去重并按 `work_id` 升序排列；
5. 按升序锁定所有相关 `geo_tracked_work` 行，再锁 RunState；
6. 复核项目 `source_generation`、Run完整性水位和相关作品别名generation；不一致则放弃暂存并重排；
7. 完整替换该 Run 事件、重建新旧受影响日桶并完成 RunState；
8. 原子提交后以 token CAS 解除项目 barrier，并立即 dispatch kick；终态失败、放弃过期代和租约回收路径也必须解除或回收同一 token 的屏障。

项目 barrier 是有租约的调度门禁，不是项目级数据库写锁；排空阶段由 Scheduler 持有，不占 Worker 活动槽位；P0 投递后由 Run Actor 续租。它只在一个可运行 P0 等待排空或执行期间阻止同项目新增 Work 任务进入运行态。若新别名在候选读取后才提交，该别名事务会产生更高代 WorkState，后续 Work Actor 仍会补齐该 Run；若 Run 在 WorkState 的 `requested_at` 之后发布，则由 Run Actor 正常增量补齐。

当前规模按单 Run 最多影响 300 件作品验收。若实际 `affected_work_count` 超过配置阈值 2000，Actor 不得无限扩大单事务，而是记录 `projection_run_fanout_exceeded` 并进入受控运维修复；是否引入带发布代数的 Run 分片另立设计，避免在没有版本化可见性时把一个 Run 分批提交成用户可见的半成品。

### 9.4 所有写路径必须遵守同一协议

以下路径不得绕过作品行锁：

- Run 首次投影和重分析；
- 新作品历史初始化；
- submitted/redirect/canonical 别名变化；
- 作品软删除、恢复和清理；
- 投影版本升级；
- 对账修复和人工重试。

数据库唯一约束 `UNIQUE(work_id, observation_id)` 继续作为最终幂等防线，但不能替代统一加锁顺序。

统一锁顺序固定为：项目 barrier/控制状态只在调度短事务处理；业务写事务始终按升序 TrackedWork → 对应 WorkState/RunState → Event → Daily。禁止任何别名、删除或人工修复路径先锁状态行再等待作品行，否则会与 Actor 形成反向死锁。

## 10. Scheduler、队列与背压

### 10.1 状态表是可靠任务源

数据库状态是任务是否需要执行的事实来源，Broker 只负责唤醒 Worker。分析完整性通过和作品导入事务分别原子创建 RunState/WorkState；事务提交后允许尝试即时唤醒，但即时发送失败不能把任务永久丢失，轻量状态派发器必须能够从状态表恢复。

### 10.2 统一优先级

| 优先级 | 任务 |
| --- | --- |
| P0 | 普通 Run、补录 Run 和重分析 Run 增量投影 |
| P1 | 当天新增作品首次历史初始化 |
| P2 | 别名变化、自动重试、人工重试和删除清理 |
| P3 | 版本升级、存量迁移和低频对账修复 |

不再采用“连续 12 轮 P0 后才给一个 P1”的轮次公平算法。集中导入突发模式定义为：存在 `request_reason=new_work` 的 P1 backlog，且最老 P1 等待未超过 30 分钟。突发模式下 8 个活动槽位采用硬配额：

- P0、P1同时存在可运行候选时，P1保留7个槽位、P0保留1个槽位；
- 暂无P0候选时，P1可以临时使用全部8个槽位；P0候选出现后只等待最先释放的1个槽位，不抢占正在执行的P1；
- 同项目P0已建立第9.3节barrier时，暂停派发该项目新P1/P2/P3，先排空该项目已活动Work，再投递Run；排空等待不占活动槽位，其他项目的Work仍可使用空闲槽位；
- P2/P3 只使用 P0/P1 当前没有候选的空闲槽位；
- 最老 P1 超过 10 分钟时，停止派发 P2/P3；超过 15 分钟触发容量告警；
- 没有 P1 backlog 时，8 个槽位恢复由 P0/P2/P3按优先级共享。

若同一项目在集中导入期间持续存在多个高耗时 P0 Run，2×4 总线程无法无条件同时保证 P0 和 300 件 SLA；此时必须扩容或错峰，不能通过修改优先级宣称仍满足目标。容量验收基线允许同时存在一个正常 P0 Run。

### 10.3 调度分层

调度拆为三层，不能把所有职责合并成每日一次：

| 层级 | 触发方式 | 职责 |
| --- | --- | --- |
| 事件即时触发 | Run 完整性通过、作品导入、别名变化、人工重试 | 原子创建/更新持久状态；事务提交后调用 dispatch kick |
| 完成即时补位 | 每个 Actor 成功、失败或放弃过期代后 | 在槽位释放后立即调用 dispatch kick，保持 8 个线程持续工作 |
| 轻量状态兜底 | 每 60 秒 | 恢复未被即时 kick 覆盖的 pending、交付/执行租约过期和可重试 failed，并补偿首次 URL 检查 |
| 每日维护 | 每日 04:00，使用配置时区 | URL 到期复查、缺失 RunState/WorkState 补建、版本和 stale 巡检、Event/Daily 定向一致性检查 |

`dispatch_available_projection_tasks()` 是即时 kick 与 60 秒兜底共用的唯一认领函数。它在短事务级全局调度锁内先回收/续租项目 barrier，再计算活动槽位和 P0/P1配额。对P0先建立屏障、待同项目Work排空后再认领；对其余候选使用 `FOR UPDATE SKIP LOCKED`/CAS 直接转为 `dispatched`。事务提交后才发送 Broker 消息。多个 Actor 同时完成只会串行执行短认领段，不会超额投递，也不会为同一项目建立两个P0屏障。

轻量兜底只查询带索引的 RunState/WorkState，以及 `last_checked_at IS NULL` 的首次 URL 检查候选；不得扫描 180 天 Run、全部存量作品或 Citation/Event/Daily 大表。没有候选时只是一次有界索引查询。正常吞吐不依赖60秒周期：有 backlog 和空闲槽位时，完成即时补位必须在5秒内填充空位。

每日 04:00 维护只负责发现问题并创建 P3 `pending/stale` 状态，不在 Scheduler 进程内执行外部 HTTP、历史匹配或日桶重建。实际 URL 请求和投影重建继续由各自 Worker 队列执行。若某个 Run 在 04:00 之后才完成分析，其事务会直接创建 RunState，并由 60 秒派发器处理，不等待次日维护。

### 10.4 全局在途上限

- Run 与 Work 的轻量状态兜底周期：60 秒；
- Run 与 Work 投影共享全局最大活动数：8，与2进程×4线程一致；
- Scheduler 通过短事务级全局调度锁保证同一时刻只有一个认领循环计算剩余槽位；该锁只协调任务认领，不参与投影数据写入，也不是项目级写锁；
- 活动数按持有有效租约的 `dispatched + running` RunState 与 WorkState 合计；
- 单轮最多认领 `min(空闲槽位, batch_size)` 个任务。

普通认领原子将状态改为 `dispatched`、生成 `dispatch_token`、设置120秒消息交付租约并提交后再发送消息。P0 的 token 在排空阶段已写入项目 barrier，排空完成后才以同 token 把 RunState 改为 `dispatched`。上述阶段均不增加 `attempt_count`。Actor 实际开始时必须通过 token CAS 改为 `running`，此时才增加执行尝试次数，并把租约重置为从开始时计算的360秒执行租约。若 Broker 明确返回发送失败，使用 token CAS 立即恢复为可重试状态并解除P0 barrier；若进程在提交后、发送前崩溃，则由交付租约及 barrier 租约一起回收。过期 token Actor不得进入锁外计算，单纯消息交付失败也不得耗尽四次执行机会。

### 10.5 重试和超时

- 初次执行失败后最多自动重试 3 次，总尝试次数最多 4 次；
- 三次重试的退避时间依次为 30 秒、120 秒、300 秒；
- 消息交付租约：120 秒；
- 执行租约：360 秒；
- Actor 硬超时：300 秒；
- `lock_timeout`：5 秒；
- `statement_timeout`：120 秒。

锁超时、SQL 超时、Worker 被终止和暂时性数据库错误进入自动重试。事实门禁不满足、跨项目引用、缺失 Run `completed_at`、Run影响作品超过安全阈值和非法状态属于稳定业务错误，应保存脱敏错误码并等待事实变化或人工处理，而不是高频重试。每次状态终结或释放活动槽位后都尝试即时补位；补位失败不改变当前任务已提交结果，由60秒兜底恢复。

### 10.6 URL 检查分层与队列隔离

作品引用投影使用专用投影队列，按 2 进程 × 4 线程部署。链接可达性检查迁移到独立 `work_link_check` 队列和独立并发池，避免外部 HTTP 延迟占用投影的 8 个数据库执行线程。

当前 URL 扫描同时处理首次检查与 24 小时到期复查，实施时拆成两个候选集合：

- **首次检查：** 新作品提交后立即投递；60 秒轻量派发器只补偿 `last_checked_at IS NULL` 且无有效派发租约的作品，避免 Broker 发送失败后等待一天。
- **周期复查：** 每日 04:00 维护扫描 `last_checked_at IS NOT NULL` 且属于本维护日的到期作品，按批次投递独立 link-check 队列。

URL 维护任务发现新的 redirect/canonical 别名后，在作品行锁内递增 WorkState generation；新增引用回算再由正常 60 秒投影派发器执行。Scheduler 不等待外部 URL 请求完成，也不把 HTTP 调用放进数据库事务。

周期复查不得继续使用 `checked_at + 24小时` 作为下一次精确到期时刻，否则05:00完成的检查会错过次日04:00并延迟到约47小时。成功或失败完成后统一把 `next_check_at` 对齐到项目采用的下一维护日04:00边界；每日任务按该边界认领，并使用 `hash(work_id)` 将实际消息确定性延迟分散到04:00～06:00。重试不改变该作品当天的抖动槽位。

link-check Worker执行全局并发上限外，再增加同 `normalized_domain` 并发上限1和最小请求间隔，防止大量作品属于同一站点时在04:00形成外部请求洪峰。消息的延迟投递租约必须覆盖最大抖动和Worker启动余量，Actor仍以dispatch token校验，重复每日维护不能重复执行同一维护日检查。

## 11. 新增作品与存量作品增量模型

### 11.1 新增作品

每天集中导入的 300 个作品只各执行一次默认 30 天的历史初始化。完成后，该作品不再参加“每日全库存历史回扫”。

### 11.2 存量作品

存量作品的新增指标由每个新 Run 的增量投影持续推进。一个 Run 只处理该 Run 当前引用事实和受影响作品，不为每件存量作品重新扫描历史 30 天。

### 11.3 每日 04:00 维护与低频对账

每日维护固定在 04:00 运行，时区由全局配置指定。考虑当前项目采集计划集中在 00:00，该时间窗通常能够避开采集启动高峰；它仍不是 Run 正常投影的唯一触发点。维护任务包含两个逻辑阶段：

1. 批量投递已到期作品 URL 可达性复查；
2. 执行作品引用投影原有的深度补偿和定向对账。

投影维护只做以下定向检查：

- 当前版本状态是否缺失；
- 最近 180 天满足发布门禁但缺失 RunState 的 Run；
- 当前有效且缺失 WorkState 的存量作品；
- Run 完整性水位是否晚于投影水位；
- WorkState 是否存在过期租约、代际不一致或版本落后；
- Event 与 Daily 的桶计数/摘要是否不一致；
- 作品有效别名更新时间是否晚于最近成功 WorkState。

每日 Event/Daily 对账不得聚合全部历史表。项目控制状态保存 `reconcile_watermark_at`，每日只检查：

- 水位之后完成或更新的 RunState/WorkState 所影响的作品、Run和日期范围；
- 最近48小时重建的 Daily 桶；
- 稳定 completed 作品的确定性1%抽样，抽样种子固定为维护业务日期。

对账同时比较状态记录的 `projected_event_count`、桶数量、最早/最晚业务时间摘要与实际Event/Daily聚合。只有整轮成功才推进水位；中断后从项目控制状态游标继续。删除事件导致的孤儿Daily等无法由增量集合覆盖的情况，由每周一次显式 dry-run 全量三层对账检查；全量任务默认不修复，超过资源预算立即中止。生产初始配置默认关闭该全量任务，只有在脱敏生产量级 EXPLAIN/容量验证通过并配置独立低峰窗口后才开启；具备只读副本时优先在副本执行，不能让全量 dry-run 与04:00日常维护或采集分析争抢主库资源。

维护发现差异后只补建状态或把对应 Run/Work 标记为 `stale/pending`，由正常 Actor 修复；维护任务本身不得每天直接重算全部作品。URL 请求只投递到独立队列，Event/Daily 重建只投递到投影队列。两个阶段均使用持久主键游标按 100 条一批持续扫描，`batch_size` 是单事务批量而不是单日总量；单次维护最多处理 5000 个候选，超过上限时告警并保留游标供下一次维护或人工续跑。

04:00 维护入口必须先获取项目/全局维护租约。Nacos调整触发时间或Scheduler多副本运行时，只有持有当前 `maintenance_token` 的实例能够推进游标；旧配置已经启动的任务完成当前小批次后发现token失效即停止，不能与新Job并行扫描。

## 12. 两类回看配置拆分

### 12.1 新作品历史回看

```text
WORK_CITATION_WORK_BACKFILL_DAYS=30
```

只用于：

- 新作品首次初始化；
- 新增或变化别名的定向重建；
- 作品级人工重试；
- 作品投影版本升级的默认重建范围。

该配置第一阶段为全局配置，不增加项目级或单次导入参数。修改配置只影响新创建的请求代；已进入状态表的任务继续使用冻结的 `window_start_at/requested_at`。

### 12.2 Run 缺失状态补偿

```text
WORK_CITATION_PROJECTION_BACKFILL_DAYS=180
```

只用于每日 04:00 维护检查最近 180 天内是否存在“Run 已完成、事实完整性已通过，但 `geo_work_citation_projection_state` 没有对应记录”的情况。发现后补建 RunState `pending`，随后由 60 秒轻量派发器认领，再由 Run Actor 按该 Run 增量投影。

该配置不是作品历史查询范围，也不会每天重算半年内的全部作品。将其保留为 180 天可以在作品初始化只查 30 天的同时，维持半年范围内的 Run 任务遗漏恢复能力。

## 13. API 读取语义与兼容

### 13.1 作品投影状态对象

作品导入结果、作品列表和作品详情增加统一的 `projection` 对象：

```json
{
  "status": "processing",
  "operation": "rebuild",
  "has_snapshot": false,
  "is_current": false,
  "is_complete": false,
  "window_start_at": "2026-07-16T10:00:00+08:00",
  "coverage_start_at": null,
  "coverage_through_at": null,
  "requested_at": "2026-08-15T10:00:00+08:00",
  "completed_at": null,
  "projected_event_count": null,
  "error_code": null
}
```

API 展示状态映射：

- `pending/dispatched/running` 且无快照：`processing`；
- `pending/dispatched/running/stale` 且有快照：`stale`；
- `failed` 且无快照：`failed`；
- `failed` 且有快照：`failed_stale`；
- `completed_generation == requested_generation`：`completed`。

`is_current` 同时考虑 WorkState 当前代和项目 Run 投影水位，不能只看作品初始化是否完成。`coverage_start_at` 来自最近成功 Work历史初始化，`coverage_through_at` 取作品初始化完成上界与项目连续 Run 投影水位共同确认的上界；存在未完成的中间 Run 时不得越过缺口。

### 13.2 指标返回规则

- 无成功快照：`citation_summary = null`，前端显示“处理中”或“处理失败”，不得显示 0。
- 成功快照且确实没有引用：返回正常数值零，`status=completed`。
- 有旧快照但新一代 stale/failed：继续返回旧 `citation_summary`，同时返回明确状态和稳定错误码。
- 请求范围完全落在可信覆盖区间内时才返回 `is_complete=true`。
- 请求开始早于 `coverage_start_at`、结束晚于连续 `coverage_through_at`，或范围内存在 stale/failed Run缺口时，默认 `citation_summary=null`，返回 `is_complete=false` 和稳定原因 `projection_range_incomplete`。
- 增加可选 `allow_partial=false`；只有客户端显式传入 `allow_partial=true` 时才返回部分统计，并同时返回实际 `calculated_period`，不得把部分值包装成完整值。
- `window_start_at` 是当前请求窗口，不等同于成功覆盖水位；API不得用它替代 `coverage_start_at`。

### 13.3 导入和重试

导入响应立即返回已创建作品及其 `projection.status=processing`，可附带本次 `projection_pending_count`，不新增导入批次状态表。

增加幂等的作品投影重试入口：

```text
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/projection/retry
POST /api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/projection/retry
```

权限与作品管理操作一致。接口只在作品行锁下创建更高代请求并返回状态，不直接依赖一次 Broker 发送结果。对运行中任务重复调用会合并为更新的一代，不并行启动同一作品的两个有效写任务。

### 13.4 现有 Run 水位

项目级 `data_scope.projection_status/projection_updated_at/calculated_through/has_stale_projection` 继续表示 Run 增量投影水位；作品对象中的 `projection` 表示作品自身初始化或维护状态。两者共同决定页面是否为当前完整数据。

## 14. 错误处理与可观测性

### 14.1 稳定错误码

状态表只保存稳定、脱敏错误码，至少包括：

```text
projection_lock_timeout
projection_statement_timeout
projection_actor_timeout
projection_dispatch_lease_expired
projection_execution_lease_expired
projection_generation_superseded
projection_source_generation_changed
projection_integrity_not_ready
projection_missing_run_completed_at
projection_run_fanout_exceeded
projection_scope_mismatch
projection_database_error
projection_unknown_error
```

原始 SQL、Provider token、回答正文和完整异常载荷不得写入状态表。详细堆栈只进入受控应用日志，并携带 `project_id/work_id/run_id/generation/token` 等非敏感关联字段。

### 14.2 指标

Run 与 Work 必须分类型记录：

- pending、running、retryable failed、terminal failed 数；
- 最老 pending 等待秒数；
- Scheduler 每轮候选数、认领数、空闲槽位和 Broker 发送失败数；
- dispatch kick调用数、合并数、失败数和槽位释放到补位的延迟；
- P0/P1/P2/P3活动槽位、项目 barrier 等待时间和Worker空闲率；
- Actor 处理耗时 P50/P95/P99；
- SQL 扫描行数、生成 Event 数和重建 Daily 桶数；
- 行锁等待、锁超时、statement timeout；
- 租约过期、重复投递、过期 token 和代际 superseded 次数；
- Run P0 与 Work P1/P2/P3 的等待时间分布。

### 14.3 告警阈值

- 最老 P0/P1 pending 超过 15 分钟：警告；超过 30 分钟：严重；
- Work Actor P95 连续 15 分钟超过 20 秒：警告；
- 任一终态失败：按项目聚合告警；
- 5 分钟窗口内锁超时率超过 2%：警告；
- 有效租约过期重投率连续 15 分钟超过 5%：警告；
- 8 个活动槽位持续占满且队列仍增长超过 10 分钟：容量告警。
- 有 pending backlog 且空闲槽位持续超过5秒：严重告警；
- 除同项目P0 barrier排空窗口外，集中导入期间P1活动槽位低于7且存在可运行候选超过30秒：警告；
- URL同域名限流等待、每日到期数和预计清空时间超过维护窗口：容量告警；
- 每日增量对账扫描行数/耗时超过预算或维护游标连续两天未推进：严重告警。

## 15. 数据迁移与存量状态引导

### 15.1 数据库迁移

实施时基于实际 Alembic head 新增一个 revision，不修改已发布迁移。迁移新增 WorkState、项目级投影控制状态、必要约束和经执行计划证明的索引；RunState 保持 Run 级，但状态约束增加 `dispatched` 并复用 `lease_until` 的交付/执行双阶段语义，不进行多态改造。

应用回滚不默认 downgrade 数据库。新表在功能开关关闭时可以安全保留。

### 15.2 存量作品引导

上线前按项目执行只读审计：

1. 当前投影版本的 RunState 是否覆盖目标 Run 范围；
2. Event 与 Daily 是否一致；
3. 项目时区快照和事实完整性水位是否一致。

审计通过的项目可把已有投影视为旧成功快照，为每件存量作品创建：

```text
completed_generation = 1
requested_generation = 2
status = stale
request_reason = version_upgrade
priority = P3
```

这样 API 在渐进重建期间继续返回旧数据，同时明确标记 stale。审计未通过的项目创建 `completed_generation=0` 的 P3 `pending` 状态，无成功快照时返回 null，不把未经验证的数据标为有效。

每日 04:00 维护通过 `TrackedWork LEFT JOIN WorkState` 定向发现 `is_deleted=false` 且缺少状态的存量作品，每批最多补建配置数量的 P3 WorkState。`UNIQUE(work_id)` 和 Upsert/CAS 保证重复维护幂等；Scheduler 只补状态，不直接创建 Event/Daily。存量状态引导按项目、按主键小批次提交，不与每天新增 300 件的 P1 任务争抢保留容量。首次上线和日常维护使用同一幂等缺失状态扫描，不增加一次性平行流程。

## 16. 发布、切换与回滚

### 16.1 发布顺序

1. 部署新表、状态机、Scheduler、Actor、API schema 和监控，但保持新读写开关关闭。
2. 执行迁移和只读审计，验证 RunState 不受影响。
3. 停止并排空旧 `work_tracking` 投影 Worker，确保没有持有项目级锁协议的旧任务继续执行。
4. 一次性切换全部投影 Worker 到统一作品行锁协议；禁止新旧锁协议混跑。
5. 启动专用投影队列 2 进程 × 4 线程和独立 link-check 队列。
6. 同步开启细粒度锁、状态写入和 Scheduler，先观察 Run P0，再灰度新增作品 P1。
7. 执行单项目 300 件容量验收；通过后开启 API 新状态语义。
8. 最后以 P3 渐进引导存量作品并启用低频对账。

### 16.2 功能开关

写状态、Scheduler、细粒度锁实现和 API 新状态读取分别设置受控开关，确保可以先构建和观测，再切换用户可见语义。细粒度锁、状态写入和 Scheduler 必须在排空旧 Worker 后作为一个发布批次切换，不允许只开启其中一项。生产配置必须 fail-fast 校验：执行租约大于 Actor 硬超时、P0屏障租约不短于执行租约、交付租约为正、活动上限等于已部署投影线程数、P0/P1保留槽位之和等于活动上限、作品回看和Run补偿天数为正、URL抖动不超过维护窗口、每日抽样比例在0～100之间。

### 16.3 回滚

发生异常时：

1. 关闭新 Scheduler 和作品状态写入；
2. 等待或终止新 Worker，并确认无新协议任务运行；
3. 恢复同版本旧 Worker 和旧 API 读取开关；
4. 保留 WorkState 表和已生成投影，不执行生产 downgrade；
5. 根据状态 token 和审计日志定位未完成任务，修复后重新开启。

回滚过程中同样禁止项目锁旧 Worker 与行锁新 Worker 并行写入。

## 17. 测试与容量验收

### 17.1 Red-Green 单元与服务测试

实现阶段对可观察行为采用 Red-Green TDD，至少覆盖：

- SQL 在数据库层包含 `completed_at` 半开区间，且 Python 不再承担范围过滤；
- 新作品导入事务原子创建 WorkState；
- generation、token、`pending→dispatched→running` 双租约、重试和过期消息状态机；
- 有/无快照下的 processing、stale、failed 和真实零返回；
- Scheduler 的 P0/P1硬配额、同项目 Run barrier、全局活动上限8和发送失败恢复；
- P0 barrier 在成功、终态失败、发送失败、Actor崩溃和租约过期时均能按token安全解除，不能永久阻断同项目Work；
- 单批300件只触发一次即时kick时，Actor完成能够连续补位，不受60秒兜底吞吐上限限制；
- 有 backlog 和空槽时补位延迟≤5秒，多个并发kick不会超额认领；
- dispatched Actor开始后重新设置完整执行租约，Broker等待时间不侵蚀执行租约；
- dispatched交付失败不增加attempt_count，只有成功CAS进入running才消耗一次执行机会；
- 60 秒轻量派发只扫描状态和首次 URL 检查候选，不执行深度补偿查询；
- 每日 04:00 维护补建缺失 RunState/WorkState 并投递到正确队列；
- 04:00 之后完成的 Run 在 60 秒内被派发，不等待次日维护；
- 首次 URL 检查即时投递失败后由轻量派发恢复，周期复查只由每日维护触发；
- 05:00完成的URL检查仍在次日维护日被认领，不会延迟到约47小时；
- 新作品防抖期内发现别名只合并同一代投影，超时后submitted URL仍能继续；
- URL每日消息在04:00～06:00确定性分散，同域名并发不超过1；
- 每日Event/Daily对账只读取水位后的变化与固定抽样，不做全历史聚合；
- 请求超出可信覆盖范围默认返回null，显式allow_partial才返回部分值；
- 30 天作品回看与 180 天 Run 缺失状态补偿互不影响；
- retry API 幂等且只更新持久状态；
- link check 不占用投影队列线程。

### 17.2 PostgreSQL 并发集成测试

SQLite 不能证明行锁行为，以下场景必须在 PostgreSQL 上验证：

- 不同 `work_id` 的两个 Work Actor 能真正并行提交；
- 同一 `work_id` 的两个任务严格串行且最终代数正确；
- Run Actor 与 Work Actor 同时触及同一作品；
- Work锁外暂存后遇到generation/source_generation变化时不提交旧结果；
- Scheduler为同项目P0建立barrier后不再派发新P1，已有P1排空前Run Actor不会投递且不占活动槽位；
- 别名新增、删除、作品 purge 与 Run 投影并发；
- Run Actor 对多个作品按升序加锁，无死锁；
- 5 秒锁超时进入退避重试，不部分提交；
- 120 秒 SQL 超时整体回滚；
- Worker 在接收消息前丢失由120秒交付租约恢复，在执行提交前被终止由360秒执行租约恢复；
- Broker 发送失败和重复发送不会丢任务或重复事件；
- P0 Actor 异常退出后 barrier 租约可回收，旧 token 无法解除新 P0 建立的 barrier。

### 17.3 一致性测试

- 冻结样本上的原始 Citation 实时计算、Event 和 Daily 三层一致；
- 同一 `work_id + observation_id` 至多一个事件；
- Work 窗口替换只影响冻结窗口，purge 清理全部事件；
- Run 替换使用新旧作品和日桶并集；
- 失败事务保留最后成功快照；
- `completed_generation=0` 且零事件时仍返回 null，不误判为真实零；
- `completed_generation>0` 且零事件时返回 completed + 数值零；
- 请求范围跨出 `coverage_start_at/coverage_through_at` 时不返回伪完整指标；
- PostgreSQL集合式写入与SQLite兼容路径在冻结样本上完全一致。

### 17.4 单项目 300 件容量场景

验收数据必须满足：

- 300 个不同作品在同一项目一次性导入；
- 每件作品按默认 30 天窗口匹配脱敏生产量级事实；
- 同时存在正常 Run P0 增量任务；
- 投影 Worker 固定为 2 进程 × 4 线程；
- 总活动上限固定为 8；
- 同时存在一个正常同项目P0 Run，并验证barrier排空后执行；
- link check 使用独立队列。

通过标准：

1. 至少 285 个作品在 900 秒内 completed；
2. 无故障容量场景下，300 个作品在 1800 秒内全部 completed，且无终态失败；Worker 终止、Broker 发送失败等故障注入在独立恢复场景验收，不放宽本条容量标准；
3. Work Actor P95 ≤ 20 秒，P99 ≤ 60 秒；
4. 正常 Run P0 不出现超过 15 分钟的排队，且不造成P1 SLA失败；
5. 数据库 `dispatched + running` 从未超过8；
6. 无死锁、无重复 Event、无遗漏 Event、无假零值；
7. 有P1 backlog时空闲槽位不连续超过5秒；除同项目P0 barrier排空/执行窗口外，P1可运行候选存在时活动槽位通常不少于7；
8. CPU、连接池、锁等待、Python峰值内存和磁盘临时文件未超过部署基线告警阈值，连接池等待P95低于100毫秒且无获取超时；
9. 与旧 `.all()`/ORM逐行实现相比，PostgreSQL集合式路径结果完全一致且峰值内存不随事件数线性放大。

如未达到上述标准，先依据 EXPLAIN、锁等待和线程占用定位瓶颈，再决定调整索引、批次或 Worker 数；不得仅通过无限增加线程掩盖数据库瓶颈。

## 18. 配置基线

生产建议初始值：

```text
WORK_CITATION_PROJECTION_ENABLED=false
WORK_CITATION_WORK_STATE_ENABLED=false
WORK_CITATION_PROJECTION_SCHEDULER_ENABLED=false
WORK_CITATION_FINE_GRAINED_LOCK_ENABLED=false
WORK_CITATION_PROJECTION_READ_ENABLED=false
WORK_CITATION_PROJECTION_BATCH_SIZE=100
WORK_CITATION_PROJECTION_SCAN_SECONDS=60
WORK_CITATION_PROJECTION_MAX_IN_FLIGHT=8
WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS=7
WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS=1
WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED=true
WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=120
WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS=360
WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS=360
WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS=120
WORK_CITATION_RUN_MAX_AFFECTED_WORKS=2000
WORK_CITATION_MAINTENANCE_ENABLED=true
WORK_CITATION_MAINTENANCE_HOUR=4
WORK_CITATION_MAINTENANCE_MINUTE=0
WORK_CITATION_MAINTENANCE_TIMEZONE=Asia/Shanghai
WORK_CITATION_MAINTENANCE_BATCH_SIZE=100
WORK_CITATION_MAINTENANCE_MAX_CANDIDATES=5000
WORK_CITATION_PROJECTION_MAX_ATTEMPTS=4
WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS=300
WORK_CITATION_PROJECTION_STATEMENT_TIMEOUT_SECONDS=120
WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS=5
WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS=30,120,300
WORK_CITATION_PROJECTION_BACKFILL_DAYS=180
WORK_CITATION_WORK_BACKFILL_DAYS=30
WORK_TRACKING_LINK_CHECK_RECHECK_DAYS=1
WORK_TRACKING_LINK_CHECK_JITTER_SECONDS=7200
WORK_TRACKING_LINK_CHECK_PER_DOMAIN_CONCURRENCY=1
WORK_CITATION_RECONCILE_INCREMENTAL_LOOKBACK_HOURS=48
WORK_CITATION_RECONCILE_DAILY_SAMPLE_PERCENT=1
WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED=false
```

部署基线：

```text
projection worker: 2 processes × 4 threads
link-check worker: 独立队列与独立并发池
```

每个投影 Worker 进程的数据库连接池常驻容量不得低于4个执行线程，并至少保留1个短时溢出连接用于状态回写/恢复；Scheduler、API和link-check进程按各自峰值单独核算。部署前必须验证“所有副本的 `pool_size + max_overflow` 总和 + 运维保留连接”不超过 PostgreSQL `max_connections`，并监控连接获取等待，避免把线程并行度转换成数据库连接排队。

上述业务配置均由环境变量/Nacos 管理，不写入 `geo_monitor_schedule`。`geo_monitor_schedule` 只保留项目采集 Cron 和创建 MonitorRun 的原有语义。配置名称实施时应优先复用现有命名；本节已明确语义和值，不允许继续由一个 `BACKFILL_DAYS` 同时控制作品回看和 Run 缺失状态补偿。P0/P1保留槽位是“候选同时存在时”的最低保障，不是静态闲置线程：一类无候选时，另一类可以机会性使用全部8个槽位。

现有 `WORK_TRACKING_LINK_CHECK_SCAN_SECONDS` 不再控制已完成首次检查作品的周期复查；周期复查统一由每日 04:00 维护触发。兼容发布期间该旧 interval Job 必须随新维护 Job 切换而停用，避免同一到期作品被两套扫描器重复认领。旧的小时数配置若需兼容，只能换算为维护业务日间隔，不能继续直接计算 `checked_at + 24小时`。

Nacos 在运行期修改轻量扫描周期、每日维护时间或启用状态时，Scheduler 必须通过配置重载钩子调用 `reschedule_job/pause_job/resume_job`；不得只更新 Settings 而让已注册 Trigger 继续使用旧值。必须重建时使用固定 Job ID、`replace_existing=true` 和 `max_instances=1`，且每日维护仍受数据库 maintenance token/lease保护，避免热更新与旧运行实例重叠。Worker进程数和线程数属于Compose进程启动参数，不承诺通过Nacos热更新。

## 19. 文档与运维影响

实施时按监测域规则：

1. 新增 `docs/change-notes/<topic>.md`，记录 API、配置、队列、迁移和部署变化；
2. 更新 `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 的 projection 对象、null/stale 语义和 retry API；
3. 更新作品引用采集生命周期，说明 Work 与 Run 双通道触发；
4. 更新 `.env.example`、Docker Compose/部署说明和监控手册；
5. 在集成分支依据 change-note 同步监测总 API 文档和原型映射；
6. 不覆盖本分支中用户已有的 `docs/geo-monitor/设计文档.md` 未提交内容，实施时以增量、人工可审查方式合并。

## 20. 最终验收标准

1. `geo_work_citation_projection_state` 保持 Run 级，新增独立 WorkState 表。
2. 同项目不同作品可并行写入，同一作品所有写路径按行锁串行。
3. Work 历史查询在 SQL 内限定冻结的 `[window_start_at, requested_at)`。
4. 新作品首次回看默认 30 天且可全局配置。
5. Run 缺失状态仅补偿最近 180 天，与作品回看配置完全解耦。
6. 存量作品通过 Run 增量持续更新，不执行每日全库存 30 天重扫。
7. Scheduler 以状态表为可靠任务源，具备 token、交付/执行双租约、即时补位、退避、硬配额和全局活动上限8的背压。
8. 集中导入期间P1/P0在候选同时存在时分别保留7/1个活动配额；同项目P0通过不占Worker槽位的调度barrier先排空已有P1，再投递执行。
9. 无快照返回 null + processing/failed；有旧快照返回旧数据 + stale/failed；真实零只在成功快照后返回。
10. Event、Daily 和状态完成在同一事务原子提交，失败不产生部分结果。
11. 单项目 300 件在 2×4 Worker 下达到 95%/15 分钟、100%/30 分钟目标。
12. 新旧锁协议不混跑，迁移、灰度、监控和无数据库 downgrade 回滚路径完整。
13. 60秒轻量兜底、事务后即时kick、Actor完成即时补位与每日04:00深度维护职责分离；正常吞吐不受60秒轮询上限约束。
14. URL首次检查与周期复查分离；周期复查按下一维护日边界计算并在04:00～06:00抖动，同域名受限流，不会退化为约48小时复查。
15. 新作品首次投影有120秒有界防抖，能够合并首次URL别名变化且不会无限等待链接检查。
16. Work Actor采用锁外集合式暂存、锁内输入版本校验和原子交换，长历史查询不占用作品行锁。
17. 每日一致性检查按持久水位增量执行并固定抽样；全历史三层对账不进入每日Cron。
18. API明确返回 `coverage_start_at/coverage_through_at/is_complete`，请求超出覆盖范围默认不返回伪完整指标。
19. 每日维护包含周期URL可达性复查和投影深度补偿，但两类实际执行使用独立队列，且不向 `geo_monitor_schedule` 写入系统维护配置。
20. 项目 Run barrier 使用token和租约，所有成功、失败、过期与崩溃恢复路径均可回收，且旧Actor不能误解除新屏障。

## 21. P0/P1/P2 风险闭环索引

| 级别 | 原风险 | 设计闭环 | 验证入口 |
| --- | --- | --- | --- |
| P0 | 60秒轮询与单轮派发上限使15分钟吞吐理论不足 | 事务后kick、Actor完成补位、活动上限8、空槽5秒内填充 | 10.3～10.4、17.4 |
| P0 | P0连续优先导致300件P1长期饥饿 | 候选同时存在时P1/P0硬配额7/1，无P0时P1可占满8槽 | 10.2、17.1、17.4 |
| P1 | 消息在Broker排队时消耗执行租约并产生重复执行 | `dispatched`交付租约与`running`执行租约分离，token CAS后才累计尝试 | 6.3、10.4～10.5、17.2 |
| P1 | Work长查询持有作品锁，Run/别名/删除路径阻塞或死锁 | SQL锁外暂存、统一锁序、短事务校验与原子交换 | 8.1、9.1～9.4、17.2 |
| P1 | Run barrier等待占Worker槽位/超时，异常退出后永久阻塞项目 | Scheduler持有可回收token+lease屏障，排空后才投递Actor，旧token不能解除新屏障 | 6.4、9.3、10.3～10.4、17.2 |
| P1 | `checked_at + 24小时`配合04:00任务造成约47小时复查 | 下一维护日边界 + 04:00～06:00确定性抖动，首次/周期检查拆分 | 10.6、17.1、18 |
| P1 | submitted与redirect/canonical变化导致新作品30天回算重复 | 120秒有界防抖、同一代合并、超时按submitted继续 | 7.1、17.1 |
| P1 | 每日Event/Daily全表对账随库存线性增长 | 持久水位、48小时增量、1%稳定抽样；全量dry-run默认关闭且单独验收 | 11.3、17.1、18 |
| P1 | 查询超出30天覆盖范围却返回看似完整的指标 | 明确覆盖上下界和`is_complete`，默认返回null，显式请求才允许部分值 | 13.1～13.2、17.3 |
| P2 | `.all()`与ORM逐行Event写入造成峰值内存和写放大 | PostgreSQL临时暂存/CTE、`INSERT ... SELECT`、集合式Daily聚合 | 8.1、17.3～17.4 |
| P2 | Nacos重调度、Scheduler多副本造成维护任务重叠 | 固定Job ID、`max_instances=1`、reschedule钩子、数据库maintenance token/lease | 11.3、18 |
| P2 | 2×4线程把排队从Worker转移到数据库连接池 | 每进程连接池容量下限、全副本连接总预算与连接等待验收 | 17.4、18 |

仍需通过实施阶段验证的残余风险包括：真实生产数据分布下的SQL执行计划、单Run影响作品超过2000件、同项目同时出现多个高耗时P0、URL目标站点限流，以及数据库临时文件/连接总预算。上述情况已经设置阈值、告警或受控失败边界，但不能在没有容量证据时宣称由2×4线程无条件解决。

本设计完成确认和文档评审后，下一步仅生成实施计划；实施必须继续遵循 Red-Green TDD、PostgreSQL 并发验证和完成前证据验证流程。
