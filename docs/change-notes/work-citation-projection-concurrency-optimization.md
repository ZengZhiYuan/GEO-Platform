# 作品引用投影并发与追踪逻辑优化

## 变更摘要

作品引用投影链路从「每项目写锁 + 单队列 + 366 天窗口」升级为「作品/项目级状态机 + 统一行锁序 + 双租约 + 双队列 + 每日 04:00 维护」。投影读取返回
作品级 `WorkProjectionRead`（状态矩阵、覆盖窗口与 `allow_partial` 语义），并新增手工重试接口。Run 级发布水位、作品级处理状态与项目级水位分别在两张新表中以 UNIQUE 行表达，同一项目 Run 之间以 P0 barrier 串行化。

## API 契约变化

### 1. 新增投影重试接口（两个监测前缀均提供）

```text
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/projection/retry
POST /api/v1/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/projection/retry
```

- 锁作品行 → 更高代 `manual_retry`（priority=2）→ 提交后 kick；运行中重复调用只合并更高代（幂等，不重复执行）。
- 返回 `data` 为 `WorkProjectionRead`（与列表/详情/趋势同构）。
- 功能关闭（`WORK_CITATION_TRACKING_ENABLED=false`）时返回 `40400`，与整组作品引用接口一致。

### 2. 作品投影读状态 `WorkProjectionRead`（12 字段）

列表、详情、趋势、引用证据分页的 `projection` 统一为该结构（除 `operation`/`has_snapshot`/`is_current`/`is_complete`/`status` 外均可空）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | string | `processing` / `stale` / `failed` / `failed_stale` / `completed` |
| `operation` | string | `rebuild` / `purge` |
| `has_snapshot` | bool | 是否已有可信快照（`completed_generation > 0`），绝不从事件行反推 |
| `is_current` | bool | 作品当前代完成 **且** 项目 Run 水位当前 |
| `is_complete` | bool | 本次查询范围是否全部落在可信覆盖内（不等于作品完成） |
| `window_start_at` | string/null | **当前请求窗口起点，不是覆盖下界** |
| `coverage_start_at` | string/null | 最近成功 Work 初始化（覆盖起点） |
| `coverage_through_at` | string/null | 覆盖终点：取作品初始化完成上界与项目连续 Run 投影水位上界之 min，停在不完整/非当前 Run 之前 |
| `requested_at` / `completed_at` | string/null | 请求时间 / 快照完成时间 |
| `projected_event_count` | integer/null | 快照投影事件数；**仅 `completed` 时是真实零**，其余状态为 null 或不确定值 |
| `error_code` | string/null | 失败/不完整原因（如 `projection_range_incomplete`） |

### 3. 状态语义（页面必须区分）

| `status` | 含义 |
| --- | --- |
| `processing` | pending/dispatched/running，无快照（首次处理或重建） |
| `stale` | 有新请求未完成，但已有旧快照可展示 |
| `failed` | 当前代执行失败且无快照 |
| `failed_stale` | 当前代执行失败，但旧快照可展示 |
| `completed` | `completed_generation == requested_generation` |

- **真实零值只出现在 `completed`**：无快照时 `summary` 为 null，**不得把 null 当 0 展示**；`stale`/`failed_stale` 展示的是旧快照，需给出「数据正在补录更新」提示。
- 覆盖越界（窗口起点早于 `coverage_start_at`，或终点晚于 `coverage_through_at`）且 `allow_partial=false`：`is_complete=false`、`error_code=projection_range_incomplete`、摘要为 null（旧统计不伪装为零）。
- `allow_partial=true`：返回实际计算区间 `calculated_period`，`is_complete` 恒为 false，绝不标记完整。
- `is_current=false` 表示作品代际未追上或项目内存在未完成/非当前 Run（水位落后）。

### 4. 趋势接口破坏性变更（前端必须适配）

`GET .../works/{work_id}/trend` 的 `data.projection` 形状从 `{status, version, updated_at}` **改为 `WorkProjectionRead`**：
`version` 与 `updated_at` **已删除**（不再单独暴露 Run 级版本号）。依赖 `version`/`updated_at` 的旧前端读取会得到 `undefined`，需按新结构迁移。`items[]` 按日趋势字段不变。

### 5. 其余契约不变

`/summary`、`/works`、`/works/batch`、`/works/import`、`/works/import-template`、`/works/export`、`/works/{work_id}`、`/works/{work_id}/citations`、`DELETE /works/{work_id}` 路径、筛选参数与错误码不变。统一响应 envelope、分页字段、功能开关与租户隔离语义不变。

## 数据与迁移影响

迁移 `geo_monitoring_0045`（`down_revision=geo_monitoring_0044`，当前唯一 head）：

- 新增 `geo_work_citation_work_projection_state`：作品级投影状态，`UNIQUE(work_id)`，`work_id` 声明外键指向 `geo_tracked_work.id`；含 `operation`（rebuild/purge）、`priority`（1/2/3）、`requested_generation` / `completed_generation`（约束 `completed <= requested`）、`window_start_at` / `requested_at`、`lease_until` / `dispatch_token`、`attempt_count`、`next_retry_at`、`error_code`；扫描/租约/项目级索引。
- 新增 `geo_work_citation_project_projection_state`：项目级 Run 发布水位，`UNIQUE(project_id)`。
- `geo_work_citation_projection_state`（RunState）状态枚举增加 `dispatched`，新增 `next_retry_at` 列；`dispatched` 表示已认领交付租约、消息已交给 Broker。
- 迁移只做结构扩展，不复制、重命名或删除存量业务数据；**不写入任何 `geo_monitor_schedule` 行**（04:00 维护与 60 秒兜底均为进程内 APScheduler 系统 Job）。
- 无自动 downgrade：应用回滚不默认 downgrade 数据库（见「发布与回滚」）。

## 配置变化

### 删除的配置键（迁移时必须清理）

| 旧键 | 替代 |
| --- | --- |
| `WORK_CITATION_PROJECTION_LEASE_SECONDS`（900） | 拆分为交付/执行双租约：`WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS`（120）、`WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS`（360） |
| `WORK_TRACKING_LINK_CHECK_RECHECK_HOURS`（24） | `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS`（1，行为等价换算） |
| `WORK_CITATION_PROJECTION_BACKFILL_DAYS` 旧值 366 | **拆分后永不设 366**：`WORK_CITATION_WORK_BACKFILL_DAYS=30`（作品重建回看窗口）与 `WORK_CITATION_PROJECTION_BACKFILL_DAYS=180`（缺失 RunState 补偿回看窗口） |
| 旧 `MAX_ATTEMPTS=5` | `WORK_CITATION_PROJECTION_MAX_ATTEMPTS=4` |

### 新增/语义变化的关键键

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `WORK_CITATION_WORK_STATE_ENABLED` / `WORK_CITATION_PROJECTION_SCHEDULER_ENABLED` / `WORK_CITATION_FINE_GRAINED_LOCK_ENABLED` | false | 功能落地开关；开启前须完成迁移、审计与容量验收 |
| `WORK_CITATION_PROJECTION_SCAN_SECONDS` | 60 | 调度器兜底扫描周期（消息丢失/租约过期恢复） |
| `WORK_CITATION_PROJECTION_MAX_IN_FLIGHT` / `P1_RESERVED_SLOTS` / `P0_RESERVED_SLOTS` | 8 / 7 / 1 | 8 个执行槽，P1 保留 7、P0 保留 1（`P0+P1==MAX_IN_FLIGHT`） |
| `WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED` | true | 同项目 Run 级 P0 barrier：barrier 窗口内该项目的 P1 执行被暂停 |
| `WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS` / `EXECUTION_LEASE_SECONDS` / `RUN_BARRIER_LEASE_SECONDS` | 120 / 360 / 360 | 消息交付租约 / 执行租约 / barrier 租约（秒） |
| `WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS` | `30,120,300` | 四次尝试的退避间隔 |
| `WORK_CITATION_MAINTENANCE_*` | enabled、hour=4、minute=0、时区 Asia/Shanghai | 每日 04:00 深度维护：URL 周期复查投递（04:00~06:00 确定性抖动）、WorkState 缺失补建、缺失 RunState 补偿（180 天窗口）、增量对账；单实例租约 + 持久游标 |
| `WORK_CITATION_WORK_BACKFILL_DAYS` / `PROJECTION_BACKFILL_DAYS` | 30 / 180 | 作品重建回看 / Run 缺失补偿回看（**永不 366**） |
| `WORK_CITATION_RECONCILE_*` | 48h / 1% / 周全量 dry-run | 增量对账：每日 1% 抽样、每周全量 dry-run、游标推进 |

`.env.example` 已与 `config.py` 逐项核对（键集合完全一致，自动化断言 `parsed_keys == expected_keys`）；发布迁移配置时同步清理旧键。

## Worker 与调度变化

- **队列拆分：** `work_tracking`（投影 Dispatcher + Work Actor + Run Actor，生产 2 进程 × 4 线程）与 `work_link_check`（URL 链接检查，1 进程 × 4 线程，按 `normalized_domain` 进程内信号量限流）。外部 HTTP 延迟与每域限流不再占用投影执行线程。
- **流程：** Run 完整性门禁 `passed` → 同事务 `mark_run_projection_pending` → Run Actor 带 P0 barrier 重建 Run 级水位（source generation）→ 作品导入/别名/删除触发 WorkState 请求（防抖 `WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS=120`）→ Work Actor（P1）执行投影；删除/别名写回触发更高代（priority=2）。
- **失败与恢复：** 60 秒兜底扫描对「从未预订或租约过期」的请求重选派发（消息丢失可恢复）；执行失败按 `30/120/300` 秒退避，第 4 次尝试后进入终态失败；`manual_retry` 开启新代（`attempt_count` 按代重置）。
- **统一锁序（防死锁）：** 业务写事务固定按升序 `TrackedWork → 对应 WorkState/RunState → Event → Daily` 加锁；禁止任何别名、删除或人工修复路径先锁状态行再等待作品行。
- **不新增 `geo_monitor_schedule` 行**：60 秒兜底与 04:00 维护均为 Scheduler 进程内注册的系统 Job。

### ⚠️ 发布前必须执行：Jenkinsfile 一行补丁

`Jenkinsfile` 的 `restartServices` 列表当前**不包含 `worker-work-link-check`**。任何发布本功能（含新 worker 镜像）前，必须先在该列表追加 `'worker-work-link-check'`（一行），否则首次 Jenkins 发布只会重启投影 worker、**永远不会启动链接检查 worker**，`work_link_check` 队列无人消费。

## 可观测性与告警

新结构化事件（均为 **INFO 级**，logger 位于 `work_citation_projection_dispatch` / `work_citation_projection` / `work_citation_projection_maintenance`）：

`projection_dispatch_claim`、`projection_dispatch_send_failure`、`projection_actor_completed`、`projection_lock_timeout`、`projection_backfill_delay`、`projection_barrier_wait`、`projection_reconcile_watermark`（共 7 个；维护轮次不单独成事件，仅通过 `projection_reconcile_watermark` 与普通 INFO 日志观测）。

**依赖声明：** 上述事件是下述告警规则的唯一输入。生产日志采集必须包含这些 logger 的 INFO 级别；若采集链路只保留 WARNING，必须把 `projection_dispatch_send_failure`、`projection_lock_timeout` 等失败路径事件升级为 WARNING，否则告警将永远静默。

固定告警阈值（`backend/scripts/release_observability.py::PROJECTION_ALERT_RULES`，设计 §14.3）：

| 规则 | 阈值 |
| --- | --- |
| `oldest_pending_15m_warn_30m_severe` | P0/P1 最老 pending：15 分钟警告、30 分钟严重 |
| `work_actor_p95_20s_15m_warn` | Work Actor P95 连续 15 分钟超过 20 秒警告 |
| `lock_timeout_rate_2pct_5m_warn` | 5 分钟锁超时率超过 2% 警告 |
| `lease_expiry_rate_5pct_15m_warn` | 15 分钟有效租约过期率超过 5% 警告 |
| `slots_full_backlog_10m_capacity` | 8 槽占满且 backlog 持续增长 10 分钟容量告警 |
| `backlog_idle_slots_5s_severe` | 有 backlog 且存在空槽超过 5 秒严重 |
| `p1_below_7_slots_30s_warn` | 排除同项目 P0 barrier 窗口后，P1 可运行却低于 7 槽超过 30 秒警告 |
| `maintenance_cursor_2d_stale_severe` | 维护游标两天未推进严重 |

## 存量引导与对账

`backend/scripts/backfill_work_citation_projection.py`（Task 10）：

- 只读审计取向：无 180 天内可验证 Run 或缺少完整性水位 → `pending`，默认零写入。
- 提供缺 RunState 补偿（180 天窗口）、WorkState 批量补建与逐项对账；并发场景使用 `projection_state_conflict` + `resume_cursor` 幂等推进（该码仅为脚本内存错误分类，不进入数据库 `error_code`，13 个稳定错误码集合不变）。
- 使用方法与 dry-run 前置要求见脚本帮助与 README「作品引用投影启用顺序」。

## 发布与回滚

### 发布顺序（固定，设计 §16.1）

1. 执行迁移 `alembic upgrade head`（至 `geo_monitoring_0045`），**所有功能开关保持关闭**（`WORK_CITATION_*_ENABLED=false`）。
2. 只读审计/引导：`backfill_work_citation_projection.py` 先 dry-run，审批后 `--apply`，再 dry-run 确认 `remaining_runs=0` 且 `event_mismatches=0`。
3. 排空旧 Worker（停止旧 `worker-work-tracking`，等待在飞任务收敛）。
4. 一次切换统一锁协议（`WORK_CITATION_FINE_GRAINED_LOCK_ENABLED=true` 等开关一次性打开，不做部分切换）。
5. 启动 2×4 投影 Worker（`work_tracking`）与独立链接检查 Worker（`work_link_check`；**先补 Jenkinsfile `restartServices` 一行**）。
6. 先观察 P0（Run Actor/barrier）再观察 P1（Work Actor），确认告警基线正常。
7. 300 件容量验收（见下节）通过后，开启新读取 `WORK_CITATION_PROJECTION_READ_ENABLED=true`。
8. P3 存量渐进引导：批量补建 + 增量对账窗口逐步放开。

### 回滚（设计 §16.3）

1. 先禁用新调度与状态写入（`WORK_CITATION_PROJECTION_SCHEDULER_ENABLED=false` 等），停止产生新的投影/维护写入。
2. 排空新 Worker（`worker-work-tracking` / `worker-work-link-check` 停止并等待在飞任务收敛）。
3. 恢复旧 Worker 与旧实时读路径（`WORK_CITATION_PROJECTION_READ_ENABLED=false` 回退实时聚合；API 自动回源）。
4. **保留两张新状态表**：只回滚应用与读取开关，**不执行数据库 downgrade**；新表继续由维护对账消费或在下次发布复用。

## PostgreSQL 验证（Task 12）

- PG 并发套件（含 11 个并发/EXPLAIN 契约用例、8 个 performance-contract PG 用例与 5 个 roundtrip 用例）在隔离 PostgreSQL 容器（postgres:16，`geo-capacity-test-pg`）实机执行：**24 passed / 3 skipped**（主控独立复跑确认 `24 passed, 3 skipped, 31.16s`）。3 个 skip 为 0043 无自动 downgrade 的历史用例——函数体与断言逐字保留，属「结构性不可执行」而非测试弱化。
- 实机首跑曾全 FAILED（EXPLAIN JSON 顶层为数组的解析缺陷 + SQLAlchemy 2.0 `select(*cols)` 构造缺陷 + 来源代数比较括号优先级缺陷），均已修复并复验（见 `docs/geo-monitor/work_trace/` 记录）。
- 300 件容量验收：**已通过**（`accepted=True`）。在一次性 Docker 容器 `geo-capacity-test-pg`（postgres:16，`127.0.0.1:55432`，库 `geo_capacity_test`）实机执行；验收脚本 `backend/scripts/benchmark_work_citation_projection.py` 带隔离库名白名单 + 空库门禁 + 故障注入独立场景。验收命令（逐字）：

  ```powershell
  MIGRATION_TEST_DATABASE_URL="postgresql+psycopg2://<user>:<pwd>@127.0.0.1:55432/geo_capacity_test" backend\.venv\Scripts\python.exe backend\scripts\benchmark_work_citation_projection.py --execute --confirm-isolated-db --works 300 --backfill-days 30 --max-in-flight 8 --json-output .pytest-tmp\work-citation-capacity.json
  ```
- 结果：种子致密化（每作品 30 天窗口 12 条事实 / 12 个业务日，12 个历史 Run × 6 条 Observation，事件共 3630 条）下 300/300 全部完成（`completed_at_900s=300` 超阈 285、`completed_at_1800s=300`），p50=1767ms / p95=2950ms（SLA 20s）/ p99=3034ms（SLA 60s），`max_active=8` 满槽，`duplicate_events=0`、`missing_events=0`、`fake_zero_snapshots=0`、`terminal_failures=0`、`pool_acquire_timeouts=0`，日桶与事件完全一致（`daily_bucket_count=3630 == expected_daily_buckets=3630`，mismatch=false）。
- **近似面（诚实声明，不推断超范围达标）**：基准为**单进程 8 线程 + 进程内队列**（stub broker 不投递），不是 2 进程 × 4 线程经 Redis broker 的部署形态——进程间无队列延迟、无跨进程连接池竞争；criteria 7（空闲槽 ≤5s）与 criteria 8（资源峰值）未由脚本测量，不推断达标；`pool_checkout_wait_ms` 仅反映进程内池（实测 p50/p95/max=0ms）。通过项对应 criteria 1-6、9-10 的进程内口径，边界声明详见 Task 12 报告。
- 验收判据（`evaluate_acceptance`，actual 为 None 一律不达标）：900 秒内完成率（`completed_at_900s`）、1800 秒上限（`completed_at_1800s`）、终态失败为 0、P95/P99 时延低于固定阈值、最大活跃数 ≤ 8、重复/缺失事件为 0、无假零快照、无连接池获取超时；`accepted=true` 且 `completed_900s=300`。

## 前端影响

- 趋势接口 `projection` 形状破坏性变更（`version`/`updated_at` 删除）——前端需迁移到 `WorkProjectionRead`。
- 页面必须区分 processing / stale / failed / failed_stale / completed；`summary` 为 null 时**不得显示为 0**；stale 系状态展示旧快照并提示补录中；`allow_partial=true` 时展示 `calculated_period` 与「不完整」标识。
- 新增 retry 接口调用（详情页「重新投影」入口）；详细类型与交互建议见 [作品引用追踪前端对接接口文档](../geo-monitor/作品引用追踪前端对接接口文档.md)。

## 测试

以下命令均为 `backend\.venv\Scripts\python.exe` 实际执行（基准：分支基线 7 个 geo_generate 域确定性失败为环境事实，与本功能无关）：

- Task 1 迁移/模型：251 passed；alembic 单 head `geo_monitoring_0045`；`upgrade head --sql` RC=0。
- Task 2 Actor 状态机：27/27 新测试；修复轮后 28 passed。
- Task 3 三接口并发：专项 30 passed/6 skipped（PG-only skip），consumers 72 passed。
- Task 4 Run Actor/barrier：专项 34 passed。
- Task 5 Work Actor：专项 31 passed，consumers 116 passed。
- Task 6 事实完整性触发点与 300 件单事务断言：专项 42 passed。
- Task 7 调度器/60 秒兜底：专项 43 passed。
- Task 8 04:00 维护：专项 35 passed（维护 20 + 调度 12 + Nacos 3）。
- Task 9 读取/状态矩阵/retry：专项 90 passed（RED 26 failed → GREEN）。
- Task 10 引导与对账脚本：脚本专项 17 passed；maintenance 回归 38 passed。
- Task 11 可观测性/独立 Worker：专项 31 passed + runtime event 15 passed；`-k env_example` 5 passed。
- Task 12 PG 套件实机：24 passed / 3 skipped（主控复跑确认）；geo_monitoring + 基线回归 1939 passed / 236 skipped 零失败。
- 全量回归（各 Task 快照）：3446+ passed，失败数与基线一致（7 确定性 + 间歇 flaky 均为 geo_generate 域）。
- 本文档检查：`rg -n "T[B]D|T[O]DO|待量[化]|待确[认]"` 无命中；`git diff --check` 无行尾空白。

## 文档同步

- 前端契约与类型：[作品引用追踪前端对接接口文档.md](../geo-monitor/作品引用追踪前端对接接口文档.md)
- 生命周期：[采集任务生命周期说明.md](../geo-monitor/采集任务生命周期说明.md)
- 数据流与 ER：[数据流转说明.md](../geo-monitor/数据流转说明.md)、[ER图.md](../geo-monitor/ER图.md)
- 发布与回滚、配置清单：[README.md](../../README.md)、[.env.example](../../.env.example)
- 设计：[2026-08-15-work-citation-projection-concurrency-optimization-design.md](../superpowers/specs/2026-08-15-work-citation-projection-concurrency-optimization-design.md)

监测总 API 文档与原型/API 映射不在功能分支修改，由 `test` 集成阶段依据本 change-note 同步。
