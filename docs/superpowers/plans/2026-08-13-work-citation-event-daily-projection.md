# 作品引用事件与日汇总投影实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将作品引用追踪从原始事实实时多表聚合迁移为“作品引用事件事实 + 按日/平台汇总”投影，支持补录后按原 Run 完成时间修正历史日桶、作品引用日趋势、精确证据查询和安全灰度切读。

**Architecture:** `geo_observation_citation` 继续作为唯一原始引用事实，投影服务按 `work_id + observation_id` 生成 `geo_work_citation_event`，再确定性重建 `work_id + stat_date + platform_code` 的 `geo_work_citation_daily`。`geo_work_citation_projection_state` 负责 Run 级发布水位、租约和重试；普通 Run 与补录后 Run 均只在分析完成且事实完整性通过后发布，新增作品或 URL 别名通过定向历史回算补齐既有 Run。

**Tech Stack:** Python 3.11、FastAPI、Pydantic v2、SQLAlchemy 2.0、Alembic、PostgreSQL、SQLite 测试、Dramatiq、APScheduler、pytest、openpyxl。

## Global Constraints

- 事实来源以当前代码、测试和已确认设计 `docs/superpowers/specs/2026-08-13-work-citation-event-daily-projection-design.md` 为准。
- 所有后端 Python、pytest 和 Alembic 命令必须显式使用 `backend\.venv\Scripts\python.exe` 或 `backend\.venv\Scripts\alembic.exe`。
- 采用 Red-Green TDD：每项业务行为先写失败测试，再做最小实现。
- `geo_observation_citation` 仍是唯一原始引用事实源，不新增采集流程，不使用 LLM 计算确定性指标。
- 引用事件唯一粒度为 `work_id + observation_id`；日汇总唯一粒度为 `work_id + stat_date + platform_code`。
- 三张新增表的所有时间戳列必须为 PostgreSQL `TIMESTAMPTZ`，ORM 必须使用 `DateTime(timezone=True)`；`stat_date` 必须为 `DATE`。
- 新增表禁止写入 naive datetime；既有 naive 存储时间必须通过 `from_store()` 明确解释后再写入 `TIMESTAMPTZ`。
- 业务归属时间必须来自冻结的 `MonitorRun.completed_at`；不得回退到 `Observation.collected_at`、补录时间或 Actor 当前时间。
- 补录 API 不直接重算；只有实际恢复、强制重分析并重新通过事实完整性门禁后，才按 `run_id` 重建投影。
- 日汇总必须由事件表重建，禁止直接对旧计数做 `+N/-N`。
- 所有项目级投影写入使用同一 PostgreSQL 事务级 advisory lock；SQLite 测试串行执行相同业务语义。
- 写投影与读投影使用独立开关，默认均为 `false`；回填、对账和容量验收前不得开启生产读取。
- 当前功能分支只新增监测侧 change-note，不直接修改监测总 API 文档和原型/API 映射。
- 不连接真实 Provider，不执行付费 smoke，不对任何远程数据库执行迁移或回填。
- 未经用户明确要求，不创建/切换分支，不提交、不推送、不创建 PR；每个任务以可审查 checkpoint 代替 commit。
- 开始实施前重新执行 `git branch --show-current`、`git status --short` 和 Alembic `heads`；若当前 head 不再是 `geo_monitoring_0042`，先调整新迁移的 revision/down_revision 和文件名，再写测试。

---

## 文件结构与职责

### 新建文件

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/services/work_citation_matching.py` | 作品别名与 Citation 的统一 SQL 精确匹配条件，避免实时查询与投影复制规则 |
| `backend/app/geo_monitoring/services/work_citation_projection.py` | Run/作品投影、项目锁、事件替换、日桶重建、状态认领和水位计算 |
| `backend/alembic/versions/20260813_0044-geo_monitoring_0043_work_citation_projection.py` | 创建事件、日汇总、投影状态三张表及索引 |
| `backend/tests/geo_monitoring/test_work_citation_projection_models.py` | ORM、约束、索引、TIMESTAMPTZ 与迁移契约 |
| `backend/tests/geo_monitoring/test_work_citation_projection_service.py` | 事件匹配、Run 替换、日桶、补录时间归属与作品回算 |
| `backend/tests/geo_monitoring/test_work_citation_projection_api.py` | 概览、列表、详情、证据、趋势和投影水位 API |
| `backend/tests/worker/test_work_citation_projection_actor.py` | Actor token、租约、幂等和失败恢复 |
| `backend/scripts/backfill_work_citation_projection.py` | dry-run/apply 历史投影构建与三层对账入口 |
| `backend/tests/scripts/test_work_citation_projection_backfill.py` | 回填脚本参数、安全、断点和对账测试 |
| `docs/change-notes/work-citation-event-daily-projection.md` | 监测侧接口、行为、配置、部署和测试增量 |

### 修改文件

| 文件 | 职责变化 |
| --- | --- |
| `backend/app/core/timezone.py` | 新增 aware UTC 时间生成与旧 naive 存储时间显式转换工具 |
| `backend/app/models/base.py` | 新增只供新投影表使用的 `TimestamptzBaseModel` |
| `backend/app/geo_monitoring/models.py` | 注册三张投影 ORM 模型 |
| `backend/app/geo_monitoring/services/work_citation_tracking.py` | 使用共享匹配条件，并在读开关开启时切换到投影查询 |
| `backend/app/geo_monitoring/services/work_link_checker.py` | 新增 redirect/canonical 后投递作品历史回算 |
| `backend/app/geo_monitoring/services/fact_integrity.py` | passed 时原子置 pending；审计失败时置 stale |
| `backend/app/geo_monitoring/services/collection_backfill.py` | 实际恢复后将旧作品引用投影标记 stale，不直接重算 |
| `backend/app/geo_monitoring/work_citation_schemas.py` | 增加趋势、投影水位和证据双时间字段 Schema |
| `backend/app/geo_monitoring/api/work_citation_tracking.py` | 新增日趋势接口 |
| `backend/app/geo_monitoring/services/work_citation_files.py` | 汇总/明细导出读取投影事件并使用业务归属时间 |
| `backend/app/worker/actors/work_tracking.py` | 增加 Run 投影、作品回算和作品清理 Actor |
| `backend/app/scheduler/jobs.py` | 增加投影补偿扫描和 dispatch lease |
| `backend/app/scheduler/main.py` | 注册投影补偿任务 |
| `backend/app/core/config.py` | 增加写/读开关、批次、租约、扫描、重试和回算范围配置 |
| `.env.example` | 增加投影配置示例和启用门禁说明 |
| `backend/tests/test_config.py` | 配置默认值、边界和 `.env.example` 同步 |
| `backend/tests/test_migration_baseline.py` | 登记新迁移，并为本迁移显式允许 TIMESTAMPTZ |
| `backend/tests/test_migrations.py` | 验证 0043 离线 DDL、索引和 downgrade |
| `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` | 现有接口兼容与实时/投影结果一致性回归 |
| `backend/tests/geo_monitoring/test_collection_backfill_api.py` | 补录 stale/pending/旧日期重建时序 |
| `backend/tests/scheduler/test_schedule_jobs.py` | 投影扫描、租约和发送失败释放 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | 趋势接口、业务时间、投影水位和最终一致性 |
| `docs/geo-monitor/采集任务生命周期说明.md` | 普通 Run 与补录 Run 的投影触发时序 |
| `docs/geo-monitor/设计文档.md` | 将实时确定性读取更新为可重建事件/日汇总读模型 |
| `docs/geo-monitor/数据流转说明.md` | 增加投影写入、补算和读取链 |
| `docs/geo-monitor/ER图.md` | 增加三张表及关系 |
| `README.md` | 增加迁移、回填、对账、开关和回滚顺序 |

---

### Task 1: TIMESTAMPTZ 基类、投影模型与 Alembic 结构

**Files:**
- Modify: `backend/app/core/timezone.py`
- Modify: `backend/app/models/base.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Create: `backend/alembic/versions/20260813_0044-geo_monitoring_0043_work_citation_projection.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_models.py`
- Modify: `backend/tests/test_migration_baseline.py`
- Modify: `backend/tests/test_migrations.py`
- Test: `backend/tests/test_timezone_store.py`

**Interfaces:**
- Produces: `now_utc() -> datetime`
- Produces: `store_to_utc(value: datetime) -> datetime`
- Produces: `TimestamptzBaseModel`
- Produces: `WorkCitationEvent`, `WorkCitationDaily`, `WorkCitationProjectionState`
- Produces tables: `geo_work_citation_event`, `geo_work_citation_daily`, `geo_work_citation_projection_state`

- [ ] **Step 1: 写时间工具和模型失败测试**

在 `test_timezone_store.py` 增加：

```python
def test_now_utc_returns_aware_utc_datetime():
    value = now_utc()
    assert value.tzinfo is not None
    assert value.utcoffset() == timedelta(0)


def test_store_to_utc_interprets_legacy_naive_as_shanghai():
    value = store_to_utc(datetime(2026, 8, 10, 18, 30))
    assert value.isoformat() == "2026-08-10T10:30:00+00:00"
```

在新模型测试中断言：三张表存在；所有 `DateTime` 列 `timezone is True`；`stat_date` 是 `Date`；唯一约束和设计中的索引齐全；`TimestamptzBaseModel` 继承的 `created_at/updated_at/deleted_at` 也是带时区列。

- [ ] **Step 2: 运行测试确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_timezone_store.py backend\tests\geo_monitoring\test_work_citation_projection_models.py
```

Expected: FAIL，提示 `now_utc`、`store_to_utc`、模型或表尚不存在。

- [ ] **Step 3: 实现 aware UTC 工具和专用抽象基类**

在 `timezone.py` 增加：

```python
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def store_to_utc(value: datetime) -> datetime:
    return from_store(value).astimezone(timezone.utc)
```

在 `base.py` 增加抽象 `TimestamptzBaseModel(BaseModel)`，只覆盖：

```python
created_at = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)
updated_at = mapped_column(
    DateTime(timezone=True), default=now_utc, onupdate=now_utc, nullable=False
)
deleted_at = mapped_column(DateTime(timezone=True), nullable=True)
```

旧模型继续继承 `BaseModel`，不得全库迁移既有时间列。

- [ ] **Step 4: 实现三张 ORM 表与约束**

三张模型继承 `TimestamptzBaseModel`。状态枚举固定为：

```text
pending / running / completed / stale / failed
```

事件唯一约束为 `uq_geo_work_citation_event_work_observation`；日表唯一约束为 `uq_geo_work_citation_daily_work_date_platform`；状态表 `run_id` 唯一。所有计数、版本和时间先后关系按设计添加 `CheckConstraint`。

- [ ] **Step 5: 写迁移失败测试**

在 `test_migration_baseline.py` 登记新文件和 revision，修改“禁止 TIMESTAMPTZ”测试：仅对历史迁移维持原断言，明确排除 `WORK_CITATION_PROJECTION_NAME`。在 `test_migrations.py` 断言：

```python
assert 'revision = "geo_monitoring_0043"' in migration
assert 'down_revision = "geo_monitoring_0042"' in migration
assert migration.count("sa.DateTime(timezone=True)") >= 12
assert 'sa.Column("stat_date", sa.Date(), nullable=False)' in migration
```

并验证 upgrade/downgrade 包含三张表及全部命名索引。

- [ ] **Step 6: 运行迁移测试确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_migration_baseline.py backend\tests\test_migrations.py
```

Expected: FAIL，提示 0043 迁移不存在。

- [ ] **Step 7: 实现 Alembic 0043**

新迁移的所有时间戳列显式使用：

```python
sa.DateTime(timezone=True)
```

`stat_date` 使用 `sa.Date()`。`created_at/updated_at` 使用 `server_default=sa.func.now()`；`deleted_at` 可空。upgrade 先建事件表、日表、状态表，再建索引；downgrade 反序删除表。不得修改既有 Run/Observation/Attempt 时间列。

- [ ] **Step 8: 验证模型和离线 SQL**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_timezone_store.py backend\tests\geo_monitoring\test_work_citation_projection_models.py backend\tests\test_migration_baseline.py backend\tests\test_migrations.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 测试 PASS；单 head 为 `geo_monitoring_0043`；离线 SQL 中三张表时间戳均为 `TIMESTAMP WITH TIME ZONE`，`stat_date` 为 `DATE`。

- [ ] **Step 9: Review checkpoint**

检查只包含时间工具、专用基类、三张模型、迁移和对应测试；不提交，等待任务级审查。

---

### Task 2: 统一匹配条件与 Run 级事件/日桶确定性重建

**Files:**
- Create: `backend/app/geo_monitoring/services/work_citation_matching.py`
- Create: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_service.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Produces: `build_citation_alias_match_condition(alias_version, alias_hash, alias_normalized_url)`
- Produces: `acquire_project_projection_lock(db: Session, project_id: int) -> None`
- Produces: `replace_run_projection(db: Session, run_id: int) -> int`
- Produces: `rebuild_daily_buckets(db: Session, keys: set[DailyBucketKey]) -> None`
- Produces dataclass: `DailyBucketKey(work_id: int, stat_date: date, platform_code: str)`
- Consumes: `WorkCitationEvent`, `WorkCitationDaily`, existing URL match columns and tenant helpers

- [ ] **Step 1: 写共享匹配规则 characterization 测试**

覆盖：新哈希三字段精确匹配；历史无哈希完整 URL 兜底；有 version 但无 hash 不走 legacy；submitted/redirect/canonical 均可命中。先将现有私有 `_citation_alias_match_condition` 的测试行为固定，再迁移到公共模块。

- [ ] **Step 2: 提取最小共享匹配模块**

将现有 SQL 条件原样迁入 `work_citation_matching.py`，公共函数名固定为 `build_citation_alias_match_condition`。实时查询和新投影同时调用它，删除旧私有副本，确保单一事实来源。

- [ ] **Step 3: 写 Run 投影失败测试**

构造一个项目、一个 passed Run、两个 Observation 和同一作品的 submitted/canonical 别名，断言：

```python
assert replace_run_projection(db, run.id) == 2
assert event_count == 2
assert matched_citation_count_for_first_event == 2
assert daily.citation_count == 2
assert daily.matched_citation_count == 3
assert daily.daily_citing_prompt_count == 1
```

同时覆盖：失败/无效 Observation、`is_citation=false`、非当前 fact schema、integrity 非 passed 不进入投影；缺少 `completed_at` 抛受控 `ProjectionBuildError("missing_run_completed_at")`。

- [ ] **Step 4: 运行服务测试确认 Red**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_service.py
```

Expected: FAIL，提示投影服务及接口不存在。

- [ ] **Step 5: 实现项目级事务锁**

PostgreSQL 执行：

```sql
SELECT pg_advisory_xact_lock(hashtextextended(:lock_name, 0))
```

其中 `lock_name = 'work-citation-project:' + str(project_id)`；非 PostgreSQL 直接返回。锁必须在事件删除前获取，并持续到调用方事务提交/回滚。

- [ ] **Step 6: 实现 Run 当前事实事件构建**

查询只限定一个 `run_id`，连接有效作品、有效别名、Citation、Observation 和 Run，按：

```text
work_id, observation_id, run_id, prompt_id, platform_code
```

分组，并使用 `COUNT(DISTINCT ObservationCitation.id)` 生成 `matched_citation_count`。`business_at=store_to_utc(run.completed_at)`；`source_collected_at=store_to_utc(observation.collected_at)`；`stat_date=business_at.astimezone(ZoneInfo(project.timezone)).date()`。

- [ ] **Step 7: 实现受影响桶批量重建**

先读取旧事件桶键，再删除该 Run 旧事件、插入新事件，合并新旧键。使用 SQLAlchemy `tuple_(work_id, stat_date, platform_code).in_(keys)` 一次聚合所有桶：

```text
COUNT(event.id)
SUM(matched_citation_count)
COUNT(DISTINCT prompt_id)
MIN(business_at)
MAX(business_at)
```

先删除键集合对应的日表行，再批量插入仍有事件的聚合结果；无事件旧桶自然被删除。整个替换和重建在一个事务内完成。

- [ ] **Step 8: 增加幂等、删除和回滚测试**

覆盖同一 Run 连续重建两次计数不变；Citation 删除后事件/日桶减少；Run 从两个日期桶变为一个时旧桶删除；插入日表故障时旧事件和旧日表整体回滚。

- [ ] **Step 9: 运行专项测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "hashless or alias or projection"
```

Expected: PASS，现有 URL 精确匹配语义无变化。

- [ ] **Step 10: Review checkpoint**

检查没有复制第二套 URL 规范化、没有按别名连接行重复计数、没有外部 HTTP 或长事务外调用。

---

### Task 3: Run 投影状态、Actor、Scheduler 补偿与配置

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/app/scheduler/main.py`
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Modify: `backend/tests/test_config.py`
- Create: `backend/tests/worker/test_work_citation_projection_actor.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`

**Interfaces:**
- Produces: `mark_run_projection_pending(db: Session, run: MonitorRun) -> WorkCitationProjectionState`
- Produces: `mark_run_projection_stale(db: Session, run_id: int) -> None`
- Produces: `claim_run_projection(db: Session, run_id: int, dispatch_token: str) -> bool`
- Produces: `execute_run_projection(run_id: int, dispatch_token: str) -> None`
- Produces Actor: `rebuild_run_work_citation_projection(run_id: int, dispatch_token: str)`
- Produces: `work_citation_projection_scan_callback(session_factory: sessionmaker) -> int`
- Produces: `register_work_citation_projection_job(scheduler, session_factory=None) -> None`

- [ ] **Step 1: 写配置失败测试**

固定默认值：

```text
WORK_CITATION_PROJECTION_ENABLED=false
WORK_CITATION_PROJECTION_READ_ENABLED=false
WORK_CITATION_PROJECTION_BATCH_SIZE=100
WORK_CITATION_PROJECTION_LEASE_SECONDS=900
WORK_CITATION_PROJECTION_SCAN_SECONDS=60
WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5
WORK_CITATION_PROJECTION_BACKFILL_DAYS=366
```

边界：batch `1..1000`、lease `60..3600`、scan `30..3600`、attempts `1..20`、backfill days `1..3660`。生产中 READ=true 但 ENABLED=false 必须 fail-fast。

- [ ] **Step 2: 实现配置并同步 `.env.example`**

在作品引用配置块增加上述字段；`.env.example` 注释明确写开关分离和“回填/对账前 READ 保持 false”。

- [ ] **Step 3: 写状态机和 Actor 失败测试**

覆盖：pending→running→completed；token 不匹配 no-op；completed 同版本/同 integrity 时间重复消息 no-op；租约过期可重认领；异常变 failed、attempt_count+1、error_code 脱敏；达到最大次数 Scheduler 不再自动投递。

- [ ] **Step 4: 实现状态服务和 Actor**

Actor 固定：

```python
@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def rebuild_run_work_citation_projection(run_id: int, dispatch_token: str) -> None:
    execute_run_projection(run_id, dispatch_token)
```

`execute_run_projection` 使用短事务认领，释放会话后进入独立重建事务；成功原子写 completed；失败使用新短事务写 failed。只记录稳定错误码，如 `missing_run_completed_at`、`run_not_publishable`、`projection_write_failed`。

- [ ] **Step 5: 写 Scheduler 失败测试**

覆盖按 `status/lease_until/id` 选择 pending、可重试 failed、过期 running；批次上限；为每行生成 token；发送失败释放本批尚未发送的 token/lease；开关关闭不注册任务。

- [ ] **Step 6: 实现补偿扫描**

Scheduler 使用 `TIMESTAMPTZ` 的 `now_utc()` 比较租约。扫描还需补建“满足发布门禁但没有状态行”的 Run，按 `completed_at,id` 分页插入 pending，避免启用写开关后遗漏历史 Run。

- [ ] **Step 7: 注册 Scheduler 并运行测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py backend\tests\worker\test_work_citation_projection_actor.py backend\tests\scheduler\test_schedule_jobs.py
```

Expected: PASS；关闭开关时无投影 Job，开启后 interval=60 秒。

- [ ] **Step 8: Review checkpoint**

检查可靠性依赖数据库状态和 Scheduler 补偿，不依赖一次性的 commit 后进程回调；Dramatiq 自动重试保持关闭。

---

### Task 4: 事实完整性发布与失败采集补录联动

**Files:**
- Modify: `backend/app/geo_monitoring/services/fact_integrity.py`
- Modify: `backend/app/geo_monitoring/services/collection_backfill.py`
- Modify: `backend/tests/worker/test_analysis_actor.py`
- Modify: `backend/tests/geo_monitoring/test_collection_backfill_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_service.py`

**Interfaces:**
- Consumes: `mark_run_projection_pending`, `mark_run_projection_stale`
- Preserves: `/runs/{run_id}/backfill-failed-collections` HTTP 契约
- Produces invariant: passed 与 pending 同事务提交；补录恢复与 stale 同事务提交

- [ ] **Step 1: 写完整性发布失败测试**

断言 `publish_run_after_integrity_check()` 在 report passed 时，同一事务内创建/更新 pending 状态，且保存 `source_integrity_checked_at=store_to_utc(run.fact_integrity_checked_at)`；report failed 不创建 pending。审计把 passed 改 failed 时，已有 completed 投影状态改 stale。

- [ ] **Step 2: 修改完整性发布事务**

仅当 `WORK_CITATION_PROJECTION_ENABLED=true` 时，在现有 `db.commit()` 前调用状态服务；开关关闭时保持现有完整性发布行为。不得在这里同步执行事件匹配或发送消息；Scheduler 负责投递。以后从关闭切换为开启时，由 Scheduler 补建“已 passed 但无状态”的历史 Run。

- [ ] **Step 3: 写补录时序失败测试**

覆盖：调用 API/queued/running 不改变投影；无 recovered attempt 不改变投影；实际 recovered 时在补录 completed 同事务把 completed 状态置 stale；强制分析完成并 integrity passed 后转 pending；重建后的 `business_at/stat_date` 来自原 Run 完成时间，`source_collected_at` 是补录落库时间。

- [ ] **Step 4: 实现补录 stale 标记**

在 `_finalize_collection_backfill()` 的 `requeue_needed` 分支、清完整性并置 analysis pending 的同一事务中调用 `mark_run_projection_stale()`。不得从补录 service 调用 `replace_run_projection()`。

- [ ] **Step 5: 运行时序专项测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\worker\test_analysis_actor.py -k integrity backend\tests\geo_monitoring\test_collection_backfill_api.py -k "projection or recovered or no_recovery" backend\tests\geo_monitoring\test_work_citation_projection_service.py -k backfill
```

Expected: PASS；补录日期没有新增业务日桶，原日期桶被修正。

- [ ] **Step 6: Review checkpoint**

逐项核对：原 Run `completed_at/finished_at` 未写；补录 API 不重算；旧分析消息不能提前发布新投影。

---

### Task 5: 新作品、URL 别名历史回算与删除清理

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_link_checker.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_service.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py`
- Modify: `backend/tests/worker/test_work_citation_projection_actor.py`

**Interfaces:**
- Produces: `replace_work_projection(db: Session, work_id: int, *, start_at: datetime) -> int`
- Produces: `purge_work_projection(db: Session, work_id: int) -> int`
- Produces Actor: `backfill_work_citation_projection(work_id: int)`
- Produces Actor: `purge_work_citation_projection(work_id: int)`
- Changes: `_add_alias_if_available(...) -> bool`

- [ ] **Step 1: 写作品历史回算失败测试**

新增作品前已有 passed Run 和匹配 Citation；新增作品后执行 Actor，应生成历史事件和日桶。范围起点固定为 `now_utc() - timedelta(days=WORK_CITATION_PROJECTION_BACKFILL_DAYS)`；Run 的筛选使用业务完成时间。

- [ ] **Step 2: 实现作品定向替换**

获取项目锁后，读取该作品范围内旧桶，删除范围内旧事件，按作品全部有效别名和可发布 Run 重建，再批量重建受影响桶。范围外历史事件保持不变。

- [ ] **Step 3: 在作品创建后投递回算**

`create_works()` 保持作品事务先提交。提交成功且投影写开关开启时，对每个 created work 发送 `backfill_work_citation_projection.send(work.id)`；发送失败只记录日志，不回滚已创建作品。运维可通过 Task 9 的回填脚本补偿。

- [ ] **Step 4: 写别名后发现失败测试并实现**

将 `_add_alias_if_available` 改为返回是否新建。`execute_work_link_check()` 收集是否新增 redirect/canonical，在数据库提交成功后投递一次作品回算；同 URL 幂等、并发唯一冲突或跨站 URL 不投递。

- [ ] **Step 5: 写删除清理失败测试并实现**

作品软删除提交后投递 purge Actor。`purge_work_projection` 获取项目锁，物理删除该作品全部事件，重建/删除旧桶；API 立即通过作品软删除条件隐藏数据，即使异步清理尚未完成也不得展示。

- [ ] **Step 6: 运行专项测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_service.py -k work backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "create or delete" backend\tests\geo_monitoring\test_work_link_checker.py -k alias backend\tests\worker\test_work_citation_projection_actor.py -k work
```

Expected: PASS；重复 Actor、重复别名和删除重试均幂等。

- [ ] **Step 7: Review checkpoint**

确认历史回算只扫描目标作品，未重新扫描其他作品；所有写任务共用项目锁。

---

### Task 6: 投影查询层与概览/列表/详情灰度切读

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Produces: `get_projection_scope(db, project_id, *, start_at, end_at) -> dict`
- Produces: `load_projected_work_analytics(...) -> dict[int, dict]`
- Produces: `get_projected_summary(...) -> dict`
- Adds response fields: `projection_status`, `projection_version`, `projection_updated_at`, `calculated_through`, `has_stale_projection`

- [ ] **Step 1: 写实时与投影等价失败测试**

使用现有作品引用 seed，先调用旧实时实现保存期望值，再构建投影并开启 `WORK_CITATION_PROJECTION_READ_ENABLED=true`，断言 summary、works、detail 中以下字段完全一致：

```text
citation_count
cited_work_count
citing_prompt_count
first_cited_at
last_cited_at
platforms
citing_prompts_preview
remaining_prompt_count
source_performance
```

- [ ] **Step 2: 实现投影范围元数据**

只评估本次查询业务时间范围内的可发布 Run，项目状态规则固定为：存在 stale/failed→`stale`；否则存在 pending/running→`pending`；全部当前版本状态 completed→`completed`；无状态→`empty`。`projection_updated_at` 取范围内 completed state 最大 `processed_at`；`calculated_through` 仅计算连续完成水位，遇到更早的 unresolved eligible Run 时停止，禁止把最大完成时间误称为完整水位。

- [ ] **Step 3: 实现概览投影读取**

先将现有 `_resolve_period()` 返回的存储时区 naive 边界通过 `store_to_utc()` 转为 aware UTC，再与 `TIMESTAMPTZ business_at` 比较。自然日对齐范围使用日表求和；任意小时边界使用事件表精确计算整个范围。`citing_prompt_count` 始终从事件表 `COUNT(DISTINCT prompt_id)`；`cited_work_count` 使用事件/日表范围内 `COUNT(DISTINCT work_id)`；信源排行连接当前有效作品并按当前 `normalized_domain` 聚合。`eligible_run_count/eligible_observation_count` 保持原始事实读取。

- [ ] **Step 4: 实现作品页批量统计和首次引用排序**

按当前页 work IDs 一次查询日表/事件表，禁止按作品逐行查询。首次引用排序通过按 work_id 预聚合 `MIN(business_at)` 的子查询完成；未引用作品保持 nulls last。

- [ ] **Step 5: 接入读开关**

公共服务入口按 `WORK_CITATION_PROJECTION_READ_ENABLED` 二选一读取，单个响应不得混合实时计数和投影计数。关闭时完整保留旧实现，作为灰度回滚路径。

- [ ] **Step 6: 运行 API 对等测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "summary or works or detail or projection"
```

Expected: PASS；开关关闭不改变旧响应，开启后数值完全一致并增加投影水位字段。

- [ ] **Step 7: Review checkpoint**

检查不存在按日 `daily_citing_prompt_count` 直接相加得到跨日/跨平台 Prompt 数的实现。

---

### Task 7: 引用证据、业务时间语义与导出切读

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Adds citation fields: `monitoring_at: str`, `source_collected_at: str | None`, `is_late_arrival: bool`
- Preserves compatibility field: `collected_at` continues to represent Observation actual arrival time
- Changes filtering/sorting: citation evidence and export use event `business_at`

- [ ] **Step 1: 写补录证据时间失败测试**

构造 Run 8 月 10 日完成、Observation 8 月 13 日补录的事件；以 8 月 10 日范围查询应命中，以 8 月 13 日范围查询不应命中。响应断言：

```json
{
  "monitoring_at": "2026-08-10T18:30:00+08:00",
  "source_collected_at": "2026-08-13T10:00:00+08:00",
  "is_late_arrival": true
}
```

- [ ] **Step 2: 实现事件表分页**

先按 `work_id + business_at + platform_code` 从事件表分页并取得 Observation IDs，再仅针对当前页批量回查 Prompt、平台、匹配 Citation 和品牌。Citation 详情仍使用共享 URL 匹配条件，保留 `matched_alias_type`。

- [ ] **Step 3: 保持双时间字段语义**

`monitoring_at` 由 aware `business_at` 输出；`source_collected_at` 由事件保存值输出；兼容 `collected_at=source_collected_at`。`is_late_arrival` 只比较绝对时间，不用日期字符串比较。

- [ ] **Step 4: 改造导出**

作品汇总从日表读取；明细从事件表批量读取后回查 Citation/Brand。导出“引用时间”列改为监测业务时间，并新增“数据到达时间”“是否晚到”列；作品数和事件数上限保持不变。

- [ ] **Step 5: 运行证据和导出测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_api.py -k "citation or late" backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "citation or export"
```

Expected: PASS；一条事件可返回多条 matched citations，但 `total/citation_count` 仍按事件计数。

- [ ] **Step 6: Review checkpoint**

核对页面筛选、证据排序和导出均使用 business_at；collected_at 只作为事实到达审计字段。

---

### Task 8: 每作品按日引用趋势 API

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Produces: `get_work_citation_trend(db, project_id, work_id, *, start_at, end_at, platform_codes) -> dict`
- Produces route: `GET /projects/{project_id}/citation-tracking/works/{work_id}/trend`
- Produces response: `WorkCitationTrendResponse`

- [ ] **Step 1: 写 OpenAPI 和趋势失败测试**

覆盖两个监测前缀均出现新路由、生成域旧前缀不出现；默认近 7 天；最大 366 天；时间必须成对且带时区；项目/租户/作品不可见返回现有隐藏语义。

- [ ] **Step 2: 写趋势口径失败测试**

覆盖单平台、多平台、跨日同 Prompt、零值日期补齐。多平台场景必须从事件表按 `stat_date` 重新 `COUNT(DISTINCT prompt_id)`，断言同一 Prompt 在两个平台命中时 `citing_prompt_count=1` 而不是 2。

- [ ] **Step 3: 实现 Schema 和服务**

响应包含：work_id、period、timezone、projection、items。items 按日期升序，字段固定为 `date/citation_count/citing_prompt_count/matched_citation_count`。查询日表获得可加指标，事件表获得按日精确 Prompt 去重，应用层用项目时区日期序列补零。

- [ ] **Step 4: 实现路由并验证时间输出**

路由参数复用 `start_at/end_at/platform_codes`，不增加未实施的粒度枚举。所有时间戳输出带 offset，date 输出 `YYYY-MM-DD`。

- [ ] **Step 5: 运行趋势专项**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_api.py -k trend backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k openapi
```

Expected: PASS；零值日期齐全，跨平台 Prompt 不重复。

- [ ] **Step 6: Review checkpoint**

检查趋势查询不回连原始 Citation 大表，仅日表和事件表参与计数。

---

### Task 9: 历史回填、dry-run 对账与安全启用工具

**Files:**
- Create: `backend/scripts/backfill_work_citation_projection.py`
- Create: `backend/tests/scripts/test_work_citation_projection_backfill.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py`
- Modify: `README.md`

**Interfaces:**
- Produces CLI: `backend\.venv\Scripts\python.exe backend\scripts\backfill_work_citation_projection.py`
- Modes: default dry-run, `--apply`
- Filters: `--project-id`, `--run-id`, `--start-at`, `--end-at`, `--batch-size`
- Produces summary keys: `eligible_runs`, `projected_runs`, `raw_events`, `stored_events`, `daily_rows`, `event_mismatches`, `daily_mismatches`, `remaining_runs`

- [ ] **Step 1: 写 CLI 安全失败测试**

默认不得写数据库；`--apply` 才写；start/end 必须同时提供且带时区；`--run-id` 与范围组合拒绝；batch size `1..1000`；输出不得包含 DATABASE_URL、token 或回答原文。

- [ ] **Step 2: 写断点和对账失败测试**

两批 Run 首批成功、第二批失败后再次 `--apply` 应跳过已完成同版本 Run并继续；dry-run 比较原始事实实时匹配、事件表和日表，返回不一致计数但不修复。

- [ ] **Step 3: 实现分批回填**

按 `project_id, completed_at, id` 稳定排序，每批调用现有 Run 投影接口并独立提交。默认范围为最近 `WORK_CITATION_PROJECTION_BACKFILL_DAYS`，显式 `--start-at/--end-at` 可覆盖；不得在单事务处理全部历史。

- [ ] **Step 4: 实现三层对账**

按项目/Run 计算：原始 URL 匹配事件数、事件表数量和事件聚合后的日表数量/指标。对账仅输出 ID、计数和稳定错误码，不打印 URL、quoted_text、品牌文本或原回答。

- [ ] **Step 5: 运行脚本测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scripts\test_work_citation_projection_backfill.py
```

Expected: PASS；默认 dry-run 零写入，重复 apply 幂等。

- [ ] **Step 6: 在 README 记录执行顺序**

写清：迁移→写开关→dry-run→apply→再次 dry-run `remaining_runs=0` 且 mismatch=0→容量验收→读开关。所有命令注明使用当前 `DATABASE_URL`，生产需备份和审批。

- [ ] **Step 7: Review checkpoint**

确认脚本没有默认 apply、没有全库无限范围长事务、没有敏感数据输出。

---

### Task 10: 查询计划、容量契约与并发回归

**Files:**
- Create: `backend/tests/geo_monitoring/test_work_citation_projection_performance_contract.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_service.py`
- Modify: `backend/tests/worker/test_work_citation_projection_actor.py`
- Modify: `backend/tests/test_migration_roundtrip.py`

**Interfaces:**
- Verifies indexes and bounded SQL count
- Verifies PostgreSQL advisory lock serialization
- Verifies migration upgrade/downgrade/re-upgrade on opt-in migration DB

- [ ] **Step 1: 写 SQL 次数契约测试**

对 10 和 50 条作品页分别统计 SQL 次数，断言查询数不随作品数线性增长；证据分页只对当前页 Observation 回查 Citation/Brand；趋势不访问 `geo_observation_citation`。

- [ ] **Step 2: 写 PostgreSQL 查询计划契约**

在可选 PostgreSQL 测试数据库执行 7/30/90/366 天代表性 SQL 的 `EXPLAIN (FORMAT JSON)`，断言事件/日表访问使用设计索引，不出现针对整个 `geo_observation_citation` 的无条件 Seq Scan。没有配置 `MIGRATION_TEST_DATABASE_URL` 时明确 skip，不连接其他数据库。

- [ ] **Step 3: 写并发锁回归**

两个 PostgreSQL 会话同时重建同一项目时第二个事务等待，第一个提交后继续；不同项目不互相阻塞。SQLite 测试验证重复调用最终一致，不模拟 PostgreSQL 锁行为。

- [ ] **Step 4: 扩展迁移 roundtrip**

在 opt-in migration DB 验证 0042→0043→0042→0043，检查 TIMESTAMPTZ、DATE、唯一约束和索引恢复。禁止对开发或生产数据库运行 downgrade。

- [ ] **Step 5: 运行非集成性能契约**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_performance_contract.py backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\worker\test_work_citation_projection_actor.py
```

Expected: PASS；PostgreSQL-only 用例在未配置隔离数据库时 SKIP。

- [ ] **Step 6: Review checkpoint**

记录真实 `EXPLAIN (ANALYZE, BUFFERS)` 和 P95/P99 压测属于部署验收，不在普通单元测试中连接远程环境。

---

### Task 11: 文档、change-note 与前端契约同步

**Files:**
- Create: `docs/change-notes/work-citation-event-daily-projection.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/设计文档.md`
- Modify: `docs/geo-monitor/数据流转说明.md`
- Modify: `docs/geo-monitor/ER图.md`
- Modify: `README.md`
- Modify: `.env.example`

**Interfaces:**
- Documents 10th API operation: `/works/{work_id}/trend`
- Documents projection watermarks and dual time semantics
- Documents deployment and rollback gates

- [ ] **Step 1: 写监测侧 change-note**

必须包含：新接口与字段、旧接口时间语义变化、三张表、TIMESTAMPTZ、补录触发时序、最终一致性、配置、迁移、回填、对账、性能验证、前端刷新策略和旧实时读回滚开关。

- [ ] **Step 2: 更新前端对接文档**

增加趋势请求/响应 TypeScript 类型；解释 `monitoring_at`、`source_collected_at`、`collected_at`；页面使用 projection status 展示“数据正在补录更新”；日期趋势按项目时区补零。

- [ ] **Step 3: 更新生命周期与设计/数据流/ER**

普通 Run：integrity passed→pending→Actor→event→daily；补录 Run：recovered→stale→force analysis→integrity passed→replace；作品/别名：提交→定向回算。ER 明确 event 指向 work/observation/run，daily 指向 work，state 指向 run。

- [ ] **Step 4: 更新 README 和环境示例**

保持开关默认关闭，列出生产启用和回滚顺序；应用回滚不默认 downgrade，不删除投影表。

- [ ] **Step 5: 执行文档专项检查**

Run:

```powershell
rg -n "TBD|TODO|DateTime\||TIMESTAMP WITHOUT TIME ZONE" docs\change-notes\work-citation-event-daily-projection.md docs\geo-monitor docs\superpowers\specs\2026-08-13-work-citation-event-daily-projection-design.md
git diff --check
```

Expected: 无占位内容；设计中的禁止性 `TIMESTAMP WITHOUT TIME ZONE` 说明可以出现，但三张新增表不得被描述为无时区类型；diff check 无错误。

- [ ] **Step 6: Review checkpoint**

检查未直接修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`；由集成分支依据 change-note 同步。

---

### Task 12: 完整验证、CodeGraph 同步与发布交接

**Files:**
- Verify all files above
- No new production behavior in this task

**Interfaces:**
- Produces verified implementation and release checklist

- [ ] **Step 1: 运行 Ruff/语法检查**

先读取项目实际 Ruff 配置，再对本次候选 Python 文件执行仓库现有 Ruff 命令；如仓库未配置 Ruff 命令，至少运行：

```powershell
backend\.venv\Scripts\python.exe -m compileall -q backend\app backend\scripts
```

Expected: exit 0。

- [ ] **Step 2: 运行作品引用全专项**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_models.py backend\tests\geo_monitoring\test_work_citation_urls.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_projection_models.py backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_projection_performance_contract.py backend\tests\worker\test_work_citation_projection_actor.py backend\tests\scheduler\test_schedule_jobs.py backend\tests\scripts\test_work_citation_projection_backfill.py --basetemp .pytest-tmp
```

Expected: PASS；仅显式的 PostgreSQL opt-in 用例 SKIP。

- [ ] **Step 3: 运行补录、分析、迁移和配置回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_backfill_api.py backend\tests\worker\test_analysis_actor.py backend\tests\test_config.py backend\tests\test_migration_baseline.py backend\tests\test_migrations.py backend\tests\test_timestamp_migration.py --basetemp .pytest-tmp
```

Expected: PASS。

- [ ] **Step 4: 运行监测域回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

Expected: PASS；如存在仓库既有 skip，记录实际数量与原因。

- [ ] **Step 5: 验证迁移链**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 单 head；三张投影表时间戳为 `TIMESTAMP WITH TIME ZONE`；不连接数据库。

- [ ] **Step 6: 同步 CodeGraph**

当前工作树开始时没有本地 `.codegraph/`，但全局索引来自其他工作树，不能用于最终同步。如果实施时当前工作树存在本地 `.codegraph/`，运行：

```powershell
codegraph status
codegraph sync
codegraph status
```

如果仍无本地索引，跳过并在交接中注明，不主动初始化。

- [ ] **Step 7: 最终差异审计**

Run:

```powershell
git status --short
git diff --check
git diff --stat
```

检查无无关改动、乱码、真实凭证、远程数据库地址、测试生成文件或临时回填输出。

- [ ] **Step 8: 发布交接**

交接内容必须包含：已执行测试及实际结果、未执行的 PostgreSQL/生产压测、迁移 head、回填 dry-run/apply 命令、写/读开关顺序、补录 stale 语义、回滚仅关闭 READ 的优先策略、不得默认 downgrade 数据库。未经用户明确要求，不提交或推送。

---

## 实施完成定义

- 三张投影表和全部时间戳类型满足设计，`stat_date` 保持 DATE。
- 普通 Run、重分析 Run、补录 Run 均使用统一完整性发布入口。
- Run 重建、作品回算、别名回算和删除清理均幂等且由项目锁串行化。
- 补录事实计入原 Run 完成日期，证据同时保留事实到达时间。
- 概览、列表、详情、证据、趋势和导出在读开关开启时不再执行原始大表全链路实时聚合。
- 跨日、跨平台 Prompt 数保持精确。
- 默认 dry-run 的回填/对账工具可断点续跑且不泄露敏感数据。
- 写/读开关默认关闭，迁移、回填、对账、容量验收和回滚说明完整。
- 专项、补录、迁移、配置和监测域回归通过；所有未执行验证被明确报告。
