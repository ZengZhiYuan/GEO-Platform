# 作品引用投影并发与增量调度优化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在单项目每日集中导入 300 个作品、投影 Worker 固定为 2 进程 × 4 线程的条件下，实现可靠的作品级历史投影、Run 增量投影、行锁并发写入、04:00 维护、覆盖状态 API 和可验证的容量边界。

**Architecture:** 保留 `geo_work_citation_projection_state` 的 Run 级语义，新增作品级状态和项目级控制状态；数据库状态是可靠任务源，Broker 只负责唤醒。Scheduler 通过即时 kick、Actor 完成补位和 60 秒兜底统一派发，Work/Run Actor 使用锁外集合式暂存、作品行锁短事务校验和 Event/Daily 原子交换；链接检查使用独立队列，每日 04:00 维护只发现和投递任务。

**Tech Stack:** Python 3.11、FastAPI、Pydantic v2、SQLAlchemy 2.0、Alembic、PostgreSQL、SQLite 测试、Dramatiq、Redis、APScheduler、Nacos、pytest、Docker Compose。

## Global Constraints

- 事实来源以当前代码、测试和已确认设计 `docs/superpowers/specs/2026-08-15-work-citation-projection-concurrency-optimization-design.md` 为准；冲突时该设计覆盖 2026-08-13 基线设计中的锁、状态、调度和回看配置。
- 所有后端 Python、pytest 和 Alembic 命令必须显式使用 `backend\.venv\Scripts\python.exe` 或 `backend\.venv\Scripts\alembic.exe`；当前工作树缺少 `backend/.venv` 时，执行前先按项目 README 建立该环境，禁止回退到系统 Python 或 Conda。
- 可观察业务行为采用 Red-Green TDD；SQLite 只验证业务兼容语义，行锁、`SKIP LOCKED`、临时表、查询计划和并发提交必须使用显式配置的隔离 PostgreSQL 测试库。
- `geo_observation_citation` 继续作为唯一原始引用事实，不改变 URL 精确匹配算法，不使用 LLM 生成确定性指标。
- 外部 HTTP、Broker 发送和大范围历史查询不得位于持有作品行锁的事务内；所有写路径固定按升序 `TrackedWork → WorkState/RunState → Event → Daily` 加锁。
- Work 重建使用冻结的 `[window_start_at, requested_at)`；默认作品回看 30 天，缺失 RunState 补偿 180 天，两者不得共用一个配置。
- 全局活动数是持有有效租约的 RunState/WorkState `dispatched + running` 总和，固定上限 8；P0/P1 同时有候选时保留 1/7 槽，无 P0 时 P1 可使用 8 槽。
- 消息交付租约 120 秒、执行租约 360 秒、Run barrier 租约 360 秒、Actor 硬超时 300 秒、SQL 超时 120 秒、锁超时 5 秒；执行尝试总数 4，退避为 30/120/300 秒。
- 正常吞吐依靠事务提交后的即时 kick 和 Actor 完成后的即时补位；60 秒扫描只做轻量恢复，不扫描 180 天 Run、全库存作品或 Event/Daily 大表。
- 每日维护固定为 Asia/Shanghai 04:00；URL 周期复查在 04:00～06:00 确定性抖动，同域名并发 1；维护配置不写入 `geo_monitor_schedule`。
- 每日对账只使用持久水位、最近 48 小时和稳定 1% 抽样；每周全量 dry-run 初始关闭，不得在未完成生产量级验证时启用或自动修复。
- 写状态、统一调度、细粒度锁和新 API 读取均默认关闭；上线时新旧锁协议不得混跑，应用回滚不默认 downgrade 数据库。
- 生产路径必须使用 PostgreSQL 集合式写入；禁止 `.all()` 加 ORM 逐行构造作为生产 Work/Run 大结果集实现。
- 自动测试不得访问真实 Provider、生产 Redis 或远程业务数据库；PostgreSQL 用例只允许使用显式 `MIGRATION_TEST_DATABASE_URL`。
- 当前功能分支新增监测侧 change-note，不直接修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`；两份总文档由集成分支同步。
- 保护当前用户改动：不得覆盖 `docs/geo-monitor/设计文档.md` 和 `docs/geo-monitor/work_trace/` 中的未提交内容。
- 未经用户明确要求，不创建/切换分支，不提交、不推送、不创建 PR；各任务以 review checkpoint 结束。

---

## 文件结构与职责

### 新建文件

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/services/work_citation_projection_state.py` | WorkState 请求代际、Run/Work 双租约状态机、项目 source generation 与稳定错误码 |
| `backend/app/geo_monitoring/services/work_citation_projection_dispatch.py` | 全局活动上限、P0/P1 配额、P0 barrier、可靠认领、Broker 发送恢复和即时 kick |
| `backend/app/geo_monitoring/services/work_citation_projection_maintenance.py` | 04:00 维护租约、缺失状态补建、增量对账、持久游标和稳定抽样 |
| `backend/app/worker/actors/work_link_check.py` | 独立 `work_link_check` 队列 Actor，隔离外部 HTTP 与投影线程 |
| `backend/alembic/versions/20260816_0045-geo_monitoring_0045_work_citation_projection_concurrency.py` | 新增 WorkState/ProjectState，扩展 RunState 和链接检查索引 |
| `backend/tests/geo_monitoring/test_work_citation_projection_state.py` | 作品代际、双租约、source generation 和错误状态测试 |
| `backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py` | 活动上限、硬配额、barrier、发送失败和即时补位测试 |
| `backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py` | 04:00 维护租约、游标、180 天补建和增量对账测试 |
| `backend/tests/geo_monitoring/test_work_citation_projection_postgres.py` | PostgreSQL 行锁、`SKIP LOCKED`、临时暂存和死锁回归 |
| `backend/scripts/benchmark_work_citation_projection.py` | 单项目 300 作品容量场景、故障注入和 JSON 结果输出 |
| `backend/tests/scripts/test_benchmark_work_citation_projection.py` | 容量脚本参数、安全门禁和结果判定测试 |
| `docs/change-notes/work-citation-projection-concurrency-optimization.md` | 监测侧 API、配置、队列、迁移、部署和验收增量 |

### 修改文件

| 文件 | 职责变化 |
| --- | --- |
| `backend/app/geo_monitoring/models.py` | 注册作品级和项目级状态；RunState 增加 `dispatched/next_retry_at` |
| `backend/app/core/config.py` | 拆分回看/租约配置，增加调度、维护、URL 和 fail-fast 约束 |
| `backend/app/geo_monitoring/services/work_citation_projection.py` | 移除项目写锁，增加 SQL 时间下推、PostgreSQL 集合式暂存、作品行锁和原子交换 |
| `backend/app/geo_monitoring/services/work_citation_tracking.py` | 导入/删除原子写 WorkState、返回 projection、覆盖范围门禁和 retry 服务 |
| `backend/app/geo_monitoring/services/work_link_checker.py` | 下一维护日计算、同域限制、作品行锁、别名代际合并和防抖释放 |
| `backend/app/geo_monitoring/services/fact_integrity.py` | Run 发布时递增 source generation、写 pending 并在提交后 kick |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 事实状态变化时递增 source generation，保持 stale→重分析→pending 链路 |
| `backend/app/geo_monitoring/services/work_citation_projection_read.py` | 合并 WorkState 与连续 Run 水位，计算可信覆盖和部分读取范围 |
| `backend/app/geo_monitoring/work_citation_schemas.py` | 增加作品 projection、nullable summary、覆盖字段和 retry 响应 |
| `backend/app/geo_monitoring/api/work_citation_tracking.py` | 增加 `allow_partial` 和作品投影 retry 路由 |
| `backend/app/worker/actors/work_tracking.py` | 只保留 Run/Work 投影 Actor，使用 generation+token 并完成即时补位 |
| `backend/app/scheduler/jobs.py` | 注册 60 秒轻量派发和每日 04:00 维护，停用旧 URL interval Job |
| `backend/app/scheduler/main.py` | 注册 Nacos 重调度 hook 和两个系统 Job |
| `backend/scripts/backfill_work_citation_projection.py` | 增加存量 WorkState 审计/引导和断点续跑，不建立平行回填流程 |
| `backend/scripts/release_observability.py` | 输出状态积压、槽位、barrier、租约、维护水位和连接等待验收项 |
| `docker-compose.yml` | 投影 Worker 改为 2×4，新增独立 link-check Worker |
| `.env.example`、`README.md` | 完整配置、连接预算、发布/回滚与容量命令 |
| `backend/tests/test_config.py`、`backend/tests/test_deployment_contract.py` | 配置关系和 Compose 队列/并发契约 |
| `backend/tests/scheduler/test_schedule_jobs.py`、`backend/tests/test_nacos_config.py` | Job 触发、热更新和防重入 |
| `backend/tests/worker/test_work_citation_projection_actor.py` | Run/Work Actor token、双租约、故障和补位 |
| `backend/tests/geo_monitoring/test_work_citation_projection_service.py` | SQL 边界、集合式替换、purge、generation/source generation 校验 |
| `backend/tests/geo_monitoring/test_work_citation_projection_api.py` | processing/stale/failed/真实零、覆盖范围和 partial API |
| `backend/tests/geo_monitoring/test_work_link_checker.py` | 首次检查、维护日边界、抖动、同域并发和别名防抖 |
| `backend/tests/scripts/test_work_citation_projection_backfill.py` | 存量状态引导、dry-run、幂等和增量对账 |
| `backend/tests/scripts/test_release_observability.py` | 新投影指标与告警输入 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | projection 对象、null/stale、partial 和 retry 契约 |
| `docs/geo-monitor/采集任务生命周期说明.md`、`数据流转说明.md`、`ER图.md` | Work/Run 双通道、状态表、调度与锁顺序 |

---

### Task 1: 配置、ORM 与 Alembic 控制面基础

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Create: `backend/alembic/versions/20260816_0045-geo_monitoring_0045_work_citation_projection_concurrency.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_models.py`
- Modify: `backend/tests/test_migration_baseline.py`
- Modify: `backend/tests/test_migrations.py`

**Interfaces:**
- Produces ORM: `WorkCitationWorkProjectionState`, `WorkCitationProjectProjectionState`
- Changes ORM: `WorkCitationProjectionState.status` accepts `dispatched`; adds `next_retry_at`
- Produces config fields exactly matching section 18 of the design, plus `WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS=1`

- [ ] **Step 1: 写配置和模型失败测试**

```python
def test_projection_concurrency_defaults(settings):
    assert settings.WORK_CITATION_PROJECTION_MAX_IN_FLIGHT == 8
    assert settings.WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS == 7
    assert settings.WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS == 1
    assert settings.WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS == 120
    assert settings.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS == 360
    assert settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS == 180
    assert settings.WORK_CITATION_WORK_BACKFILL_DAYS == 30


def test_projection_control_tables_exist():
    assert WorkCitationWorkProjectionState.__tablename__ == "geo_work_citation_work_projection_state"
    assert WorkCitationProjectProjectionState.__tablename__ == "geo_work_citation_project_projection_state"
```

同时断言 WorkState 的状态、代际、窗口、priority、event count 约束和三个设计索引；ProjectState 的 `project_id` 唯一以及 barrier/maintenance/cursor 时间列均为 `DateTime(timezone=True)`。

- [ ] **Step 2: 运行 Red**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py -k "projection_concurrency" backend\tests\geo_monitoring\test_work_citation_projection_models.py
```

Expected: FAIL，缺少新配置和两个 ORM 模型。

- [ ] **Step 3: 实现配置及 fail-fast 关系**

在 `Settings` 中删除旧单一 `WORK_CITATION_PROJECTION_LEASE_SECONDS` 的运行时使用，增加以下完整基线；最后一项把设计要求的“同域名最小请求间隔”固定为可配置的 1 秒初值：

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
WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS=1
WORK_CITATION_RECONCILE_INCREMENTAL_LOOKBACK_HOURS=48
WORK_CITATION_RECONCILE_DAILY_SAMPLE_PERCENT=1
WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED=false
```

模型校验固定为：

```python
if self.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS <= self.WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS:
    raise ValueError("projection execution lease must exceed actor time limit")
if self.WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS < self.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS:
    raise ValueError("run barrier lease must cover execution lease")
if self.WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS + self.WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS != self.WORK_CITATION_PROJECTION_MAX_IN_FLIGHT:
    raise ValueError("P0/P1 reserved slots must equal max in flight")
```

旧 `WORK_TRACKING_LINK_CHECK_RECHECK_HOURS` 替换为 `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS`；发布前通过 Nacos/.env 同步切换，不保留两套实际计算来源。

- [ ] **Step 4: 实现 ORM 和 0045 迁移**

迁移以当前 `geo_monitoring_0044` 为 `down_revision`；若执行时 Alembic head 已前移，先更新 revision 文件名和 `down_revision`，禁止制造第二个 head。WorkState 使用 `UNIQUE(work_id)` 和指向 `geo_tracked_work.id` 的非级联外键；ProjectState 使用 `UNIQUE(project_id)`。RunState 先删除旧 status check，再增加含 `dispatched` 的 check，并增加 `next_retry_at`。

WorkState 必须落地以下业务列：

```text
project_id, work_id, operation, request_reason, priority, status,
requested_generation, completed_generation, window_start_at, requested_at,
projection_version, dispatch_not_before, dispatch_token, lease_until,
attempt_count, next_retry_at, projected_event_count, coverage_start_at,
source_generation_snapshot, processed_at, completed_at, error_code
```

ProjectState 必须落地以下控制列：

```text
project_id, source_generation, run_barrier_active, run_barrier_run_state_id,
run_barrier_token, run_barrier_lease_until, last_maintenance_at,
maintenance_token, maintenance_lease_until, run_cursor_completed_at,
run_cursor_id, work_cursor_id, reconcile_watermark_at
```

- [ ] **Step 5: 验证迁移契约**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py backend\tests\geo_monitoring\test_work_citation_projection_models.py backend\tests\test_migration_baseline.py backend\tests\test_migrations.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: PASS；单 head；离线 SQL 包含两张新表、RunState check 替换和首次 URL 检查部分索引。

- [ ] **Step 6: Review checkpoint**

核对迁移不修改 Event/Daily 事实口径、不级联物理删除作品数据、不写默认启用开关。

---

### Task 2: 作品请求代际、双租约与项目来源代数

**Files:**
- Create: `backend/app/geo_monitoring/services/work_citation_projection_state.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_state.py`
- Modify: `backend/tests/worker/test_work_citation_projection_actor.py`

**Interfaces:**
- Produces: `WorkProjectionClaim(work_id: int, project_id: int, generation: int, operation: str, window_start_at: datetime, requested_at: datetime, projection_version: int, dispatch_token: str, source_generation: int)`
- Produces: `request_work_projection(db: Session, work: TrackedWork, *, reason: str, operation: str = "rebuild", priority: int, requested_at: datetime | None = None, dispatch_not_before: datetime | None = None) -> WorkCitationWorkProjectionState`
- Produces: `bump_project_source_generation(db: Session, project_id: int) -> int`
- Produces: `claim_work_execution(db: Session, work_id: int, generation: int, token: str) -> WorkProjectionClaim | None`
- Produces: `complete_work_projection(...) -> bool`, `fail_work_projection(...) -> bool`

- [ ] **Step 1: 写 generation 和快照语义失败测试**

```python
state = request_work_projection(db, work, reason="new_work", priority=1, requested_at=frozen_now)
assert state.requested_generation == 1
assert state.completed_generation == 0
assert state.window_start_at == frozen_now - timedelta(days=30)
assert state.dispatch_not_before == frozen_now + timedelta(seconds=120)

again = request_work_projection(db, work, reason="alias_changed", priority=2, requested_at=later)
assert again.requested_generation == 2
assert again.status == "pending"
```

覆盖无快照 `pending`、有快照 `stale`、purge/restore、更高代覆盖旧 token、零事件成功仍有快照。

- [ ] **Step 2: 写双租约失败测试**

断言 `dispatched` 不增加 `attempt_count`；只有 token+generation CAS 成功进入 `running` 才加一；交付租约过期恢复不消耗执行机会；执行失败按 30/120/300 秒设置 `next_retry_at`；第四次失败成为终态。

- [ ] **Step 3: 实现状态服务**

状态更新必须使用条件 `UPDATE ... RETURNING`，完成条件固定为：

```python
WHERE work_id = :work_id
  AND requested_generation = :generation
  AND dispatch_token = :token
  AND status = 'running'
```

错误只保存设计中的稳定错误码。`bump_project_source_generation` 使用 PostgreSQL upsert/SQLite 兼容分支，并与事实状态变更共用调用方事务。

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

- [ ] **Step 4: 运行状态专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_state.py backend\tests\worker\test_work_citation_projection_actor.py -k "generation or lease or attempt or source_generation"
```

Expected: PASS；旧 token 和旧 generation 均不能改变最新状态。

- [ ] **Step 5: Review checkpoint**

核对状态服务不发送 Broker 消息、不执行历史查询，且所有 datetime 为 aware UTC。

---

### Task 3: SQL 时间下推、集合式暂存与作品行锁原子交换

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_service.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py`

**Interfaces:**
- Consumes: `WorkProjectionClaim`
- Produces: `replace_work_projection_claim(session_factory, claim: WorkProjectionClaim) -> int`
- Produces: `replace_run_projection_claim(session_factory, run_id: int, token: str, source_generation: int) -> int`
- Produces: `lock_tracked_works(db: Session, project_id: int, work_ids: Sequence[int]) -> list[int]`

- [ ] **Step 1: 写半开区间 SQL 失败测试**

构造边界前、左边界、右边界前和右边界 Run，断言只生成 `[window_start_at, requested_at)` 内事件；捕获 SQL，断言 `MonitorRun.completed_at` 的上下界位于数据库 WHERE，不再在 Python 循环过滤。

- [ ] **Step 2: 写锁与回滚失败测试**

覆盖不同 work_id 可独立提交；同一作品 Work/Run/purge 按行锁串行；generation、别名集合或项目 source generation 在暂存后变化时不替换旧事件；Daily 插入失败时 Event、Daily、状态整体回滚。

- [ ] **Step 3: 实现 PostgreSQL 暂存路径**

同一专用连接分两个事务：第一事务创建 `ON COMMIT PRESERVE ROWS` 临时事件表并执行 `INSERT ... SELECT`；第二个短事务按升序锁作品和状态，复核输入后执行 `DELETE ... RETURNING`、`INSERT ... SELECT` 和一次 Daily 聚合。临时表名固定，不拼接用户输入；每个 Actor 使用独立连接。

核心筛选必须包含：

```sql
run.completed_at >= :window_start_at
AND run.completed_at < :requested_at
AND run.analysis_status IN ('completed', 'partial_success')
AND run.fact_integrity_status = 'passed'
AND observation.status = 'success'
AND observation.is_valid = true
AND citation.is_citation = true
```

- [ ] **Step 4: 保留 SQLite 兼容路径并移除项目写锁**

SQLite 可继续用小结果集 ORM 构造以支持单元测试；PostgreSQL 分支不得调用旧 `_build_work_events(...).all()`。删除 `acquire_project_projection_lock()` 的业务调用，所有 Run 新旧作品集合去重后按 `work_id` 升序锁定。Run 影响作品超过 2000 时抛出 `ProjectionBuildError("projection_run_fanout_exceeded")`。

- [ ] **Step 5: 运行投影服务测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_citation_projection_performance_contract.py
```

Expected: PASS；PostgreSQL 专属用例未配置隔离库时明确 SKIP。

- [ ] **Step 6: Review checkpoint**

检查生产分支没有 `.all()` 大结果集、没有动态 SQL 标识符注入、没有在作品锁内执行历史匹配。

---

### Task 4: 统一 Dispatcher、8 槽背压与可恢复 P0 Barrier

**Files:**
- Create: `backend/app/geo_monitoring/services/work_citation_projection_dispatch.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`

**Interfaces:**
- Produces: `ProjectionDispatch(subject_type: Literal["run", "work"], subject_id: int, generation: int | None, dispatch_token: str)`
- Produces: `dispatch_available_projection_tasks(session_factory, *, run_sender: Callable[[int, str], None], work_sender: Callable[[int, int, str], None], now: datetime | None = None) -> int`
- Produces: `kick_work_citation_projection_dispatch(session_factory=None) -> int`

- [ ] **Step 1: 写活动上限和配额失败测试**

```python
assert dispatch_available_projection_tasks(factory, run_sender=send_run, work_sender=send_work) == 8
assert active_count(db) == 8
assert work_dispatch_count == 7
assert run_dispatch_count == 1
```

覆盖无 P0 时 8 个 P1、P2/P3 只借用空槽、多个并发 kick 不超过 8、最老 P1 超过 10 分钟停止 P2/P3。

- [ ] **Step 2: 写 barrier 生命周期失败测试**

同项目有 running Work 时，Dispatcher 建立 `run_state_id+token+lease` barrier、RunState 保持 pending 且不计活动数；Work 排空后的下一次 kick 才将 RunState 置 `dispatched`。成功、发送失败、终态失败、租约过期均解除；旧 token 不能解除新 barrier。

- [ ] **Step 3: 实现唯一认领函数**

PostgreSQL 使用事务级全局调度 advisory lock，仅包围活动计数、barrier 回收/续租和候选 CAS；候选读取使用 `FOR UPDATE SKIP LOCKED`。SQLite 使用进程锁兼容测试。事务提交后按 `ProjectionDispatch` 发送 Broker；发送失败用 token CAS 恢复对应状态并释放 barrier。

- [ ] **Step 4: 实现 60 秒恢复语义**

回收过期 `dispatched/running`、处理到期 `failed.next_retry_at`、续租排空中的 barrier；不得在此函数调用 `_backfill_missing_run_states`、扫描 Citation/Event/Daily 或执行 URL 周期复查。

- [ ] **Step 5: 运行 Dispatcher 专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_dispatch.py backend\tests\scheduler\test_schedule_jobs.py -k "projection or barrier or quota or dispatch"
```

Expected: PASS；并发 kick 后数据库有效活动数始终 `<= 8`。

- [ ] **Step 6: Review checkpoint**

核对 barrier 排空不占 Worker 槽位，P0 出现后不抢占正在运行的 P1，也不会阻断其他项目。

---

### Task 5: Run/Work Actor、双租约执行与即时补位

**Files:**
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_state.py`
- Modify: `backend/tests/worker/test_work_citation_projection_actor.py`

**Interfaces:**
- Produces Actor: `rebuild_work_citation_projection(work_id: int, generation: int, dispatch_token: str)`
- Preserves Actor: `rebuild_run_work_citation_projection(run_id: int, dispatch_token: str)`
- Produces service: `execute_work_projection(work_id: int, generation: int, dispatch_token: str, session_factory=None) -> None`
- Preserves service: `execute_run_projection(run_id: int, dispatch_token: str, session_factory=None) -> None`

- [ ] **Step 1: 写 Actor Red 测试**

覆盖 `dispatched→running` 时才开始 360 秒租约和增加 attempt；重复消息 no-op；Actor 在提交前被终止后由执行租约恢复；generation/source generation 变化返回 superseded；成功、失败和 superseded 后均调用一次 kick。

- [ ] **Step 2: 实现 Actor 编排**

两个 Actor 均设置 `max_retries=0` 和 `time_limit=300000`。服务入口按“短事务执行认领 → 锁外暂存 → 短事务原子交换/完成 → 独立失败状态事务”执行；`finally` 中调用 kick，kick 异常只记日志，不回滚已提交投影。

- [ ] **Step 3: 实现 Run barrier 复核和续租**

Run Actor 开始时必须验证项目控制行的 `run_barrier_run_state_id` 和 token、同项目 Work 活动数为零；计算阶段按固定间隔续租。完成或失败使用 token CAS 释放，发现新 token 时不得修改 barrier。

- [ ] **Step 4: 运行 Actor 专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_work_citation_projection_actor.py backend\tests\geo_monitoring\test_work_citation_projection_service.py -k "actor or token or lease or superseded"
```

Expected: PASS；Broker 等待不侵蚀执行租约，交付失败不消耗执行尝试。

- [ ] **Step 5: Review checkpoint**

确认旧 `backfill_work_citation_projection(work_id)` 和 `purge_work_citation_projection(work_id)` 直接任务入口已被 generation+token Work Actor 取代。

---

### Task 6: Run 发布、作品导入与删除的可靠状态触发

**Files:**
- Modify: `backend/app/geo_monitoring/services/fact_integrity.py`
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_fact_integrity.py`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: `request_work_projection`, `bump_project_source_generation`, `kick_work_citation_projection_dispatch`
- Produces invariant: 作品+submitted alias+WorkState 同事务；Run passed+RunState+source generation 同事务

- [ ] **Step 1: 写原子触发失败测试**

断言 300 件导入在一次事务内各创建 generation=1/P1/new_work WorkState，`dispatch_not_before=now+120s`；Broker 发送失败不影响作品创建，状态仍可由 Dispatcher 恢复。删除写更高代 purge，不能直接发送无 token purge Actor。

- [ ] **Step 2: 修改作品创建和删除事务**

在 `create_works()` 的首次 `db.commit()` 前为每件作品调用 `request_work_projection()`；提交后分别尝试首次 link-check 和一次 projection kick。`delete_work()` 先 `SELECT ... FOR UPDATE`，软删除别名并创建更高代 purge，然后提交并 kick。

- [ ] **Step 3: 修改事实完整性与补录链路**

`publish_run_after_integrity_check()` 在 passed 事务中调用 `mark_run_projection_pending()` 和 `bump_project_source_generation()`，提交后 kick。passed→failed、补录清理事实水位、重新 passed 均递增 source generation；补录服务不得直接重算 Event/Daily。

- [ ] **Step 4: 运行触发链测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_fact_integrity.py backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "projection or create or import or delete or integrity"
```

Expected: PASS；04:00 之后完成的 Run 无需等待次日维护即可进入可靠状态。

- [ ] **Step 5: Review checkpoint**

核对所有外部发送发生在 commit 后，失败只影响唤醒，不造成状态或业务数据丢失。

---

### Task 7: 首次 URL 检查、每日复查与独立队列

**Files:**
- Create: `backend/app/worker/actors/work_link_check.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_link_checker.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`

**Interfaces:**
- Produces Actor: `check_tracked_work_link(work_id: int, dispatch_token: str, maintenance_date: str | None = None)` on queue `work_link_check`
- Produces: `next_link_check_boundary(checked_at: datetime, timezone_name: str, recheck_days: int) -> datetime`
- Produces: `deterministic_link_check_delay_seconds(work_id: int, maintenance_date: date, jitter_seconds: int) -> int`

- [ ] **Step 1: 写边界与防抖失败测试**

05:00 完成检查时 `next_check_at` 必须为下一维护日 04:00，而非完成时间加 24 小时；同 work/date 抖动稳定且位于 0..7200 秒。首次成功/失败都提前释放同代 WorkState 防抖；首次检查超时不阻止 WorkState 在 120 秒后派发。

- [ ] **Step 2: 拆分首次与周期候选**

60 秒轻量恢复只选择 `last_checked_at IS NULL` 且无有效 token 的作品；04:00 维护只选择 `last_checked_at IS NOT NULL AND next_check_at <= maintenance_boundary`。周期消息使用 Dramatiq delay 选项，链接交付租约覆盖 7200 秒抖动和启动余量。

- [ ] **Step 3: 实现同域并发和最小间隔**

独立 link-check Worker 固定 1 进程；进程内按 `normalized_domain` 维护 `BoundedSemaphore(1)` 和上次请求单调时钟，最小间隔由 `WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS=1` 控制。外部 HTTP 前后不持有数据库事务。

- [ ] **Step 4: 合并别名代际**

HTTP 完成后先 `SELECT TrackedWork ... FOR UPDATE`，写 redirect/canonical；若 WorkState 仍是 generation=1 且未 running，只更新同代输入并把 `dispatch_not_before` 提前到当前时刻；已 running/completed 时调用 `request_work_projection(reason="alias_changed", priority=2)` 创建更高代。提交后 kick，不直接发送历史回算 Actor。

- [ ] **Step 5: 运行 URL 专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\scheduler\test_schedule_jobs.py -k "link or url or alias or maintenance"
```

Expected: PASS；同一维护日重复 Job 不会执行两个有效 token，链接任务不进入 `work_tracking` 队列。

- [ ] **Step 6: Review checkpoint**

确认 SSRF、DNS rebinding、硬墙钟超时和跨站 canonical 保护保持现有行为。

---

### Task 8: 60 秒兜底、每日 04:00 维护、游标与 Nacos 热更新

**Files:**
- Create: `backend/app/geo_monitoring/services/work_citation_projection_maintenance.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/app/scheduler/main.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`
- Modify: `backend/tests/test_nacos_config.py`

**Interfaces:**
- Produces: `MaintenanceResult(run_states_created: int, work_states_created: int, reconcile_candidates: int, link_checks_dispatched: int, cursor_exhausted: bool)`
- Produces: `run_work_citation_daily_maintenance(session_factory, *, now: datetime | None = None) -> MaintenanceResult`
- Produces Job IDs: `work_citation_projection_dispatch_scan`, `work_citation_daily_maintenance`

- [ ] **Step 1: 写维护租约和游标失败测试**

两个 Scheduler 实例同时运行时只有一个 token 能推进；旧 token 完成当前 100 行批次后停止。失败批次不推进 `reconcile_watermark_at`；成功批次保存 `(completed_at,id)` 和 `work_id` 游标；单轮最多 5000 候选。

- [ ] **Step 2: 实现缺失状态补建**

维护按 keyset 分页补建最近 180 天满足门禁但缺 RunState 的 Run，以及所有有效但缺 WorkState 的作品；使用唯一约束+upsert 幂等。补建只写 `pending/stale` 状态，不重建 Event/Daily。

- [ ] **Step 3: 实现增量对账候选**

候选仅来自水位后更新的 RunState/WorkState、最近 48 小时 Daily 和 `hash(work_id, maintenance_date) % 100 == 0` 的稳定 1% 样本。比较 event count、bucket count 和最早/最晚业务时间；差异转 P3 请求。全量 dry-run 开关默认 false，且不挂入每日 Cron。

- [ ] **Step 4: 注册系统 Job 和重载 hook**

60 秒 interval Job 只调用 Dispatcher 和首次 URL 补偿；04:00 `CronTrigger` 调用维护服务。`scheduler/main.py` 通过 `register_settings_reload_hook()` 注册闭包，对扫描周期、维护时间或 enabled 变化执行固定 Job ID 的 `reschedule_job/pause_job/resume_job`；Job 保持 `replace_existing=true/max_instances=1/coalesce=true`。

- [ ] **Step 5: 运行维护和 Nacos 专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py backend\tests\scheduler\test_schedule_jobs.py backend\tests\test_nacos_config.py -k "citation or maintenance or reschedule"
```

Expected: PASS；Nacos 修改后 APScheduler trigger 使用新值，旧维护实例不能继续推进游标。

- [ ] **Step 6: Review checkpoint**

用 SQL 监听断言空闲的 60 秒 Job 只访问带索引状态/首次 URL 候选，不访问 Citation/Event/Daily。

---

### Task 9: Projection API、可信覆盖、partial 与幂等重试

**Files:**
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_read.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Produces schema: `WorkProjectionRead(status, operation, has_snapshot, is_current, is_complete, window_start_at, coverage_start_at, coverage_through_at, requested_at, completed_at, projected_event_count, error_code)`
- Changes: `TrackedWorkListItem.citation_summary` and `TrackedWorkDetail.citation_summary` to `WorkCitationSummary | None`
- Produces: `retry_work_projection(db: Session, project_id: int, work_id: int) -> dict`
- Produces API: `POST /projects/{project_id}/citation-tracking/works/{work_id}/projection/retry`

- [ ] **Step 1: 写状态映射和真实零失败测试**

无快照 pending/failed 返回 null summary；有旧快照 stale/failed 返回旧 summary 和 `stale/failed_stale`；completed 且 event_count=0 返回正常零。`dispatched` 与 `running` 均映射 processing/stale。

- [ ] **Step 2: 写覆盖范围失败测试**

`coverage_start_at` 来自最近成功 Work 初始化，`coverage_through_at` 在首个未完成/非当前 Run 前停止。查询越界且 `allow_partial=false` 返回 `citation_summary=null/is_complete=false/error_code=projection_range_incomplete`；显式 true 返回 `calculated_period`，不得标记完整。

- [ ] **Step 3: 实现批量状态读取**

列表页一次查询当前页 WorkState 和项目连续 Run 水位，禁止 N+1。summary/list/detail/trend/export 共享 `resolve_projection_coverage()`；证据分页保持精确事实行，但响应同样携带 coverage 状态。

作品批量创建/导入的每个 item 返回 `projection.status=processing`，批次响应增加 `projection_pending_count`；接口仍立即返回，不新增导入批次状态表。

- [ ] **Step 4: 实现 retry 路由**

服务先做项目/租户校验并 `FOR UPDATE` 锁作品，再调用 `request_work_projection(reason="manual_retry", priority=2)`；提交后 kick。运行中重复调用只生成/合并更高代，不直接启动第二个有效 Actor。

- [ ] **Step 5: 运行 API 专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

Expected: PASS；两个 API 前缀均暴露 retry，未计算不再伪装为零。

- [ ] **Step 6: Review checkpoint**

核对旧项目级 `data_scope.projection_*` 仍表示 Run 水位，作品 `projection` 不替代它。

---

### Task 10: 存量作品状态引导、回填与增量对账工具

**Files:**
- Modify: `backend/scripts/backfill_work_citation_projection.py`
- Modify: `backend/tests/scripts/test_work_citation_projection_backfill.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_maintenance.py`

**Interfaces:**
- Adds CLI: `--bootstrap-work-states`, `--resume-cursor`, `--max-candidates`, existing `--apply`
- Preserves default: no `--apply` means zero writes

- [ ] **Step 1: 写存量引导 Red 测试**

审计通过项目的作品创建 `completed_generation=1/requested_generation=2/status=stale/priority=3`；审计失败项目创建 `completed_generation=0/status=pending`。重复 apply 不增加行，游标中断后从最后主键继续。

- [ ] **Step 2: 扩展现有脚本**

复用维护服务的缺失 WorkState 扫描和三层对账，不创建第二套 SQL。输出只包含项目/作品/Run ID、计数、水位和稳定错误码，不输出 URL、回答正文、SQL 或凭证。

- [ ] **Step 3: 拆分 30 天与 180 天默认范围**

作品引导请求冻结 `WORK_CITATION_WORK_BACKFILL_DAYS=30`；缺失 RunState 扫描使用 `WORK_CITATION_PROJECTION_BACKFILL_DAYS=180`。命令行未传范围时不得回退到旧 366 天值。

- [ ] **Step 4: 运行脚本测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scripts\test_work_citation_projection_backfill.py
```

Expected: PASS；dry-run 零写入，重复 apply 幂等，敏感字段不出现在 JSON。

- [ ] **Step 5: Review checkpoint**

确认脚本默认不连接远程库之外的任何服务，不投递真实 URL 检查，也不自动开启读开关。

---

### Task 11: 可观测性、独立 Worker 与部署契约

**Files:**
- Modify: `backend/scripts/release_observability.py`
- Modify: `backend/tests/scripts/test_release_observability.py`
- Modify: `docker-compose.yml`
- Modify: `.env.example`
- Modify: `README.md`
- Modify: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Adds queue: `work_link_check`
- Deployment defaults: projection `WORK_TRACKING_WORKER_PROCESSES=2`, `WORK_TRACKING_WORKER_THREADS=4`; link-check `WORK_LINK_CHECK_WORKER_PROCESSES=1`, `WORK_LINK_CHECK_WORKER_THREADS=4`

- [ ] **Step 1: 写部署和指标失败测试**

断言 Compose 有独立 `worker-work-link-check`、投影队列不消费 URL Actor、默认 2×4；`.env.example` 包含全部新配置且移除旧 lease/recheck-hours。观测聚合返回 Run/Work 各状态数、P0/P1/P2/P3 活动数、最老 pending、barrier 数、租约过期数和维护游标延迟。

- [ ] **Step 2: 增加结构化事件**

Dispatcher/Actor/维护以 `extra={"event": ..., "project_id": ..., "subject_type": ..., "duration_ms": ...}` 记录认领、发送失败、执行完成、锁超时、补位延迟、barrier 等待和对账水位；不记录完整 token，只记录其短 hash。

- [ ] **Step 3: 更新 Compose 和连接预算**

投影与 link-check 使用独立服务和队列。README 明确每个投影进程常驻连接池不少于 4，并校验所有 API/Worker/Scheduler 副本的 `pool_size + max_overflow` 总和加运维保留不超过 PostgreSQL `max_connections`。

release checklist/告警规则固定为：P0/P1 最老 pending 15 分钟警告、30 分钟严重；Work Actor P95 连续 15 分钟超过 20 秒警告；5 分钟锁超时率超过 2% 警告；15 分钟有效租约过期率超过 5% 警告；8 槽占满且 backlog 增长 10 分钟容量告警；有 backlog 且空槽超过 5 秒严重；排除同项目 P0 barrier 窗口后，P1 可运行却低于 7 槽超过 30 秒警告；维护游标两天未推进严重。

- [ ] **Step 4: 运行部署契约**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scripts\test_release_observability.py backend\tests\test_deployment_contract.py backend\tests\test_config.py -k "work_tracking or citation or projection or link_check"
```

Expected: PASS；release checklist 能给出设计中的容量/积压告警输入。

- [ ] **Step 5: Review checkpoint**

确认生产 Worker 仍使用 Redis broker，测试仍使用 Stub broker；进程/线程数不宣称支持 Nacos 热更新。

---

### Task 12: PostgreSQL 并发、查询计划与单项目 300 件容量验收

**Files:**
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_postgres.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py`
- Modify: `backend/tests/test_migration_roundtrip.py`
- Create: `backend/scripts/benchmark_work_citation_projection.py`
- Create: `backend/tests/scripts/test_benchmark_work_citation_projection.py`

**Interfaces:**
- PostgreSQL tests gated only by `MIGRATION_TEST_DATABASE_URL`
- Benchmark outputs: completed counts at 900/1800 seconds, P50/P95/P99, max active, lock/SQL errors, duplicates, missing events, pool wait

- [ ] **Step 1: 实现 PostgreSQL fixture 和并发 Red 测试**

用隔离 schema/数据库运行：不同作品并行提交；同作品串行；Run 与 Work 冲突；暂存后 generation/source generation 变化；升序多作品锁无死锁；5 秒锁超时整体回滚；旧 barrier token 无权释放新 barrier。

- [ ] **Step 2: 实现查询计划契约**

对 30 天 Work SQL、单 Run SQL、Dispatcher 候选和首次 URL 候选执行 `EXPLAIN (FORMAT JSON)`；断言时间谓词存在并记录扫描/排序节点。只有 `EXPLAIN (ANALYZE, BUFFERS)` 的脱敏生产量级证据表明需要时，才在独立迁移追加复合索引，不能修改 0045 猜测索引。

- [ ] **Step 3: 扩展迁移 roundtrip**

在 opt-in 数据库验证 0044→0045→0044→0045，检查 WorkState/ProjectState、Run status check、TIMESTAMPTZ 和部分索引。不得对开发/生产数据库执行 downgrade。

- [ ] **Step 4: 写容量脚本安全测试并实现脚本**

脚本默认 dry-run seed 计划；只有 `--execute --confirm-isolated-db` 同时存在才写隔离库。场景固定 300 个不同作品、同一项目、30 天事实、一个正常同项目 P0、8 活动上限和独立 link-check 队列；故障注入作为单独场景，不放宽无故障 SLA。

- [ ] **Step 5: 运行非破坏性测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_performance_contract.py backend\tests\geo_monitoring\test_work_citation_projection_postgres.py backend\tests\scripts\test_benchmark_work_citation_projection.py backend\tests\test_migration_roundtrip.py
```

Expected: 普通契约 PASS；未配置隔离 PostgreSQL 时相关用例明确 SKIP。

- [ ] **Step 6: 执行获批容量验收**

仅在用户明确提供隔离测试库并授权后运行：

```powershell
backend\.venv\Scripts\python.exe backend\scripts\benchmark_work_citation_projection.py --execute --confirm-isolated-db --works 300 --backfill-days 30 --max-in-flight 8 --json-output .pytest-tmp\work-citation-capacity.json
```

Expected: 900 秒至少 285 completed；1800 秒 300 completed 且无终态失败；最大活动数 8；P95≤20 秒、P99≤60 秒；无死锁、重复 Event、遗漏 Event、假零或连接获取超时。

- [ ] **Step 7: Review checkpoint**

将真实 EXPLAIN、资源峰值和容量 JSON 作为发布证据；未运行时明确写“未验证”，不得推断达标。

---

### Task 13: Change-note、前端契约与运维文档

**Files:**
- Create: `docs/change-notes/work-citation-projection-concurrency-optimization.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/数据流转说明.md`
- Modify: `docs/geo-monitor/ER图.md`
- Modify: `README.md`
- Modify: `.env.example`

**Interfaces:**
- Documents retry API on both monitoring prefixes
- Documents projection/null/stale/partial and `coverage_*` semantics
- Documents 60 秒兜底、04:00 维护、两个队列 and no `geo_monitor_schedule` row

- [ ] **Step 1: 编写监测侧 change-note**

记录两张新表、RunState 变化、API 字段、retry 路由、配置替换、队列拆分、迁移、存量引导、发布/回滚、PostgreSQL 验证和前端影响；列明 30 天作品回看与 180 天 Run 补偿。

- [ ] **Step 2: 更新前端契约**

给出 `WorkProjectionRead` TypeScript 类型；页面必须区分 processing、stale、failed、failed_stale、completed，null 不显示为 0；`allow_partial=true` 时展示 `calculated_period` 和“不完整”标识。

- [ ] **Step 3: 更新生命周期、数据流和 ER**

文档化 Run passed→source generation→P0 barrier→Run Actor、作品导入→防抖→P1 Actor、alias/delete→更高代、每日维护→状态补建/定向对账。ER 增加 WorkState/ProjectState 及逻辑/物理关系，并写明统一锁序。

- [ ] **Step 4: 更新发布和回滚手册**

固定顺序：迁移且开关关闭→审计/引导→排空旧 Worker→一次切换统一锁协议→启动 2×4 投影和独立 link-check→先 P0 后 P1→300 件验收→开启新读取→P3 存量渐进。回滚保留新表，不默认 downgrade。

- [ ] **Step 5: 文档检查**

```powershell
rg -n "T[B]D|T[O]DO|待量[化]|待确[认]" docs\change-notes\work-citation-projection-concurrency-optimization.md docs\geo-monitor\作品引用追踪前端对接接口文档.md docs\geo-monitor\采集任务生命周期说明.md docs\geo-monitor\数据流转说明.md docs\geo-monitor\ER图.md README.md .env.example
git diff --check
```

Expected: 无占位符或行尾空白；不修改监测总 API/原型映射文档。

- [ ] **Step 6: Review checkpoint**

人工合并 `docs/geo-monitor/设计文档.md` 的用户改动；不得用本任务内容覆盖该未提交文件。

---

### Task 14: 完整验证、CodeGraph 同步与发布交接

**Files:**
- Verify: 本计划列出的全部代码、迁移、配置、测试和文档
- No new production behavior in this task

**Interfaces:**
- Produces: 可审查的测试、迁移、容量和发布证据

- [ ] **Step 1: 运行语法/格式和迁移检查**

```powershell
backend\.venv\Scripts\python.exe -m compileall -q backend\app backend\scripts
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: exit 0，Alembic 单 head，离线 SQL 可生成。

- [ ] **Step 2: 运行作品引用全专项**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_models.py backend\tests\geo_monitoring\test_work_citation_urls.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_projection_models.py backend\tests\geo_monitoring\test_work_citation_projection_state.py backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_citation_projection_dispatch.py backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\worker\test_work_citation_projection_actor.py backend\tests\scheduler\test_schedule_jobs.py backend\tests\scripts\test_work_citation_projection_backfill.py backend\tests\scripts\test_benchmark_work_citation_projection.py --basetemp .pytest-tmp
```

Expected: PASS；只有显式 PostgreSQL opt-in 用例可 SKIP。

- [ ] **Step 3: 运行受影响回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_fact_integrity.py backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\test_config.py backend\tests\test_nacos_config.py backend\tests\test_deployment_contract.py backend\tests\test_migration_baseline.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py backend\tests\scripts\test_release_observability.py --basetemp .pytest-tmp
```

Expected: PASS；隔离数据库未配置时 roundtrip/并发用例按 marker SKIP。

- [ ] **Step 4: 运行完整后端回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests --basetemp .pytest-tmp
```

Expected: PASS；失败必须先定位，不能通过放宽断言或跳过新增行为解决。

- [ ] **Step 5: 同步 CodeGraph（仅仓库存在 `.codegraph/` 时）**

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: 索引同步成功；当前仓库若仍无 `.codegraph/`，记录“按仓库规则跳过”，不得主动初始化。

- [ ] **Step 6: 最终范围和安全审计**

```powershell
git status --short
git diff --stat
git diff --check
rg -n "API_KEY|SECRET_KEY|PASSWORD|Bearer " backend\app backend\tests docs\change-notes\work-citation-projection-concurrency-optimization.md .env.example
```

Expected: 只有本计划授权文件；无真实凭证、乱码、无关重构或用户文件覆盖。

- [ ] **Step 7: 发布交接 checkpoint**

交接报告逐项列出实际执行命令、PASS/SKIP/未执行、迁移 head、300 件容量证据、残余风险和开关状态。未经用户明确授权，不提交、不推送、不执行生产迁移/回填。

---

## 任务依赖与推荐执行批次

```text
Task 1
  └─ Task 2
      ├─ Task 3
      └─ Task 4
          └─ Task 5
              ├─ Task 6
              ├─ Task 7
              └─ Task 8
                   ├─ Task 9
                   ├─ Task 10
                   └─ Task 11
                        └─ Task 12
                             └─ Task 13
                                  └─ Task 14
```

- 批次 A（Task 1～2）：只建立配置、数据结构和状态机，不切换生产行为。
- 批次 B（Task 3～5）：完成统一写协议、Dispatcher 和 Actor；必须整体评审，避免新旧锁协议混用。
- 批次 C（Task 6～8）：接入所有触发源、独立 URL 队列和维护调度。
- 批次 D（Task 9～11）：开放 API 状态语义、存量引导和部署可观测性，开关仍保持关闭。
- 批次 E（Task 12～14）：PostgreSQL/容量验收、文档和完整回归；证据通过后才能按发布顺序开启。

## 设计覆盖核对

| 设计要求 | 实施任务 |
| --- | --- |
| RunState 保持 Run 级；新增 WorkState/ProjectState | Task 1～2 |
| 30 天作品回看与 180 天 Run 补偿拆分 | Task 1、6、8、10 |
| SQL 半开区间、集合式写入、作品行锁 | Task 3 |
| 双租约、8 槽、7/1 配额、即时补位 | Task 2、4～5 |
| Scheduler barrier 排空后再投递 P0 | Task 4～5 |
| 首次 URL、防抖、04:00 周期复查、同域限制 | Task 6～8 |
| 每日增量对账、维护租约和 Nacos 热更新 | Task 8 |
| processing/stale/failed/真实零、覆盖和 partial | Task 9 |
| 存量 WorkState 引导与幂等回填 | Task 10 |
| 独立队列、2×4、连接预算和告警输入 | Task 11 |
| PostgreSQL 并发、EXPLAIN、300 件 SLA | Task 12 |
| change-note、前端契约、发布/回滚 | Task 13～14 |

本计划不把“2×4 线程足够”作为未经验证的事实。单 Run 超过 2000 件、同时多个高耗时 P0、真实数据执行计划、URL 站点限流和数据库连接/临时文件预算仍以 Task 12 的隔离 PostgreSQL 与容量证据为最终裁决。
