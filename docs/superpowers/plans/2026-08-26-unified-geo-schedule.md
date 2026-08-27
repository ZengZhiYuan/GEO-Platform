# 统一定时任务调度表改造 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `geo_monitor_schedule` / `geo_monitor_schedule_execution_log` 安全演进为统一的 `geo_schedule` / `geo_schedule_execution_log`，让除 bootstrap 外的业务与维护周期任务全部由数据库表控，同时保持项目调度 API、`monitor_frequency` 和 MonitorRun 触发契约兼容。

**Architecture:** 采用 expand → Release A 兼容逻辑切换 → contract 约束与物理改名 → 稳定观察后清理的四段式实施。公共调度层拆成规范化视图、Trigger/指纹、任务注册表、计划时刻交接、执行租约、同步 bootstrap 和轻量 Handler；Scheduler 只做短数据库操作或投递领域 Actor，所有重任务继续在 Dramatiq Worker 中执行。

**Tech Stack:** Python 3.11, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, APScheduler 3.11.3, Dramatiq, PostgreSQL, SQLite pytest fixtures, Docker Compose, Nacos/Settings。

**Spec:** `docs/superpowers/specs/2026-08-25-unified-geo-schedule-design.md`

## Global Constraints

- 唯一代码固定注册的周期 Job 是 `system:sync_geo_schedules`；最终 `main.py` 不得导入任何业务领域或包含领域 Job ID。
- Job ID 固定为 `geo_schedule:{schedule_id}`；Cron 与 Interval 的幂等槽位只使用 `EVENT_JOB_SUBMITTED` 给出的真实 `scheduled_run_time`，不得按回调时间反推。
- `fire_once` 与 `ignore` 均使用 `coalesce=true`、`max_instances=1`；`ignore` 的 `misfire_grace_time=1`，`fire_once` 沿用固定 3,600 秒 grace。
- `SubmittedRunTimeRegistry` 的 rendezvous 上限固定 2 秒；条目 TTL 为 `misfire_deadline + max(2 × SCHEDULER_POLL_SECONDS, 60s)`；`MISSED` 必须精确清除时刻，`MAX_INSTANCES` 只记指标，不创建执行日志。
- bootstrap 节拍继续由 `SCHEDULER_POLL_SECONDS` 控制，默认 30 秒且修改后重启 Scheduler 生效；表内 Trigger 不覆盖 bootstrap 节拍。
- `started` 租约由 `SCHEDULE_EXECUTION_LEASE_SECONDS` 控制，默认 60 秒、允许 10～600 秒；Handler 目标耗时小于 30 秒，Broker 超时必须小于租约，首期不实现续租。
- 过期 `started` 只条件更新为 `failed(dispatch_outcome_unknown)`；不重放 Handler、不递增 `attempt_count`、不补跑历史槽位，迟到回调不得覆盖该终态。
- `monitor_run` 仅对 `broker_dispatch_failed`、`handler_pre_dispatch_failed` 或已关联 MonitorRun 的终态 `failed` 开放同槽位重试，窗口固定到 `planned_fire_time + 3,600s`；`dispatch_outcome_unknown` 永不自动重试。
- 执行日志 `success` 对 Actor 类任务只表示 Broker 已接收；Actor 与 Executor 按列分权，Actor 只回填 `subject_*`，Executor 不覆盖 `subject_*`。
- 数据库只保存受控 `task_type` 和经过 Pydantic `extra="forbid"` 校验的非敏感 payload；不得保存 Python 路径、密钥、Authorization、Cookie、Prompt/回答正文或完整异常栈。
- 项目 API 只能管理 `scope_type=project AND managed_by=project AND task_type=monitor_run` 的行；平台任务 ID 在 GET/PUT/DELETE/enable/disable/trigger 六类路径一律返回 404。
- `geo_schedule` 是触发时间与启停的唯一事实来源；Settings/Nacos 只保留 bootstrap、租约、批次、能力开关、超时、速率与费用参数。
- Scheduler 线程不得执行 LLM、外部 HTTP、事实巡检、批量清理、作品引用扫描/维护或 MonitorRun 创建；这些工作必须投递到 `collection`、`analysis`、`work_tracking`、既有 GEO Generate/报告队列或新 `maintenance` 队列。
- `SCHEDULE_EXECUTION_LOG_RETENTION_DAYS` 默认 90 且必须大于 0；清理只删 `success/skipped/failed`，按 `(finished_at, id)` 复合 keyset 分批处理，绝不删除 `started`。
- 自动化测试只使用 SQLite、Stub broker、mock HTTP 和 Fake LLM；不运行真实平台、真实 LLM 或可能付费的 smoke；不修改无关前端页面。
- Release A 必须保持旧 API INSERT、双读/双写、旧物理表名和应用回滚能力；Release B 只在维护窗口完成最终约束和物理改名，失败时可反向改名并重新部署 Release A。
- 历史 Alembic revision、历史切片断言和已归档文档中的旧表名保持历史事实；只更新 head/roundtrip、当前模型、空库 SQL 和活文档。

---

## File Structure and Responsibilities

### 公共调度层

| 文件 | 动作 | 单一职责 |
| --- | --- | --- |
| `backend/app/models/schedule.py` | Create | `GeoSchedule`、`GeoScheduleExecutionLog` ORM；Release A 暂映射旧物理表并保留兼容列，Release B 切换最终表名，清理期删除旧列映射 |
| `backend/app/scheduler/schedule_view.py` | Create, cleanup 时删除 | `LegacyCompatibleScheduleView` 与旧列到通用字段的唯一规范化 fallback |
| `backend/app/scheduler/trigger.py` | Create | Cron/Interval 校验与构建、provisional/authoritative `next_run_at`、canonical JSON SHA-256 指纹、misfire 参数 |
| `backend/app/scheduler/task_registry.py` | Create | `ScheduleTaskContext`、`ScheduleExecutionResult`、`TaskDefinition`、payload/敏感键校验与受控 Handler 注册 |
| `backend/app/scheduler/dispatch.py` | Create | Broker 投递异常保守分类：明确本地拒绝与投递结果未知 |
| `backend/app/scheduler/observability.py` | Create | 线程安全的调度计数/仪表/延迟快照与结构化日志；不引入新的指标服务依赖 |
| `backend/app/scheduler/submitted_run_times.py` | Create | APScheduler SUBMITTED/MISSED/MAX_INSTANCES/EXECUTED/ERROR 事件监听、Condition rendezvous、TTL 清理与指标 |
| `backend/app/scheduler/execution_store.py` | Create | 幂等执行日志、租约、失败槽位重试、条件终态写、过期 `started` 收敛和批量日志清理 |
| `backend/app/scheduler/executor.py` | Create | `execute_schedule(schedule_id, registered_fingerprint)` 编排、配置代际校验、Handler 调用和错误隔离 |
| `backend/app/scheduler/bootstrap.py` | Create | 表到 APScheduler Job 的增删重排、启动同步、`next_run_at/sync_error_*` 差异写和过期租约恢复 |
| `backend/app/scheduler/platform_schedules.py` | Create | 九个平台 schedule spec 与旧 Settings 映射；加上项目 `monitor_run` 后形成十个首批 task type，不执行任务 |
| `backend/app/scheduler/migrate_legacy_schedule_settings.py` | Create | 幂等初始化/覆盖旧配置/legacy rollback 的运维 CLI |
| `backend/app/scheduler/handlers/{monitoring,geo_generate,reports,maintenance}.py` | Create | 领域薄适配器；只做有限只读预检、能力开关判断和 Actor 投递 |
| `backend/app/scheduler/main.py` | Modify | 只保留进程生命周期、监听器、bootstrap 注册、启动前同步、信号与退出 |
| `backend/app/scheduler/jobs.py` | Delete after cutover | 旧同步和静态领域 Job 集合；可复用领域逻辑迁出后删除 |

### 领域、部署与数据层

| 文件 | 动作 | 单一职责 |
| --- | --- | --- |
| `backend/app/geo_monitoring/services/schedules.py` | Modify | 项目调度 CRUD/频次协调、项目只读预检、MonitorRun Actor 执行与手工触发兼容；移除公共执行器与错过时刻推算 |
| `backend/app/geo_monitoring/{models.py,schemas.py}` | Modify | 移出旧 ORM、保留对外 `project_id/run_id/blocking_run_id` 映射与显式更新白名单 |
| `backend/app/geo_monitoring/repositories/projects.py` | Modify | 项目删除只软删项目 `monitor_run` 调度，不影响平台行 |
| `backend/app/geo_monitoring/services/project_overview.py` | Modify | 删除检查只统计项目调度 |
| `backend/app/geo_monitoring/services/work_link_checker.py` | Modify | 接收从旧 `jobs.py` 迁出的链接扫描/周期复查领域逻辑 |
| `backend/app/geo_monitoring/services/work_citation_projection_maintenance.py` | Modify | 显式接收真实计划时刻和调度时区，删除 `WORK_CITATION_MAINTENANCE_ENABLED/HOUR/MINUTE/TIMEZONE` 二次门禁 |
| `backend/app/worker/actors/work_link_check.py` | Modify | 链接检查消息显式携带维护时区，不再从即将删除的旧 Settings 推算下次边界 |
| `backend/app/worker/actors/schedule_tasks.py` | Create | `collection`、`analysis`、`work_tracking`、`maintenance` 队列的表控领域 Actor 入口 |
| `backend/app/core/config.py`, `.env.example`, `backend/tests/test_nacos_config.py` | Modify | 增加租约/日志保留配置，废弃迁入表内的调度键和热更新重排 |
| `docker-compose.yml`, `README.md` | Modify | 导入新增 Actor 模块并启动专用 `maintenance` 队列消费者 |
| `backend/alembic/versions/20260826_0052-geo_monitoring_0052_expand_unified_schedule.py` | Create | Release A expand、旧数据回填、新索引、兼容 defaults 和安全 downgrade 拒绝 |
| `backend/alembic/versions/20260826_0053-geo_monitoring_0053_contract_schedule_constraints.py` | Create | 最终回填、NOT NULL/检查约束、新索引验证、旧索引/领域外键移除 |
| `backend/alembic/versions/20260826_0054-geo_monitoring_0054_rename_unified_schedule_tables.py` | Create | 独立物理改名及可逆的反向改名 |
| `backend/alembic/versions/20260826_0055-geo_monitoring_0055_drop_legacy_schedule_columns.py` | Create | 稳定观察后的 `project_id/run_id/blocking_run_id` 兼容列清理，数据保护式 downgrade |
| `scripts/init_geo_monitoring.sql` | Modify | 最终 head 的新表、列、约束和索引空库结构 |

### 新增测试文件

| 文件 | 覆盖范围 |
| --- | --- |
| `backend/tests/scheduler/test_schedule_expand_model.py` | Release A ORM、expand 列、旧写入 fallback/双写 |
| `backend/tests/scheduler/test_schedule_trigger.py` | Cron/Interval、anchor、指纹、next_run_at、misfire |
| `backend/tests/scheduler/test_task_registry.py` | task type/scope/trigger/payload/敏感键白名单 |
| `backend/tests/scheduler/test_submitted_run_times.py` | 事件交接、先回调后事件、MISSED、TTL、MAX_INSTANCES |
| `backend/tests/scheduler/test_execution_store.py` | 幂等、租约、重试白名单、列所有权、过期恢复与清理 |
| `backend/tests/scheduler/test_schedule_executor.py` | 配置代际 fail closed、Handler 结果、Broker 错误分类、作用域错误 |
| `backend/tests/scheduler/test_schedule_bootstrap.py` | 同步增删重排、启动前 pending Job、差异写、单行隔离 |
| `backend/tests/scheduler/test_schedule_handlers.py` | 十个 Handler 的队列投递、开关组合、monitor 预检 |
| `backend/tests/scheduler/test_platform_schedule_migration.py` | 平台行初始化、旧配置继承、幂等、脱敏和 rollback |
| `backend/tests/worker/test_schedule_tasks_actor.py` | MonitorRun 回填、事实巡检、两类清理、作品引用真实边界与领域幂等 |

---

## Release Gates

1. **Gate A0 — expand 可滚动：** `geo_monitor_schedule*` 旧物理表仍在；旧列集合 INSERT 成功；新应用可双读/双写；平台行尚未初始化。
2. **Gate A1 — 逻辑切换：** 旧 Scheduler 完全停止；平台 CLI 创建并验证十类表控行；新 Scheduler 只含 bootstrap 与 `geo_schedule:*` Job；静态 Job 同窗口下线。
3. **Gate A2 — Release A 观察：** 至少覆盖一个 60 秒、一个 900 秒和一个每日任务；验证 Worker 消费、日志、指纹、`next_run_at`、`sync_error_*` 和旧应用回滚演练。
4. **Gate B1 — contract：** 停止 API/Scheduler/相关 Worker 写入，最终回填为零遗漏后才建立约束并改名；读写 smoke 后恢复流量。
5. **Gate B2 — cleanup：** Release B 稳定观察完成并保留备份/PITR 后，才删除旧兼容列和 `LegacyCompatibleScheduleView`。

计划中的时间测试统一在对应测试文件定义以下 helper，所有 `utc(...)` 调用都使用这一完整年月日签名：

```python
def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
```

---

### Task 1: Release A expand 迁移与公共 ORM 归位

**Files:**
- Create: `backend/alembic/versions/20260826_0052-geo_monitoring_0052_expand_unified_schedule.py`
- Create: `backend/app/models/schedule.py`
- Modify: `backend/app/models/__init__.py`
- Modify: `backend/app/geo_monitoring/models.py:555-663`
- Modify: `backend/alembic/env.py:8-16`
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/test_migration_roundtrip.py`
- Create: `backend/tests/scheduler/test_schedule_expand_model.py`

**Interfaces:**
- Consumes: 当前 Alembic 单一 head `geo_monitoring_0050`，旧物理表 `geo_monitor_schedule` / `geo_monitor_schedule_execution_log`。
- Produces: Release A `GeoSchedule`、`GeoScheduleExecutionLog`；新列可空且保留 `project_id/run_id/blocking_run_id`；`revision="geo_monitoring_0052"`。

- [ ] **Step 1: 写 expand 结构失败测试**

```python
def test_release_a_schedule_model_maps_old_table_with_generic_columns():
    assert GeoSchedule.__tablename__ == "geo_monitor_schedule"
    assert GeoScheduleExecutionLog.__tablename__ == "geo_monitor_schedule_execution_log"
    assert {
        "code", "task_class", "task_type", "scope_type", "scope_id",
        "managed_by", "trigger_type", "interval_seconds", "anchor_at",
        "task_payload", "sync_error_code", "sync_error_message", "sync_error_at",
    } <= set(GeoSchedule.__table__.columns.keys())
    assert {
        "schedule_code", "task_class", "task_type", "trigger_type",
        "scope_type", "scope_id", "subject_type", "subject_id",
        "blocking_subject_type", "blocking_subject_id", "attempt_count",
        "lease_expires_at",
    } <= set(GeoScheduleExecutionLog.__table__.columns.keys())
```

在 `test_migrations.py` 增加源码断言：0052 的 `down_revision` 是 0050；旧 `project_id/cron_expr/timezone` 被放宽；五个分类字段带临时 server default；`task_payload` 最终默认 `{}`；执行日志含 `finished_at`、租约和多态快照字段。历史 0004/0018 revision 断言继续使用旧表名。

- [ ] **Step 2: 运行测试并确认因 0052 与公共模型不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_expand_model.py backend\tests\test_migrations.py`

Expected: FAIL，错误包含 `ModuleNotFoundError: app.models.schedule` 或 0052 文件不存在。

- [ ] **Step 3: 创建 Release A 公共 ORM**

在 `backend/app/models/schedule.py` 定义两类。Release A 的关键映射固定为：

```python
JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")

class GeoSchedule(BaseModel):
    __tablename__ = "geo_monitor_schedule"
    project_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    task_class: Mapped[str | None] = mapped_column(String(20), nullable=True)
    task_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scope_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    scope_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    managed_by: Mapped[str | None] = mapped_column(String(20), nullable=True)
    trigger_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cron_expr: Mapped[str | None] = mapped_column(String(100), nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    anchor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    task_payload: Mapped[dict] = mapped_column(JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    misfire_policy: Mapped[str] = mapped_column(String(20), default="fire_once", server_default="fire_once", nullable=False)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sync_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sync_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sync_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
```

`GeoScheduleExecutionLog` 保留当前全部列并加入规范要求的快照、多态引用、`attempt_count default/server_default=1` 与 `lease_expires_at`。暂不建立最终跨字段检查约束；新增通用索引，旧索引仍保留。`geo_monitoring.models` 在 Release A 只做兼容 re-export：

```python
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog

MonitorSchedule = GeoSchedule
MonitorScheduleExecutionLog = GeoScheduleExecutionLog
```

- [ ] **Step 4: 实现 0052 expand 与幂等回填**

0052 必须按以下顺序执行：增加新列 → 放宽两表 `project_id`、schedule 的 `cron_expr/timezone` → 删除旧 timezone default → 回填 schedule → 回填 execution log → 创建新索引。回填表达式固定为：

```sql
UPDATE geo_monitor_schedule
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    managed_by = COALESCE(managed_by, 'project'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    task_payload = COALESCE(task_payload, '{}'::jsonb)
WHERE project_id IS NOT NULL;

UPDATE geo_monitor_schedule_execution_log
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    subject_type = CASE WHEN run_id IS NOT NULL THEN 'monitor_run' ELSE subject_type END,
    subject_id = COALESCE(subject_id, CAST(run_id AS varchar)),
    blocking_subject_type = CASE WHEN blocking_run_id IS NOT NULL THEN 'monitor_run' ELSE blocking_subject_type END,
    blocking_subject_id = COALESCE(blocking_subject_id, CAST(blocking_run_id AS varchar)),
    attempt_count = COALESCE(attempt_count, 1)
WHERE project_id IS NOT NULL;
```

SQLite migration 路径使用 `batch_alter_table`；PostgreSQL 部分索引使用规范中的精确谓词。downgrade 在检测到平台/全局/Interval 数据时 `raise RuntimeError`，只有纯项目监测数据才允许移除 0052 新列并恢复旧非空约束。

- [ ] **Step 5: 验证旧列 INSERT、回填与模型注册**

在 PostgreSQL roundtrip 测试中用 0050 的旧列集合 INSERT schedule 和 execution log，升级 0052 后断言 `scope_id=project_id`、`task_type=monitor_run`、ID/日志关联不变；另插入 `project_id=NULL` 的全局 Cron/Interval 行确认 schema 允许。运行：

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_expand_model.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py`

Expected: unit PASS；PostgreSQL 不可用时 integration 用例按既有 fixture SKIP，不得伪报通过。

- [ ] **Step 6: Commit**

```bash
git add backend/app/models/schedule.py backend/app/models/__init__.py backend/app/geo_monitoring/models.py backend/alembic/env.py backend/alembic/versions/20260826_0052-geo_monitoring_0052_expand_unified_schedule.py backend/tests/scheduler/test_schedule_expand_model.py backend/tests/test_migrations.py backend/tests/test_migration_roundtrip.py
git commit -m "feat: expand unified schedule schema"
```

### Task 2: Release A 规范化视图、Trigger 与配置指纹

**Files:**
- Create: `backend/app/scheduler/schedule_view.py`
- Create: `backend/app/scheduler/trigger.py`
- Create: `backend/tests/scheduler/test_schedule_trigger.py`
- Modify: `backend/app/geo_monitoring/services/schedules.py:36-76, 105-121, 427-479`

**Interfaces:**
- Consumes: Release A `GeoSchedule`，其通用分类列可能为空且旧 `project_id` 仍可写。
- Produces: `normalize_schedule(row) -> LegacyCompatibleScheduleView`；`build_schedule_trigger(view)`；`compute_next_run_at(view, now)`；`compute_config_fingerprint(view)`；`build_misfire_options(policy)`。

- [ ] **Step 1: 写规范化与 Trigger 失败测试**

```python
def test_legacy_project_row_normalizes_once():
    row = SimpleNamespace(
        id=41, project_id=7, code=None, name="daily", task_class=None,
        task_type=None, scope_type=None, scope_id=None, managed_by=None,
        trigger_type=None, cron_expr="0 9 * * *", interval_seconds=None,
        timezone="Asia/Shanghai", anchor_at=None, task_payload={},
        enabled=True, misfire_policy="fire_once",
    )
    view = normalize_schedule(row)
    assert (view.task_class, view.task_type, view.scope_type, view.scope_id) == (
        "business", "monitor_run", "project", 7
    )

def test_interval_uses_anchor_and_has_no_timezone():
    view = interval_view(anchor_at=datetime(2026, 8, 26, tzinfo=timezone.utc), seconds=60)
    trigger = build_schedule_trigger(view)
    assert trigger.start_date == view.anchor_at
    assert trigger.interval.total_seconds() == 60

def test_runtime_fields_do_not_change_fingerprint():
    before = compute_config_fingerprint(cron_view(next_run_at=None))
    after = compute_config_fingerprint(cron_view(next_run_at=utc(2026, 8, 27)))
    assert before == after
```

再覆盖 payload 递归键排序、UTC ISO-8601、任一静态字段变化改变 SHA-256、Cron/Interval 互斥校验、Interval 改周期默认重置 anchor/显式保留相位、`ignore` 仍 `coalesce=True`。

- [ ] **Step 2: 运行并确认缺少模块而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_trigger.py`

Expected: FAIL，错误包含 `app.scheduler.schedule_view` 或 `app.scheduler.trigger` 不存在。

- [ ] **Step 3: 实现唯一 Release A fallback**

```python
@dataclass(frozen=True, slots=True)
class LegacyCompatibleScheduleView:
    id: int
    code: str | None
    name: str
    task_class: str
    task_type: str
    scope_type: str
    scope_id: int | None
    managed_by: str
    trigger_type: str
    cron_expr: str | None
    interval_seconds: int | None
    timezone: str | None
    anchor_at: datetime | None
    task_payload: Mapping[str, object]
    enabled: bool
    misfire_policy: str

def normalize_schedule(row: GeoSchedule) -> LegacyCompatibleScheduleView:
    project_row = row.code is None and (row.scope_type in {None, "project"})
    scope_id = row.scope_id if row.scope_id is not None else row.project_id if project_row else None
    return LegacyCompatibleScheduleView(
        id=row.id,
        code=row.code,
        name=row.name,
        task_class=row.task_class or "business",
        task_type=row.task_type or "monitor_run",
        scope_type=row.scope_type or "project",
        scope_id=scope_id,
        managed_by=row.managed_by or "project",
        trigger_type=row.trigger_type or "cron",
        cron_expr=row.cron_expr,
        interval_seconds=row.interval_seconds,
        timezone=row.timezone,
        anchor_at=row.anchor_at,
        task_payload=MappingProxyType(dict(row.task_payload or {})),
        enabled=bool(row.enabled),
        misfire_policy=row.misfire_policy,
    )
```

平台行（`code` 非空或 `managed_by=platform`）禁止从 `project_id` 推导 scope。同步器、执行器和平台 CLI 后续都只能消费该视图，不得各自写 fallback。

- [ ] **Step 4: 实现 Trigger、指纹和 next_run_at 纯函数**

```python
FINGERPRINT_FIELDS = (
    "task_class", "task_type", "scope_type", "scope_id", "managed_by",
    "trigger_type", "cron_expr", "interval_seconds", "timezone", "anchor_at",
    "task_payload", "enabled", "misfire_policy",
)

def build_misfire_options(policy: str) -> dict[str, int | bool]:
    if policy == "ignore":
        return {"coalesce": True, "max_instances": 1, "misfire_grace_time": 1}
    if policy == "fire_once":
        return {"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600}
    raise InvalidScheduleConfig("invalid_misfire_policy")

def build_schedule_trigger(view: LegacyCompatibleScheduleView):
    if view.trigger_type == "cron":
        if not view.cron_expr or not view.timezone or view.interval_seconds is not None or view.anchor_at is not None:
            raise InvalidScheduleConfig("invalid_cron_trigger")
        return CronTrigger.from_crontab(view.cron_expr, timezone=ZoneInfo(view.timezone))
    if view.trigger_type == "interval":
        if not view.interval_seconds or view.interval_seconds <= 0 or view.anchor_at is None or view.cron_expr is not None or view.timezone is not None:
            raise InvalidScheduleConfig("invalid_interval_trigger")
        return IntervalTrigger(seconds=view.interval_seconds, start_date=as_utc(view.anchor_at), timezone=timezone.utc)
    raise InvalidScheduleConfig("invalid_trigger_type")
```

canonical JSON 使用 `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`；datetime 统一 `as_utc(value).isoformat()`；`hashlib.sha256(encoded).hexdigest()`。`compute_next_run_at` 使用同一个 Trigger 的 `get_next_fire_time(None, as_utc(now))`，绝不读 pending Job 的 `next_run_time`。

- [ ] **Step 5: 项目写 Service 改用同一 next_run_at 纯函数**

`create_schedule`、`reconcile_project_schedules`、`update_schedule`、`set_schedule_enabled` 组装项目规范化 view 后调用 `compute_next_run_at`；更新 interval 的内部平台 service 默认 `anchor_at=effective_at`，仅 `preserve_anchor=True` 时保留旧 anchor。暂时保留旧 `compute_next_fire_time` 兼容 wrapper，Task 16 删除。

- [ ] **Step 6: 运行专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_trigger.py backend\tests\scheduler\test_schedules_service.py`

Expected: PASS。

```bash
git add backend/app/scheduler/schedule_view.py backend/app/scheduler/trigger.py backend/app/geo_monitoring/services/schedules.py backend/tests/scheduler/test_schedule_trigger.py
git commit -m "feat: add unified schedule triggers and fingerprints"
```

### Task 3: 受控任务注册表与 Broker 投递分类

**Files:**
- Create: `backend/app/scheduler/task_registry.py`
- Create: `backend/app/scheduler/dispatch.py`
- Create: `backend/tests/scheduler/test_task_registry.py`

**Interfaces:**
- Consumes: `LegacyCompatibleScheduleView`、Pydantic v2、Dramatiq Actor。
- Produces: `ScheduleTaskContext`、`ScheduleExecutionResult`、`TaskDefinition`、`TaskRegistry.resolve_and_validate(view)`、`dispatch_actor_message(actor, *args, **kwargs)`。

- [ ] **Step 1: 写注册表与敏感 payload 失败测试**

```python
def test_registry_rejects_unknown_task_type():
    registry = TaskRegistry()
    with pytest.raises(UnknownTaskType):
        registry.resolve_and_validate(global_cron_view(task_type="os.system"))

def test_payload_rejects_extra_and_recursive_sensitive_keys():
    registry = registry_with_empty_task()
    with pytest.raises(InvalidTaskPayload):
        registry.resolve_and_validate(global_cron_view(task_payload={"nested": {"api_key": "x"}}))

def test_definition_restricts_scope_and_trigger():
    registry = registry_with_interval_global_task()
    with pytest.raises(InvalidTaskDefinitionUse):
        registry.resolve_and_validate(project_cron_view(task_type="interval_global"))
```

增加重复 `task_type` 注册失败、`extra="forbid"`、空 payload 成功、payload 被转换为不可变已验证模型的断言。

- [ ] **Step 2: 运行并确认注册表不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_task_registry.py`

Expected: FAIL，错误包含 `ModuleNotFoundError: app.scheduler.task_registry`。

- [ ] **Step 3: 定义稳定类型和 Handler 协议**

```python
class ScheduleTaskHandler(Protocol):
    def __call__(
        self,
        context: "ScheduleTaskContext",
        *,
        session_factory: sessionmaker,
    ) -> "ScheduleExecutionResult":
        raise NotImplementedError

@dataclass(frozen=True, slots=True)
class ScheduleTaskContext:
    schedule_id: int
    execution_log_id: int
    schedule_code: str | None
    task_type: str
    scope_type: str
    scope_id: int | None
    planned_fire_time: datetime
    schedule_timezone: str | None
    payload: BaseModel

@dataclass(frozen=True, slots=True)
class ScheduleExecutionResult:
    status: Literal["success", "skipped"]
    subject_type: str | None = None
    subject_id: str | None = None
    skip_reason: str | None = None
    blocking_subject_type: str | None = None
    blocking_subject_id: str | None = None
    details: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))

class EmptyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
```

`TaskDefinition` 字段固定为 `task_type`、`allowed_scopes`、`allowed_trigger_types`、`payload_model`、`execute`、`retry_failed_slot`、`failed_slot_retry_window_seconds`、`retryable_error_codes`。集合转为 `frozenset`，注册表重复键直接拒绝。

- [ ] **Step 4: 实现递归敏感键与限长审计**

敏感键规范化为小写并去除 `-`/`_` 后拒绝：`password`、`token`、`secret`、`apikey`、`authorization`、`cookie`。`sanitize_schedule_details` 仅保留标量/标量数组，递归深度最多 4，序列化后最多 2,000 字符；异常消息最多 500 字符并清除控制字符。

- [ ] **Step 5: 实现保守 Broker 分类**

```python
class BrokerDispatchRejected(RuntimeError):
    pass

class BrokerDispatchOutcomeUnknown(RuntimeError):
    pass

def dispatch_actor_message(actor, *args, **kwargs):
    try:
        return actor.send(*args, **kwargs)
    except (ActorNotFound, QueueNotFound) as exc:
        raise BrokerDispatchRejected("broker rejected actor or queue") from exc
    except (BrokerConnectionError, TimeoutError, ConnectionError, OSError) as exc:
        raise BrokerDispatchOutcomeUnknown("broker delivery outcome is unknown") from exc
    except Exception as exc:
        raise BrokerDispatchOutcomeUnknown("broker delivery outcome is unknown") from exc
```

Handler 在调用此函数前发生的 payload/作用域/领域预检异常属于 `handler_pre_dispatch_failed`；只有 `BrokerDispatchRejected` 映射 `broker_dispatch_failed`，其余发送阶段异常统一映射 `dispatch_outcome_unknown`。

- [ ] **Step 6: 运行专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_task_registry.py`

Expected: PASS。

```bash
git add backend/app/scheduler/task_registry.py backend/app/scheduler/dispatch.py backend/tests/scheduler/test_task_registry.py
git commit -m "feat: add controlled schedule task registry"
```

### Task 4: APScheduler 真实计划时刻交接

**Files:**
- Create: `backend/app/scheduler/submitted_run_times.py`
- Create: `backend/app/scheduler/observability.py`
- Create: `backend/tests/scheduler/test_submitted_run_times.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py:87-96`

**Interfaces:**
- Consumes: APScheduler 3.11.3 `JobSubmissionEvent` / `JobExecutionEvent`。
- Produces: `SubmittedRunTimeRegistry.record_submitted`、`discard_missed`、`claim_latest_valid`、`complete`、`purge_expired`；`ScheduleTelemetry`；`install_scheduled_run_time_listeners(scheduler, registry, telemetry)`。

- [ ] **Step 1: 写事件顺序与 fail-closed 失败测试**

```python
def test_callback_waits_for_submitted_event_and_claims_original_time():
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    result: list[datetime | None] = []
    thread = Thread(target=lambda: result.append(
        registry.claim_latest_valid("geo_schedule:7", callback_started_at=utc(2026, 8, 26, 0, 1), wait_seconds=2.0)
    ))
    thread.start()
    registry.record_submitted("geo_schedule:7", utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 1, 0))
    thread.join(timeout=2.5)
    assert result == [utc(2026, 8, 26, 0, 0)]

def test_missed_removes_exact_submitted_slot():
    registry = registry_with_slots(
        "geo_schedule:7",
        [utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 0, 1)],
    )
    registry.discard_missed("geo_schedule:7", utc(2026, 8, 26, 0, 0))
    assert registry.claim_latest_valid(
        "geo_schedule:7", utc(2026, 8, 26, 0, 1), wait_seconds=0
    ) == utc(2026, 8, 26, 0, 1)

def test_max_instances_does_not_add_registry_or_execution_log(metric_spy):
    listener = build_listener(registry=SubmittedRunTimeRegistry(30), metrics=metric_spy)
    listener(max_instances_event("geo_schedule:9", utc(2026, 8, 26, 0, 0)))
    assert metric_spy.max_instances_total == 1
    assert listener.registry.size == 0

def test_telemetry_snapshot_uses_stable_non_sensitive_labels():
    telemetry = ScheduleTelemetry()
    telemetry.increment("schedule_max_instances_total", task_type="monitor_run")
    telemetry.observe("schedule_dispatch_delay_seconds", 1.25, task_type="monitor_run")
    snapshot = telemetry.snapshot()
    assert snapshot["counters"]["schedule_max_instances_total|task_type=monitor_run"] == 1
    assert "token" not in json.dumps(snapshot).lower()
```

再覆盖：非 `geo_schedule:` Job 被忽略；过 `misfire_deadline+100ms` 的条目先清；2 秒超时返回 `None`；TTL 清理；EXECUTED/ERROR 幂等清理；SUBMITTED 在 grace 内携带原时刻即使回调晚一个 Interval 周期也不变。

- [ ] **Step 2: 运行并确认模块不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_submitted_run_times.py`

Expected: FAIL，错误包含 `ModuleNotFoundError: app.scheduler.submitted_run_times`。

- [ ] **Step 3: 实现 Condition Registry**

```python
@dataclass(frozen=True, slots=True)
class SubmittedSlot:
    scheduled_run_time: datetime
    misfire_deadline: datetime

class SubmittedRunTimeRegistry:
    def __init__(self, poll_seconds: int):
        self._condition = Condition(RLock())
        self._slots: dict[str, dict[datetime, SubmittedSlot]] = {}
        self._poll_seconds = poll_seconds

    def record_submitted(self, job_id: str, scheduled_run_time: datetime, misfire_deadline: datetime) -> None:
        slot = SubmittedSlot(as_utc(scheduled_run_time), as_utc(misfire_deadline))
        with self._condition:
            self._slots.setdefault(job_id, {})[slot.scheduled_run_time] = slot
            self._condition.notify_all()

    def discard_missed(self, job_id: str, scheduled_run_time: datetime) -> bool:
        with self._condition:
            removed = self._slots.get(job_id, {}).pop(as_utc(scheduled_run_time), None)
            return removed is not None
```

`claim_latest_valid` 使用 `time.monotonic()` 控制固定等待，不用墙钟；每次唤醒先删除 deadline+100ms 早于 `callback_started_at` 的条目，再取最大 `scheduled_run_time`；未取到则在剩余时限上 wait。TTL 以 `misfire_deadline + max(2*poll_seconds, 60)` 计算。

- [ ] **Step 4: 安装四类事件监听器**

SUBMITTED 从 Job 的 `misfire_grace_time` 计算 deadline；MISSED 按 exact time 清除并增 `schedule_misfire_total`；MAX_INSTANCES 只增 `schedule_max_instances_total{task_type}`；EXECUTED/ERROR 调用 `complete(job_id, scheduled_run_time)`。监听器异常只记脱敏结构化日志，不抛回 Scheduler 线程。

```python
scheduler.add_listener(
    listener,
    EVENT_JOB_SUBMITTED
    | EVENT_JOB_MISSED
    | EVENT_JOB_MAX_INSTANCES
    | EVENT_JOB_EXECUTED
    | EVENT_JOB_ERROR,
)
```

保持 APScheduler 默认 10 线程 executor；最坏 10 个回调各等待 2 秒，事件监听器仍运行在 Scheduler 线程，不依赖这些等待线程。

`ScheduleTelemetry` 用 `Lock + Counter + dict` 保存 counter/gauge 以及 `count/sum/max` 延迟摘要；只允许标签 `task_type`、`status`、`skip_reason`、`error_code`，标签值通过 TaskRegistry 稳定词汇表校验。每次 increment/observe 同时输出一条限长结构化日志，bootstrap 每轮输出 snapshot，因此无需引入 Prometheus 依赖也能让容量拒绝、misfire、Registry 清理和交接延迟在现有日志系统中可见。

- [ ] **Step 5: 修正现有 misfire characterization 并运行**

将旧 `ignore coalesce is False` 断言改为 `True`，并保留 `misfire_grace_time == 1`。

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_submitted_run_times.py backend\tests\scheduler\test_schedule_jobs.py -k "misfire or submitted or max_instances"`

Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add backend/app/scheduler/submitted_run_times.py backend/app/scheduler/observability.py backend/tests/scheduler/test_submitted_run_times.py backend/tests/scheduler/test_schedule_jobs.py
git commit -m "feat: hand off apscheduler scheduled run times"
```

### Task 5: 执行日志幂等、租约与清理存储层

**Files:**
- Create: `backend/app/scheduler/execution_store.py`
- Create: `backend/tests/scheduler/test_execution_store.py`
- Modify: `backend/app/core/config.py:503-507`
- Modify: `backend/tests/test_config.py`

**Interfaces:**
- Consumes: `GeoSchedule`、`GeoScheduleExecutionLog`、`TaskDefinition`、数据库唯一 `idempotency_key`。
- Produces: `acquire_execution(...) -> AcquireExecutionResult`；`finish_execution(...) -> bool`；`backfill_subject(...) -> bool`；`recover_stale_schedule_executions(...) -> int`；`purge_finished_schedule_execution_logs(...) -> int`。

- [ ] **Step 1: 写租约与重试状态机失败测试**

```python
def test_active_started_slot_is_not_reacquired(db, project_schedule):
    first = acquire_execution(db, project_schedule, planned=utc(2026, 8, 26, 0, 0), definition=monitor_definition(), now=utc(2026, 8, 26, 0, 0), lease_seconds=60)
    second = acquire_execution(db, project_schedule, planned=utc(2026, 8, 26, 0, 0), definition=monitor_definition(), now=utc(2026, 8, 26, 0, 0, 30), lease_seconds=60)
    assert first.acquired is True
    assert second.acquired is False
    assert second.execution_log_id == first.execution_log_id

def test_expired_started_becomes_unknown_without_retry(db, project_schedule, handler_spy):
    acquired = acquire_execution(db, project_schedule, planned=utc(2026, 8, 26, 0, 0), definition=monitor_definition(), now=utc(2026, 8, 26, 0, 0), lease_seconds=60)
    recovered = recover_stale_schedule_executions(db, now=utc(2026, 8, 26, 0, 1, 1), batch_size=100)
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert (recovered, log.status, log.error_code, log.attempt_count) == (1, "failed", "dispatch_outcome_unknown", 1)
    assert handler_spy.calls == 0

def test_monitor_explicit_failure_retries_inside_3600_seconds(db, project_schedule):
    failed = failed_slot(project_schedule, "broker_dispatch_failed", attempt_count=1, planned=utc(2026, 8, 26, 0, 0))
    result = acquire_execution(db, project_schedule, planned=utc(2026, 8, 26, 0, 0), definition=monitor_definition(), now=utc(2026, 8, 26, 0, 59), lease_seconds=60)
    assert result.acquired is True
    assert result.attempt_count == 2
```

再覆盖：unknown 不重试、默认任务失败不重试、窗口外不重试、success/skipped 去重、非失败 MonitorRun 阻止重试、失败 Run 允许重试、Executor/Actor 两种提交顺序列不互相覆盖。

- [ ] **Step 2: 写日志清理失败测试**

```python
def test_purge_uses_finished_at_id_keyset_and_never_deletes_started(db):
    seed_execution_logs(db, terminal_older=3, terminal_newer=1, started_older=1)
    deleted = purge_finished_schedule_execution_logs(db, cutoff=utc(2026, 5, 1), batch_size=2)
    assert deleted == 3
    assert count_status(db, "started") == 1
```

PostgreSQL integration 增加 `EXPLAIN`，断言计划包含 `ix_geo_schedule_execution_log_finished`；项目分页计划包含 `ix_geo_schedule_execution_log_project_scope_planned`。

- [ ] **Step 3: 运行并确认存储层不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_execution_store.py backend\tests\test_config.py`

Expected: FAIL，错误包含 `app.scheduler.execution_store` 不存在，且租约/保留期配置尚未定义。

- [ ] **Step 4: 增加精确 Settings 约束**

```python
SCHEDULE_EXECUTION_LEASE_SECONDS: int = Field(default=60, ge=10, le=600)
SCHEDULE_EXECUTION_LOG_RETENTION_DAYS: int = Field(default=90, gt=0)
SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE: int = Field(default=1000, ge=1, le=10000)
```

`runtime_summary()["scheduler"]` 只输出数值，不输出 payload 或执行日志正文。

- [ ] **Step 5: 实现原子取得与条件终态写**

`AcquireExecutionResult` 固定字段：`acquired`、`execution_log_id`、`attempt_count`、`existing_status`、`reason`。新日志快照 schedule 的 `code/task_class/task_type/trigger_type/scope_*`，租约为 `now + lease_seconds`。唯一冲突后重新查询；过期 started 原子更新 unknown 并退出；重试条件同时校验 task 定义、错误白名单、窗口和 `attempt_count`。

终态 SQL 的所有权条件固定为：

```python
update(GeoScheduleExecutionLog).where(
    GeoScheduleExecutionLog.id == execution_log_id,
    GeoScheduleExecutionLog.status == "started",
    GeoScheduleExecutionLog.attempt_count == owned_attempt,
).values(
    status=status,
    finished_at=now,
    skip_reason=skip_reason,
    error_code=error_code,
    error_message=sanitized_message,
    details_json=sanitized_details,
)
```

影响行数为 0 时返回 `False`，调用方记录 `execution_lease_lost`；该 UPDATE 不包含 `subject_type/subject_id`。`backfill_subject` 只更新 `subject_*`，不包含状态、结束时间或错误列。

- [ ] **Step 6: 实现复合 keyset 清理**

每批按 `finished_at,id` 选 ID，物理删除后提交并推进 cursor；谓词严格为 `status IN ('success','skipped','failed') AND finished_at < cutoff`，不使用 `status != 'started'`。

- [ ] **Step 7: 运行专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_execution_store.py backend\tests\test_config.py`

Expected: PASS。

```bash
git add backend/app/scheduler/execution_store.py backend/app/core/config.py backend/tests/scheduler/test_execution_store.py backend/tests/test_config.py
git commit -m "feat: add schedule execution leases and retention"
```

### Task 6: 通用 Executor 与稳定结果词汇表

**Files:**
- Create: `backend/app/scheduler/executor.py`
- Create: `backend/tests/scheduler/test_schedule_executor.py`
- Modify: `backend/app/scheduler/task_registry.py`
- Modify: `backend/app/scheduler/execution_store.py`
- Modify: `backend/app/scheduler/observability.py`

**Interfaces:**
- Consumes: `SubmittedRunTimeRegistry`、`TaskRegistry`、`LegacyCompatibleScheduleView`、execution store。
- Produces: `execute_schedule(schedule_id, registered_fingerprint, *, session_factory, submitted_run_times, task_registry, lease_seconds, telemetry) -> None`；稳定 `SKIP_REASONS` / `ERROR_CODES`；每个终态、跳过、错误、租约丢失和计划延迟指标。

- [ ] **Step 1: 写 Executor 配置代际与错误分类失败测试**

```python
def test_config_changed_before_fire_is_skipped_without_handler(
    session_factory, registry, handler_spy, schedule
):
    registry.record_submitted(
        job_id_for(schedule.id),
        utc(2026, 8, 26, 0, 0),
        utc(2026, 8, 26, 1, 0),
    )
    execute_schedule(
        schedule.id,
        "stale-fingerprint",
        session_factory=session_factory,
        submitted_run_times=registry,
        task_registry=registry_with_handler(handler_spy),
        lease_seconds=60,
        telemetry=ScheduleTelemetry(),
    )
    log = load_only_execution_log(session_factory)
    assert (log.status, log.skip_reason, handler_spy.calls) == (
        "skipped", "config_changed_before_fire", 0
    )

def test_broker_timeout_is_unknown_and_not_retryable(
    session_factory, registry, schedule
):
    handler = handler_raising(BrokerDispatchOutcomeUnknown())
    fire_once(schedule, registry, handler)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code) == ("failed", "dispatch_outcome_unknown")

def test_missing_submitted_time_fails_closed_without_log_or_handler(
    session_factory, handler_spy, schedule
):
    execute_without_submitted_time(schedule, handler_spy)
    assert count_execution_logs(session_factory) == 0
    assert handler_spy.calls == 0
    assert metric_value("scheduled_run_time_unavailable") == 1
```

增加 schedule 硬删除只记进程错误、禁用/软删写 `skipped(schedule_disabled_before_fire)`、非法 Trigger/Handler/payload 写 `failed(invalid_schedule_config)`、scope 不存在写 `failed(scope_not_found)`、单 Handler 异常不影响下一个任务、迟到终态写记录 `execution_lease_lost` 的用例。

- [ ] **Step 2: 运行并确认 Executor 不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_executor.py`

Expected: FAIL，错误包含 `ModuleNotFoundError: app.scheduler.executor`。

- [ ] **Step 3: 集中定义允许的结果词汇表**

```python
SKIP_REASONS = frozenset({
    "running_run_exists", "project_paused", "project_inactive",
    "feature_disabled", "no_candidates", "config_changed_before_fire",
    "schedule_disabled_before_fire",
})

ERROR_CODES = frozenset({
    "invalid_schedule_config", "scope_not_found", "handler_pre_dispatch_failed",
    "broker_dispatch_failed", "dispatch_outcome_unknown", "execution_lease_lost",
    "scheduled_run_time_unavailable", "schedule_not_found_before_fire",
})
```

`ScheduleExecutionResult` 构造后校验：`status=skipped` 必须带允许的 `skip_reason`；`status=success` 不得带 `skip_reason`；`blocking_subject_*` 只允许与 `running_run_exists` 同时出现。

- [ ] **Step 4: 实现 Executor 固定顺序**

```python
def execute_schedule(
    schedule_id: int,
    registered_fingerprint: str,
    *,
    session_factory: sessionmaker,
    submitted_run_times: SubmittedRunTimeRegistry,
    task_registry: TaskRegistry,
    lease_seconds: int,
    telemetry: ScheduleTelemetry,
) -> None:
    callback_started_at = now_utc()
    planned = submitted_run_times.claim_latest_valid(
        job_id_for(schedule_id), callback_started_at, wait_seconds=2.0
    )
    if planned is None:
        telemetry.increment("scheduled_run_time_unavailable")
        record_process_error("scheduled_run_time_unavailable", schedule_id=schedule_id)
        return
    telemetry.observe(
        "schedule_dispatch_delay_seconds",
        max(0.0, (callback_started_at - planned).total_seconds()),
    )
    with session_factory() as db:
        row = db.get(GeoSchedule, schedule_id)
        if row is None:
            record_process_error("schedule_not_found_before_fire", schedule_id=schedule_id)
            return
        view = normalize_schedule(row)
        definition, payload = task_registry.resolve_and_validate(view)
        acquired = acquire_execution(
            db, row, planned=planned, definition=definition,
            now=callback_started_at, lease_seconds=lease_seconds,
        )
        db.commit()
    if not acquired.acquired:
        return
    run_acquired_execution(
        acquired=acquired, view=view, definition=definition, payload=payload,
        registered_fingerprint=registered_fingerprint, planned=planned,
        session_factory=session_factory,
    )
```

`run_acquired_execution` 在调用 Handler 前依次处理 enabled/soft-delete、当前指纹、Trigger/payload、project scope；Handler 只在这些校验全部通过后运行。Handler 返回后使用 `finish_execution` 条件写并在同一短事务把 schedule 的 `last_run_at` 更新为实际终态时刻；Executor 永不写 `next_run_at`。

- [ ] **Step 5: 实现异常到稳定 error code 的唯一映射**

映射固定为：`BrokerDispatchRejected → broker_dispatch_failed`；`BrokerDispatchOutcomeUnknown → dispatch_outcome_unknown`；Broker 调用前的 Handler 异常 → `handler_pre_dispatch_failed`；配置/注册/验证异常 → `invalid_schedule_config`；未知发送阶段异常按最保守的 `dispatch_outcome_unknown`。所有消息经过 Task 3 的脱敏/限长函数。

每次终态写成功后增 `schedule_execution_total{task_type,status,skip_reason,error_code}`；条件终态写未命中增 `execution_lease_lost_total{task_type}`；bootstrap 恢复 unknown 时增 `schedule_dispatch_outcome_unknown_recovery_total` 并观测恢复延迟。结构化执行日志字段固定包含 `schedule_id/schedule_code/task_class/task_type/trigger_type/planned_fire_time/execution_log_id/attempt_count/status/skip_reason/error_code`，缺失值写 `null`，不得附加 payload 或异常栈。

- [ ] **Step 6: 运行专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_executor.py backend\tests\scheduler\test_execution_store.py`

Expected: PASS。

```bash
git add backend/app/scheduler/executor.py backend/app/scheduler/task_registry.py backend/app/scheduler/execution_store.py backend/app/scheduler/observability.py backend/tests/scheduler/test_schedule_executor.py
git commit -m "feat: execute unified schedule tasks safely"
```

### Task 7: 项目调度 CRUD、日志查询与平台任务隔离

**Files:**
- Modify: `backend/app/geo_monitoring/services/schedules.py:78-212, 325-479, 625-838`
- Modify: `backend/app/geo_monitoring/schemas.py:1051-1118`
- Modify: `backend/app/geo_monitoring/api/schedules.py:22-129`
- Modify: `backend/app/geo_monitoring/repositories/projects.py:95-107`
- Modify: `backend/app/geo_monitoring/services/project_overview.py:419-426`
- Modify: `backend/app/geo_monitoring/services/monitor_setup.py:291, 744`
- Modify: `backend/tests/scheduler/test_schedules_service.py`
- Modify: `backend/tests/scheduler/test_schedule_api.py`
- Modify: `backend/tests/geo_monitoring/test_monitor_setup.py`
- Modify: `backend/tests/geo_monitoring/test_project_overview_api.py`

**Interfaces:**
- Consumes: Release A `GeoSchedule` 双列模型、`compute_next_run_at`。
- Produces: `PROJECT_SCHEDULE_MUTABLE_FIELDS`；`get_project_schedule`；项目行双写 `project_id/scope_id`；项目日志对外旧字段映射。

- [ ] **Step 1: 写项目权限和双写失败测试**

```python
def test_project_schedule_create_dual_writes_generic_scope(db, project_id):
    schedule = create_schedule(db, project_id, ScheduleCreate(name="daily", cron_expr="0 9 * * *"))
    assert (schedule.project_id, schedule.scope_type, schedule.scope_id) == (
        project_id, "project", project_id
    )
    assert (schedule.managed_by, schedule.task_class, schedule.task_type, schedule.trigger_type) == (
        "project", "business", "monitor_run", "cron"
    )
    assert schedule.code is None and schedule.task_payload == {}

@pytest.mark.parametrize("method,path", [
    ("get", "/schedules/{id}"), ("put", "/schedules/{id}"),
    ("delete", "/schedules/{id}"), ("post", "/schedules/{id}/enable"),
    ("post", "/schedules/{id}/disable"), ("post", "/schedules/{id}/trigger"),
])
def test_project_routes_return_404_for_platform_schedule(client, platform_schedule, method, path):
    response = getattr(client, method)(path.format(id=platform_schedule.id), json={} if method == "put" else None)
    assert response.json()["code"] == 40400
```

再覆盖：`ScheduleUpdate` 即使未来新增内部字段也不能修改分类字段；项目删除不碰 global 平台行；delete-check 不统计平台行；`monitor_frequency` 只读/替换项目 `monitor_run`；租户边界保持。

- [ ] **Step 2: 运行并确认平台任务当前可被项目接口读到或修改**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedules_service.py backend\tests\scheduler\test_schedule_api.py`

Expected: FAIL，至少平台 ID 守卫与通用列双写断言失败。

- [ ] **Step 3: 增加项目过滤器与显式更新白名单**

```python
PROJECT_SCHEDULE_MUTABLE_FIELDS = frozenset({
    "name", "cron_expr", "timezone", "enabled", "misfire_policy",
})

def project_schedule_predicate():
    return and_(
        GeoSchedule.scope_type == "project",
        GeoSchedule.managed_by == "project",
        GeoSchedule.task_type == "monitor_run",
        GeoSchedule.is_deleted.is_(False),
    )

def get_project_schedule(db: Session, schedule_id: int) -> GeoSchedule:
    schedule = db.execute(
        select(GeoSchedule).where(GeoSchedule.id == schedule_id, project_schedule_predicate())
    ).scalar_one_or_none()
    if schedule is None:
        raise BusinessException(message="监测调度不存在", code=40400)
    ensure_project_tenant_access(db, schedule.scope_id)
    return schedule
```

更新只遍历 `PROJECT_SCHEDULE_MUTABLE_FIELDS & payload.model_dump(exclude_unset=True).keys()`；客户端 schema 继续只暴露现有五字段。创建/协调/删除双写 `project_id=scope_id=project_id`，并注入固定分类与空 payload。

- [ ] **Step 4: 保持项目日志响应兼容并使用 scope 索引谓词**

项目日志查询固定使用 `scope_type='project' AND scope_id=:project_id AND is_deleted=false`，排序为 `planned_fire_time DESC, id DESC`。Release A 写项目日志同时写 `project_id` 与 `scope_*`，写 MonitorRun/阻塞对象同时写旧 ID 与 `subject_*`；`ScheduleExecutionLogOut` 仍输出非空 `project_id`，`run_id/blocking_run_id` 映射规则只接受 `subject_type='monitor_run'`。

- [ ] **Step 5: 项目删除和概览只使用项目谓词**

`soft_delete_schedules_by_project` 和 delete-check 同时限定 `scope_type=project`、`managed_by=project`、`task_type=monitor_run`、`scope_id=project_id`；平台行 `tenant_id=NULL` 不走普通租户兼容可见逻辑。

- [ ] **Step 6: 运行项目回归并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedules_service.py backend\tests\scheduler\test_schedule_api.py backend\tests\geo_monitoring\test_monitor_setup.py backend\tests\geo_monitoring\test_project_overview_api.py`

Expected: PASS。

```bash
git add backend/app/geo_monitoring/services/schedules.py backend/app/geo_monitoring/schemas.py backend/app/geo_monitoring/api/schedules.py backend/app/geo_monitoring/repositories/projects.py backend/app/geo_monitoring/services/project_overview.py backend/app/geo_monitoring/services/monitor_setup.py backend/tests/scheduler/test_schedules_service.py backend/tests/scheduler/test_schedule_api.py backend/tests/geo_monitoring/test_monitor_setup.py backend/tests/geo_monitoring/test_project_overview_api.py
git commit -m "refactor: preserve project schedule api on generic model"
```

### Task 8: `monitor_run` Handler 与 collection Actor

**Files:**
- Create: `backend/app/scheduler/handlers/__init__.py`
- Create: `backend/app/scheduler/handlers/monitoring.py`
- Create: `backend/app/worker/actors/schedule_tasks.py`
- Modify: `backend/app/geo_monitoring/services/schedules.py:297-323, 482-608, 611-838`
- Create: `backend/tests/scheduler/test_schedule_handlers.py`
- Create: `backend/tests/worker/test_schedule_tasks_actor.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py:59-130`

**Interfaces:**
- Consumes: `ScheduleTaskContext`、项目 scope、`run_scheduled_monitor` Actor。
- Produces: `handle_monitor_run(context, *, session_factory)`；`preflight_scheduled_monitor`；`execute_dispatched_monitor_run(schedule_id, execution_log_id, planned_fire_time_iso)`。

- [ ] **Step 1: 写预检、异步语义和竞态失败测试**

```python
@pytest.mark.parametrize("project_state,reason", [
    ("paused", "project_paused"),
    ("inactive", "project_inactive"),
])
def test_monitor_handler_skips_project_state_without_dispatch(project_state, reason, actor_spy):
    result = handle_monitor_run(context_for(project_state), session_factory=session_factory)
    assert (result.status, result.skip_reason, actor_spy.calls) == ("skipped", reason, 0)

def test_monitor_handler_preserves_running_run_skip(actor_spy, running_run):
    result = handle_monitor_run(monitor_context(), session_factory=session_factory)
    assert result.skip_reason == "running_run_exists"
    assert result.blocking_subject_type == "monitor_run"
    assert result.blocking_subject_id == str(running_run.id)
    assert actor_spy.calls == 0

def test_success_means_broker_acceptance_then_actor_backfills_subject(execute_one_message):
    fire_monitor_schedule()
    log = load_log()
    assert (log.status, log.subject_id, log.run_id) == ("success", None, None)
    execute_one_message()
    log = load_log()
    assert log.subject_type == "monitor_run"
    assert log.subject_id == str(load_only_scheduled_run().id)
```

增加 Actor 与 Executor 提交顺序互换不覆盖列、预检后新增运行冲突时调度日志仍 success 且 Actor no-op、同 `schedule_idempotency_key` 重复消息只创建一条 Run、项目不存在由 Executor 写 scope error 的用例。

- [ ] **Step 2: 运行并确认 Handler/Actor 不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_handlers.py backend\tests\worker\test_schedule_tasks_actor.py`

Expected: FAIL，缺少 monitoring Handler 与 `schedule_tasks` Actor。

- [ ] **Step 3: 提炼只读预检**

```python
@dataclass(frozen=True, slots=True)
class MonitorPreflightResult:
    action: Literal["dispatch", "skip"]
    skip_reason: str | None = None
    blocking_run_id: int | None = None

def preflight_scheduled_monitor(
    db: Session, *, project_id: int, idempotency_key: str
) -> MonitorPreflightResult:
    project = load_project_including_inactive(db, project_id)
    if project.monitoring_paused:
        return MonitorPreflightResult("skip", "project_paused")
    if project.status != "active":
        return MonitorPreflightResult("skip", "project_inactive")
    existing = find_non_failed_run_by_schedule_key(db, idempotency_key)
    if existing is not None:
        return MonitorPreflightResult("skip", "running_run_exists", existing.id)
    running = find_running_project_run(db, project_id)
    if running is not None:
        return MonitorPreflightResult("skip", "running_run_exists", running.id)
    return MonitorPreflightResult("dispatch")
```

查询必须走已有项目/Run 索引、返回单行上限，并在 Broker 投递前关闭 Session。

- [ ] **Step 4: 实现薄 Handler**

Handler 从 `context.scope_id` 和 `planned_fire_time` 构造 `schedule:{id}:{utc_iso}`，执行预检；skip 时返回稳定结果；通过时调用：

```python
dispatch_actor_message(
    run_scheduled_monitor,
    context.schedule_id,
    context.execution_log_id,
    context.planned_fire_time.astimezone(timezone.utc).isoformat(),
)
return ScheduleExecutionResult(
    status="success",
    details=MappingProxyType({"dispatched": True, "queue": "collection"}),
)
```

- [ ] **Step 5: 将 MonitorRun 创建移入 Actor**

```python
@dramatiq.actor(queue_name="collection", max_retries=3)
def run_scheduled_monitor(
    schedule_id: int,
    execution_log_id: int,
    planned_fire_time_iso: str,
) -> None:
    execute_dispatched_monitor_run(
        SessionLocal,
        schedule_id=schedule_id,
        execution_log_id=execution_log_id,
        planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
    )
```

领域 service 在 Actor 内重复预检；竞态冲突只写领域日志并返回；创建/复用 MonitorRun 后调用 `backfill_subject`，Release A 同时写 `run_id`；`_create_scheduled_run` 删除对 `next_run_at` 的写入。`trigger_schedule_now` 继续同步创建 MonitorRun、使用独立手工键且不创建通用执行日志。

- [ ] **Step 6: 运行监测调度与 Actor 回归并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_handlers.py backend\tests\worker\test_schedule_tasks_actor.py backend\tests\scheduler\test_schedules_service.py -k "monitor or fire or trigger or execution"`

Expected: PASS。

```bash
git add backend/app/scheduler/handlers/__init__.py backend/app/scheduler/handlers/monitoring.py backend/app/worker/actors/schedule_tasks.py backend/app/geo_monitoring/services/schedules.py backend/tests/scheduler/test_schedule_handlers.py backend/tests/worker/test_schedule_tasks_actor.py backend/tests/scheduler/test_schedule_jobs.py
git commit -m "feat: dispatch scheduled monitor runs through worker"
```

### Task 9: 优化、骨架与竞争订阅业务 Handler

**Files:**
- Create: `backend/app/scheduler/handlers/geo_generate.py`
- Create: `backend/app/scheduler/handlers/reports.py`
- Modify: `backend/app/scheduler/task_registry.py`
- Modify: `backend/tests/scheduler/test_schedule_handlers.py`
- Modify: `backend/tests/geo_generate/test_optimization_analysis_actors.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_actor.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`

**Interfaces:**
- Consumes: 既有 `run_optimization_analysis_batch`、`run_skeleton_analysis_batch`、`reconcile_skeleton_tasks`、`run_competitive_subscription_batch` Actor。
- Produces: `handle_optimization_analysis`、`handle_skeleton_analysis`、`handle_skeleton_reconciliation`、`handle_competitive_subscription`。

- [ ] **Step 1: 将静态注册测试改成 Handler 投递失败测试**

```python
@pytest.mark.parametrize("task_type,queue", [
    ("optimization_analysis", "optimization_analysis"),
    ("skeleton_analysis", "skeleton_analysis"),
    ("skeleton_reconciliation", "skeleton_analysis"),
])
def test_geo_generate_handler_dispatches_existing_actor(task_type, queue, actor_spies):
    result = resolve_handler(task_type)(global_context(task_type), session_factory=session_factory)
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": queue}
    assert actor_spies[task_type].calls == 1

def test_competitive_handler_uses_planned_time_for_previous_week(report_actor_spy):
    context = global_context("competitive_subscription", planned=utc(2026, 8, 31, 23, 0))
    handle_competitive_subscription(context, session_factory=session_factory)
    assert report_actor_spy.args == (
        "weekly", "2026-08-24T00:00:00+08:00", "2026-08-31T00:00:00+08:00"
    )
```

- [ ] **Step 2: 运行并确认旧测试仍依赖 `register_*`**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\test_optimization_analysis_actors.py backend\tests\geo_generate\skeleton\test_skeleton_actor.py backend\tests\geo_monitoring\reports\test_competitive_periodic_subscription.py`

Expected: FAIL，新 Handler 断言找不到；旧静态 Job 断言等待 Task 11 删除。

- [ ] **Step 3: 实现四个只投递 Actor 的 Handler**

optimization、skeleton daily、reconciliation 只调用 Task 3 的 `dispatch_actor_message`。competitive payload 固定：

```python
class CompetitiveSubscriptionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    report_type: Literal["weekly"] = "weekly"
```

使用 `context.planned_fire_time.astimezone(ZoneInfo("Asia/Shanghai"))` 调用现有 `compute_previous_period`，把确定的 period ISO 传给 Actor，不使用实际 Handler 开始时间。

- [ ] **Step 4: 注册精确 TaskDefinition**

```python
TaskDefinition(
    task_type="optimization_analysis",
    allowed_scopes=frozenset({"global"}),
    allowed_trigger_types=frozenset({"cron"}),
    payload_model=EmptyPayload,
    execute=handle_optimization_analysis,
)
TaskDefinition(
    task_type="skeleton_analysis",
    allowed_scopes=frozenset({"global"}),
    allowed_trigger_types=frozenset({"cron"}),
    payload_model=EmptyPayload,
    execute=handle_skeleton_analysis,
)
TaskDefinition(
    task_type="skeleton_reconciliation",
    allowed_scopes=frozenset({"global"}),
    allowed_trigger_types=frozenset({"interval"}),
    payload_model=EmptyPayload,
    execute=handle_skeleton_reconciliation,
)
TaskDefinition(
    task_type="competitive_subscription",
    allowed_scopes=frozenset({"global"}),
    allowed_trigger_types=frozenset({"cron"}),
    payload_model=CompetitiveSubscriptionPayload,
    execute=handle_competitive_subscription,
)
```

四类任务都 `retry_failed_slot=False`，领域 Actor 延续自身幂等与 Worker 重试。

- [ ] **Step 5: 运行业务专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_handlers.py backend\tests\geo_generate\test_optimization_analysis_actors.py backend\tests\geo_generate\skeleton backend\tests\geo_monitoring\reports\test_competitive_periodic_subscription.py`

Expected: PASS（静态注册断言已替换为 Handler/Actor 行为断言）。

```bash
git add backend/app/scheduler/handlers/geo_generate.py backend/app/scheduler/handlers/reports.py backend/app/scheduler/task_registry.py backend/tests/scheduler/test_schedule_handlers.py backend/tests/geo_generate/test_optimization_analysis_actors.py backend/tests/geo_generate/skeleton/test_skeleton_actor.py backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py
git commit -m "feat: register table-driven business schedule handlers"
```

### Task 10: 维护任务 Handler、领域 Actor 与日志清理

**Files:**
- Create: `backend/app/scheduler/handlers/maintenance.py`
- Modify: `backend/app/worker/actors/schedule_tasks.py`
- Modify: `backend/app/worker/actors/work_link_check.py`
- Modify: `backend/app/geo_monitoring/services/work_link_checker.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_maintenance.py:723-789`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection.py:2103-末尾`
- Modify: `backend/app/core/llm_failure_log.py:323-末尾`
- Modify: `backend/app/scheduler/task_registry.py`
- Modify: `backend/tests/scheduler/test_schedule_handlers.py`
- Modify: `backend/tests/worker/test_schedule_tasks_actor.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py`
- Modify: `backend/tests/geo_monitoring/test_work_link_checker.py`

**Interfaces:**
- Consumes: 事实完整性 service、LLM 日志清理 service、execution store、作品引用投影/链接/维护 service。
- Produces: 六个 system Handler；`run_fact_integrity_audit`、`run_llm_failure_log_purge`、`run_schedule_execution_log_purge`、`run_work_citation_projection_recovery`、`run_work_citation_daily_maintenance_task` Actor。

- [ ] **Step 1: 写“Scheduler 只投递、Worker 执行”失败测试**

```python
def test_fact_audit_handler_only_checks_candidate_and_dispatches(actor_spy, sql_spy):
    result = handle_fact_integrity_audit(global_context("fact_integrity_audit"), session_factory=session_factory)
    assert result.status in {"success", "skipped"}
    assert sql_spy.has_unbounded_fact_scan is False
    assert actor_spy.calls <= 1

def test_llm_retention_zero_is_feature_disabled_without_actor(actor_spy, settings):
    settings.LLM_FAILURE_LOG_RETENTION_DAYS = 0
    result = handle_llm_failure_log_purge(global_context("llm_failure_log_purge"), session_factory=session_factory)
    assert (result.status, result.skip_reason, actor_spy.calls) == (
        "skipped", "feature_disabled", 0
    )

@pytest.mark.parametrize("projection,tracking,link_check,expected", [
    (False, False, False, "skipped"),
    (True, False, False, "success"),
    (False, True, True, "success"),
    (True, True, True, "success"),
])
def test_projection_recovery_preserves_or_gate(projection, tracking, link_check, expected):
    result = handle_projection_recovery(context(), settings_for(projection, tracking, link_check))
    assert result.status == expected
```

再覆盖事实巡检无候选时 `skipped(no_candidates)`、日志清理投递 `maintenance`、作品维护开关关闭 `feature_disabled`、每个 Handler 不调用重 service/外部 HTTP/LLM。

- [ ] **Step 2: 写真实计划边界与 service 门禁失败测试**

```python
def test_daily_maintenance_uses_planned_time_and_schedule_timezone(monkeypatch):
    monkeypatch.setattr(timezone_module, "now_store", lambda: utc(2099, 1, 1))
    result = run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=utc(2026, 8, 25, 20, 0),
        schedule_timezone="Asia/Shanghai",
    )
    assert result.maintenance_date.isoformat() == "2026-08-26"
    assert result.maintenance_boundary.isoformat() == "2026-08-26T04:00:00+08:00"

def test_dispatched_maintenance_ignores_legacy_schedule_enabled_setting(monkeypatch):
    monkeypatch.setattr(settings, "WORK_CITATION_MAINTENANCE_ENABLED", False, raising=False)
    assert run_work_citation_daily_maintenance(
        session_factory,
        planned_fire_time=utc(2026, 8, 25, 20, 0),
        schedule_timezone="Asia/Shanghai",
    ).lease_acquired is True

def test_link_check_next_boundary_uses_message_timezone_not_legacy_setting(monkeypatch):
    monkeypatch.delattr(settings, "WORK_CITATION_MAINTENANCE_TIMEZONE", raising=False)
    monkeypatch.setattr(work_link_checker, "now_store", lambda: utc(2026, 8, 25, 21, 0))
    execute_work_link_check(
        work_id=work_id,
        dispatch_token=dispatch_token,
        maintenance_date="2026-08-26",
        maintenance_timezone="Asia/Shanghai",
    )
    assert load_work(db, work_id).next_check_at == utc(2026, 8, 26, 20, 0)
```

- [ ] **Step 3: 运行并确认当前维护仍在 Scheduler 线程执行**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_handlers.py backend\tests\worker\test_schedule_tasks_actor.py backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py`

Expected: FAIL，当前 `jobs.py` 直接执行事实巡检/清理/作品维护，且 maintenance service 读取旧时刻开关。

- [ ] **Step 4: 将作品链接领域逻辑迁出 Scheduler**

把 `work_link_check_scan_callback` 与 `dispatch_periodic_link_rechecks` 迁到 `work_link_checker.py`，保持候选谓词、token CAS、租约、deterministic jitter 和失败回滚，同时给两条派发链路增加显式 `maintenance_timezone` 参数。每日维护 Handler 使用自身 `ExecutionContext.schedule_timezone`；投影恢复 Handler 按固定 code `work_citation.daily_maintenance` 读取该行的时区（无论 enabled 与否），缺行或时区非法按 `handler_pre_dispatch_failed` 结束，不能回退 Settings。两条链路都把时区写进 `check_tracked_work_link` 消息，`work_link_check.py` 再传给 `execute_work_link_check`，由消息时区计算下次每日边界；不得读取 `WORK_CITATION_MAINTENANCE_TIMEZONE`。`work_citation_projection_maintenance.py` 改为直接依赖领域 service，不再反向导入 `app.scheduler.jobs`。

- [ ] **Step 5: 建立五个重任务 Actor**

```python
@dramatiq.actor(queue_name="analysis", max_retries=3)
def run_fact_integrity_audit() -> None:
    with SessionLocal() as db:
        audit_recent_eligible_run_integrity(db, within_hours=24)

@dramatiq.actor(queue_name="maintenance", max_retries=3)
def run_llm_failure_log_purge() -> None:
    with SessionLocal() as db:
        purge_expired_llm_failure_logs(db, retention_days=get_settings().LLM_FAILURE_LOG_RETENTION_DAYS)

@dramatiq.actor(queue_name="maintenance", max_retries=3)
def run_schedule_execution_log_purge() -> None:
    cfg = get_settings()
    with SessionLocal() as db:
        purge_finished_schedule_execution_logs(
            db,
            cutoff=now_utc() - timedelta(days=cfg.SCHEDULE_EXECUTION_LOG_RETENTION_DAYS),
            batch_size=cfg.SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE,
        )

@dramatiq.actor(queue_name="work_tracking", max_retries=3)
def run_work_citation_projection_recovery(maintenance_timezone: str) -> None:
    execute_projection_recovery_branches(
        SessionLocal,
        get_settings(),
        maintenance_timezone=maintenance_timezone,
    )

@dramatiq.actor(queue_name="work_tracking", max_retries=3)
def run_work_citation_daily_maintenance_task(planned_fire_time_iso: str, schedule_timezone: str) -> None:
    run_work_citation_daily_maintenance(
        SessionLocal,
        planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
        schedule_timezone=schedule_timezone,
    )
```

`execute_projection_recovery_branches` 保持 `projection_branch OR link_check_branch`；两分支均开时分别执行、分别计数/记录错误，一分支失败不抹掉另一分支结果。日维护 Actor 同样把 `schedule_timezone` 传给周期链接复查；从 Handler 到 `execute_work_link_check` 的每一层都只透传显式时区。

- [ ] **Step 6: 实现六个薄 Handler 与 TaskDefinition**

system task 固定注册：`fact_integrity_audit` interval、`llm_failure_log_purge` cron、`schedule_execution_log_purge` cron、`work_citation_projection_recovery` interval、`work_citation_daily_maintenance` cron，加上 Task 9 的 `skeleton_reconciliation` interval。除 `fact_integrity_audit` 可做 `SELECT 1 LIMIT 1` 候选预检外，其余 Handler 只读 Settings 能力开关并投递；投递前 Session 必须关闭。

- [ ] **Step 7: 运行维护、作品引用和日志回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_handlers.py backend\tests\worker\test_schedule_tasks_actor.py backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py backend\tests\geo_monitoring\test_work_citation_projection_dispatch.py backend\tests\geo_monitoring\test_work_link_checker.py`

Expected: PASS。

- [ ] **Step 8: Commit**

```bash
git add backend/app/scheduler/handlers/maintenance.py backend/app/worker/actors/schedule_tasks.py backend/app/worker/actors/work_link_check.py backend/app/geo_monitoring/services/work_link_checker.py backend/app/geo_monitoring/services/work_citation_projection_maintenance.py backend/app/geo_monitoring/services/work_citation_projection.py backend/app/core/llm_failure_log.py backend/app/scheduler/task_registry.py backend/tests/scheduler/test_schedule_handlers.py backend/tests/worker/test_schedule_tasks_actor.py backend/tests/geo_monitoring/test_work_citation_projection_maintenance.py backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py backend/tests/geo_monitoring/test_work_link_checker.py
git commit -m "feat: dispatch schedule maintenance through workers"
```

### Task 11: 数据库调度同步、bootstrap 与领域无关 `main.py`

**Files:**
- Create: `backend/app/scheduler/bootstrap.py`
- Create: `backend/tests/scheduler/test_schedule_bootstrap.py`
- Modify: `backend/app/scheduler/observability.py`
- Modify: `backend/app/scheduler/main.py:16-168`
- Modify: `backend/tests/scheduler/test_id_generator_startup.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`
- Modify: `backend/tests/test_nacos_config.py:739-918`
- Delete: `backend/app/scheduler/jobs.py`

**Interfaces:**
- Consumes: `TaskRegistry`、Trigger/指纹、Executor、Submitted registry、Release A schedule view。
- Produces: `sync_geo_schedules(...) -> SyncSummary`；`recover_stale_schedule_executions` bootstrap 调用；`register_schedule_bootstrap_job`；`create_scheduler`；启用/注册/配置错误/缺失平台 code 仪表和同步快照。

- [ ] **Step 1: 写同步稳定性与隔离失败测试**

```python
def test_unchanged_fingerprint_does_not_replace_interval_job(
    scheduler, session_factory, interval_schedule
):
    first = sync_geo_schedules(scheduler, session_factory, dependencies())
    job_before = scheduler.get_job(job_id_for(interval_schedule.id))
    first_fire = compute_job_fire(job_before)
    second = sync_geo_schedules(scheduler, session_factory, dependencies())
    job_after = scheduler.get_job(job_id_for(interval_schedule.id))
    assert first.added == 1
    assert second.unchanged == 1
    assert job_after is job_before
    assert compute_job_fire(job_after) == first_fire

def test_direct_sql_static_change_replaces_job_without_config_version(
    scheduler, db, interval_schedule
):
    sync_once()
    db.execute(update(GeoSchedule).where(GeoSchedule.id == interval_schedule.id).values(interval_seconds=120))
    db.commit()
    summary = sync_once()
    assert summary.rescheduled == 1

def test_invalid_row_is_removed_and_does_not_block_valid_row():
    summary = sync_rows(valid_cron(), invalid_unknown_task())
    assert (summary.added, summary.invalid) == (1, 1)
    assert load_invalid_row().sync_error_code == "invalid_schedule_config"
```

增加：禁用/软删/不存在一轮内移除；非 `geo_schedule:` Job 不动；配置修复清空 `sync_error_*`；启动前 pending Job 无 `next_run_time` 仍算 `next_run_at`；稳定 1,000 行 `next_run_at/sync_error_*` 零 UPDATE；Job kwargs 含 `schedule_id/config_fingerprint`；旧 `scope_id=NULL` 项目行可同步；改 interval 默认/保留 anchor 均稳定。

- [ ] **Step 2: 写 `main.py` 无领域依赖失败测试**

```python
def test_main_registers_only_bootstrap_and_table_jobs(session_factory):
    scheduler = create_scheduler(session_factory)
    ids = {job.id for job in scheduler.get_jobs()}
    assert "system:sync_geo_schedules" in ids
    assert all(
        job_id == "system:sync_geo_schedules" or job_id.startswith("geo_schedule:")
        for job_id in ids
    )

def test_main_source_contains_no_domain_registration():
    source = Path("backend/app/scheduler/main.py").read_text(encoding="utf-8")
    assert "register_optimization" not in source
    assert "register_skeleton" not in source
    assert "work_citation" not in source
    assert "competitive_subscription" not in source
```

- [ ] **Step 3: 运行并确认旧同步持续 replace 且 main 静态注册**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_schedule_bootstrap.py backend\tests\scheduler\test_id_generator_startup.py`

Expected: FAIL，bootstrap 模块不存在，且旧 `main.py` 包含领域注册。

- [ ] **Step 4: 实现差异同步算法**

```python
@dataclass(frozen=True, slots=True)
class SyncSummary:
    added: int = 0
    rescheduled: int = 0
    removed: int = 0
    unchanged: int = 0
    invalid: int = 0
    db_updates: int = 0

def sync_geo_schedules(
    scheduler: BaseScheduler,
    session_factory: sessionmaker,
    *,
    task_registry: TaskRegistry,
    executor_callback: Callable[..., None],
    now: datetime,
) -> SyncSummary:
    rows = load_enabled_schedule_rows(session_factory)
    views = [normalize_schedule(row) for row in rows]
    removed = remove_stale_geo_jobs(scheduler, {view.id for view in views})
    added = rescheduled = unchanged = invalid = db_updates = 0
    for view in views:
        delta = sync_one_schedule(
            scheduler, session_factory, view, task_registry, executor_callback, now
        )
        added += delta.added
        rescheduled += delta.rescheduled
        unchanged += delta.unchanged
        invalid += delta.invalid
        db_updates += delta.db_updates
    return SyncSummary(
        added=added,
        rescheduled=rescheduled,
        removed=removed,
        unchanged=unchanged,
        invalid=invalid,
        db_updates=db_updates,
    )
```

`load_enabled_schedule_rows(...) -> list[GeoSchedule]` 只读取 enabled 且未软删行；`remove_stale_geo_jobs(...) -> int` 只移除 `geo_schedule:` 前缀失效 Job；`sync_one_schedule(...) -> SyncSummary` 先验证 Trigger/Handler/payload，再算指纹。Job 不存在才 add，kwargs 指纹不同才 remove/add 或 reschedule；相同保持 Job 对象。每行独立捕获配置错误，移除旧 Job、差异写 `next_run_at=NULL` 与 `sync_error_*`；恢复时差异清空错误。`next_run_at` 始终由 `compute_next_run_at(view, now)` 计算，不读 `job.next_run_time`。

- [ ] **Step 5: 实现 bootstrap 与启动失败边界**

```python
def bootstrap_tick(scheduler, session_factory, dependencies) -> None:
    summary = sync_geo_schedules(
        scheduler, session_factory,
        task_registry=dependencies.task_registry,
        executor_callback=dependencies.executor_callback,
        now=now_utc(),
    )
    with session_factory() as db:
        recovered = recover_stale_schedule_executions(
            db, now=now_utc(), batch_size=500
        )
        db.commit()
    dependencies.telemetry.record_sync(summary)
    dependencies.telemetry.increment(
        "schedule_dispatch_outcome_unknown_recovery_total", amount=recovered
    )
    logger.info("schedule telemetry snapshot=%s", dependencies.telemetry.snapshot())

def register_schedule_bootstrap_job(scheduler, session_factory, dependencies, poll_seconds):
    scheduler.add_job(
        bootstrap_tick,
        trigger="interval",
        seconds=poll_seconds,
        kwargs={"scheduler": scheduler, "session_factory": session_factory, "dependencies": dependencies},
        id="system:sync_geo_schedules",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
```

启动前同步数据库不可访问、表不存在或注册表构建失败时让 `create_scheduler` 抛出，`main()` 捕获后释放 ID generator 并返回 1；单行非法不影响启动。

每轮同步把当前 enabled、APScheduler 已注册、配置错误行数写为 gauge，把 added/rescheduled/removed/unchanged 写 counter；九个平台 code 缺失时逐 code 输出结构化 warning 并设置 `schedule_required_platform_missing` gauge。执行日志总量、终态最老 `finished_at` 和本轮恢复数量使用聚合 SQL 一次读取，禁止逐 schedule 查询。

- [ ] **Step 6: 精简 main 并删除旧 jobs.py**

最终 `create_scheduler` 顺序固定：创建 scheduler → 构建 TaskRegistry/Submitted registry → 安装事件监听器 → 构建 executor callback → 注册 bootstrap → 立即同步 → return。删除 Nacos 对作品引用 Job 的直接重排 hook，删除旧所有 `register_*` 与领域 callback；Task 10 已迁走的领域逻辑不得随 `jobs.py` 删除。

- [ ] **Step 7: 运行 Scheduler/Nacos 回归并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler backend\tests\test_nacos_config.py`

Expected: PASS。

```bash
git add backend/app/scheduler/bootstrap.py backend/app/scheduler/observability.py backend/app/scheduler/main.py backend/tests/scheduler/test_schedule_bootstrap.py backend/tests/scheduler/test_id_generator_startup.py backend/tests/scheduler/test_schedule_jobs.py backend/tests/test_nacos_config.py
git rm backend/app/scheduler/jobs.py
git commit -m "refactor: make scheduler process table driven"
```

### Task 12: 平台 schedule 规格与幂等迁移 CLI

**Files:**
- Create: `backend/app/scheduler/platform_schedules.py`
- Create: `backend/app/scheduler/migrate_legacy_schedule_settings.py`
- Create: `backend/tests/scheduler/test_platform_schedule_migration.py`
- Modify: `backend/app/scheduler/task_registry.py`

**Interfaces:**
- Consumes: 当前 Settings/Nacos 的旧触发字段、九个稳定平台 code、默认 TaskRegistry。
- Produces: `PLATFORM_SCHEDULE_SPECS`；`migrate_platform_schedules(db, settings, mode, now) -> MigrationSummary`；CLI `python -m app.scheduler.migrate_legacy_schedule_settings`。

- [ ] **Step 1: 写九个平台默认行与幂等失败测试**

```python
EXPECTED_CODES = {
    "optimization_analysis.weekly", "skeleton_analysis.daily",
    "competitive_subscription.weekly", "skeleton.reconciliation",
    "monitoring.fact_integrity_audit", "system.llm_failure_log_purge",
    "system.schedule_execution_log_purge", "work_citation.projection_recovery",
    "work_citation.daily_maintenance",
}

def test_create_missing_platform_schedules_is_idempotent(db, settings):
    first = migrate_platform_schedules(db, settings, mode="create-missing", now=utc(2026, 8, 26))
    second = migrate_platform_schedules(db, settings, mode="create-missing", now=utc(2026, 8, 26))
    assert first.created == 9
    assert second.created == 0
    assert set(load_platform_codes(db)) == EXPECTED_CODES

def test_legacy_rollback_disables_without_deleting_history(db, settings):
    migrate_platform_schedules(db, settings, mode="migrate-legacy", now=utc(2026, 8, 26))
    summary = migrate_platform_schedules(db, settings, mode="legacy-rollback", now=utc(2026, 8, 27))
    assert summary.disabled == 9
    assert all(not row.enabled and row.next_run_at is None for row in load_platform_rows(db))
    assert count_execution_logs(db) == seeded_history_count()
```

再覆盖：已有 code 默认不覆盖；`migrate-legacy` 只覆盖旧配置来源的 interval/cron/timezone/enabled；Interval anchor 设置为迁移生效时刻；输出无 token/secret/api_key；重复 rollback 幂等。

- [ ] **Step 2: 运行并确认模块不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_platform_schedule_migration.py`

Expected: FAIL，缺少 platform specs 与 CLI。

- [ ] **Step 3: 定义九个精确平台规格**

| code | class/type | trigger 默认值 |
| --- | --- | --- |
| `optimization_analysis.weekly` | business / `optimization_analysis` | `0 6 * * mon`, `Asia/Shanghai` |
| `skeleton_analysis.daily` | business / `skeleton_analysis` | `0 3 * * *`, `Asia/Shanghai` |
| `competitive_subscription.weekly` | business / `competitive_subscription` | `0 7 * * mon`, `Asia/Shanghai`, payload `{"report_type":"weekly"}` |
| `skeleton.reconciliation` | system / `skeleton_reconciliation` | Interval，继承 `GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS`，缺省 60 |
| `monitoring.fact_integrity_audit` | system / `fact_integrity_audit` | Interval 900 |
| `system.llm_failure_log_purge` | system / `llm_failure_log_purge` | `15 3 * * *`，Scheduler timezone |
| `system.schedule_execution_log_purge` | system / `schedule_execution_log_purge` | `30 3 * * *`，Scheduler timezone |
| `work_citation.projection_recovery` | system / `work_citation_projection_recovery` | Interval，继承 `WORK_CITATION_PROJECTION_SCAN_SECONDS` |
| `work_citation.daily_maintenance` | system / `work_citation_daily_maintenance` | 继承旧 HOUR/MINUTE/TIMEZONE/enabled，缺省 `0 4 * * *` |

全部 `scope_type=global`、`scope_id=NULL`、`managed_by=platform`、`tenant_id=NULL`、`misfire_policy=fire_once`。TaskRegistry 最终包含上述九类加项目 `monitor_run`，初始化时校验无重复、Handler 全存在。

- [ ] **Step 4: 实现 CLI 三种模式与脱敏摘要**

```python
def build_parser() -> ArgumentParser:
    parser = ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("create-missing", "migrate-legacy", "legacy-rollback"),
        default="create-missing",
    )
    return parser

def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    initialize_id_generator(SessionLocal)
    try:
        with SessionLocal() as db:
            summary = migrate_platform_schedules(db, get_settings(), mode=args.mode, now=now_utc())
            db.commit()
        print(json.dumps(summary.safe_dict(), ensure_ascii=False, sort_keys=True))
        return 0
    finally:
        shutdown_id_generator()
```

所有写入先通过 TaskRegistry、Trigger 和敏感 payload 校验；code 冲突只更新有效平台行；软删除同 code 不自动复活，输出冲突并返回非零，避免历史行被静默复用。

- [ ] **Step 5: 运行专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler\test_platform_schedule_migration.py backend\tests\scheduler\test_task_registry.py`

Expected: PASS。

```bash
git add backend/app/scheduler/platform_schedules.py backend/app/scheduler/migrate_legacy_schedule_settings.py backend/app/scheduler/task_registry.py backend/tests/scheduler/test_platform_schedule_migration.py
git commit -m "feat: migrate platform tasks into unified schedules"
```

### Task 13: Release A 配置、Worker 与部署切换门

**Files:**
- Modify: `backend/app/core/config.py:324-355, 446-450, 503-507, 586, 795-825`
- Modify: `.env.example:90-115, 220-230, 265-272, 335-340`
- Modify: `docker-compose.yml:62-153`
- Modify: `README.md:220-292, 420-525, 555-565`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_nacos_config.py`
- Modify: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Consumes: Task 10 `schedule_tasks` Actor 模块、Task 12 CLI、Release A 旧配置读取需求。
- Produces: `maintenance` Worker 消费能力；旧触发键仅供一次性迁移、不得再热重排；可执行 Release A 切换清单。

- [ ] **Step 1: 写部署契约失败测试**

```python
def test_compose_imports_schedule_tasks_for_each_queue():
    compose = load_compose()
    assert "app.worker.actors.schedule_tasks" in compose["services"]["worker-collection"]["command"]
    assert "app.worker.actors.schedule_tasks" in compose["services"]["worker-analysis"]["command"]
    assert "app.worker.actors.schedule_tasks" in compose["services"]["worker-work-tracking"]["command"]
    assert "maintenance" in compose["services"]["worker-maintenance"]["command"]

def test_legacy_nacos_trigger_change_does_not_reschedule_table_job(
    scheduler, settings_proxy, interval_schedule
):
    sync_once(scheduler, interval_schedule)
    before = scheduler.get_job(job_id_for(interval_schedule.id)).trigger.interval
    settings_proxy.reload(
        settings_with(GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS=120)
    )
    after = scheduler.get_job(job_id_for(interval_schedule.id)).trigger.interval
    assert after == before

def test_main_has_no_domain_settings_reload_hook():
    source = Path("backend/app/scheduler/main.py").read_text(encoding="utf-8")
    assert "install_scheduler_settings_reload_hook" not in source
```

- [ ] **Step 2: 运行并确认 maintenance Worker 和新契约缺失**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\test_nacos_config.py backend\tests\test_deployment_contract.py`

Expected: FAIL，Compose 未导入新 Actor 且没有 maintenance 服务。

- [ ] **Step 3: 更新 Worker 进程**

在 `worker-collection`、`worker-analysis`、`worker-work-tracking` 的 Dramatiq 模块列表加入 `app.worker.actors.schedule_tasks`，各自仍只消费原队列。新增：

```yaml
worker-maintenance:
  <<: *backend-common
  init: true
  image: geo-platform-backend:${APP_IMAGE_TAG:-local}
  build: *backend-build
  command: >
    dramatiq app.worker.actors.schedule_tasks
    -Q maintenance
    --processes ${MAINTENANCE_WORKER_PROCESSES:-1}
    --threads ${MAINTENANCE_WORKER_THREADS:-1}
```

- [ ] **Step 4: 调整 Release A 配置语义**

保留六个旧触发字段供 `migrate-legacy` 命令读取；Nacos 即使刷新这些 Settings，也不再存在 Scheduler 领域 reload hook，已经注册的表控 Job 不会被旧键重排。运行摘要不再把旧键展示为当前调度事实；`.env.example` 标注它们只在 Release A 初始化命令读取，初始化后以 `geo_schedule` 为准。新增租约、日志保留/批次、maintenance Worker 进程线程配置。

- [ ] **Step 5: 写入 Release A 操作顺序**

README 发布段必须按以下顺序给命令：备份 → 0052 upgrade → 滚动 API/Worker → 重复回填 → 停旧 Scheduler 并等待回调 → `--mode migrate-legacy` → 启动新 Scheduler/maintenance Worker → 核对九个 code 与启用 Job → 观察窗口。恢复旧 Scheduler 前强制执行 `--mode legacy-rollback` 并确认启用集合只剩项目 `monitor_run`。

- [ ] **Step 6: 运行配置/部署回归并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\test_nacos_config.py backend\tests\test_deployment_contract.py`

Expected: PASS。

```bash
git add backend/app/core/config.py .env.example docker-compose.yml README.md backend/tests/test_config.py backend/tests/test_nacos_config.py backend/tests/test_deployment_contract.py
git commit -m "chore: prepare unified scheduler release a deployment"
```

### Task 14: Release B 最终约束与索引 contract

**Files:**
- Create: `backend/alembic/versions/20260826_0053-geo_monitoring_0053_contract_schedule_constraints.py`
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/test_migration_roundtrip.py`
- Modify: `backend/tests/scheduler/test_schedule_expand_model.py`

**Interfaces:**
- Consumes: Release A 稳定、写入已停止、0052 旧物理表和完整通用列。
- Produces: `revision="geo_monitoring_0053"`，最终 NOT NULL/跨字段约束与规范索引；物理表名仍旧。

- [ ] **Step 1: 写 contract 约束与维护门失败测试**

```python
def test_contract_rejects_invalid_scope_trigger_and_management(connection):
    assert_insert_fails(connection, scope_type="project", scope_id=None)
    assert_insert_fails(connection, scope_type="global", scope_id=7)
    assert_insert_fails(connection, trigger_type="cron", cron_expr=None, timezone="UTC")
    assert_insert_fails(connection, trigger_type="interval", interval_seconds=0, anchor_at=utc_now())
    assert_insert_fails(connection, managed_by="platform", code=None)
    assert_insert_fails(connection, managed_by="project", task_type="optimization_analysis")

def test_contract_keeps_release_a_data_and_drops_old_indexes(connection):
    before = snapshot_schedule_ids_and_log_links(connection)
    upgrade_to("geo_monitoring_0053")
    assert snapshot_schedule_ids_and_log_links(connection) == before
    assert not index_exists(connection, "uq_geo_monitor_schedule_project_name")
    assert not index_exists(connection, "ix_geo_monitor_schedule_project_enabled")
    assert not index_exists(connection, "ix_geo_schedule_execution_log_project_planned")
```

- [ ] **Step 2: 运行并确认 0053 不存在而失败**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py -k "schedule and contract"`

Expected: FAIL，0053 文件和最终约束不存在。

- [ ] **Step 3: 在建立约束前执行最终校验**

0053 先重复 0052 幂等回填，再对以下计数逐项要求为 0，否则 `RuntimeError` 并保持事务回滚：五分类字段 NULL、project/global scope 不一致、Cron/Interval 互斥不一致、platform code NULL、project 行分类不一致、日志 `scope/task/trigger/attempt_count` NULL、重复 active code、重复 active project name。

- [ ] **Step 4: 建立最终约束与规范索引**

删除五个分类字段临时 server defaults，保留 `task_payload='{}'`；设 `task_class/task_type/scope_type/managed_by/trigger_type/task_payload` NOT NULL。创建并验证：

```text
ck_geo_schedule_task_class
ck_geo_schedule_scope
ck_geo_schedule_managed_by
ck_geo_schedule_trigger
ck_geo_schedule_misfire_policy
ck_geo_schedule_execution_log_status
uq_geo_schedule_active_code
uq_geo_schedule_active_project_name
ix_geo_schedule_sync_candidates
ix_geo_schedule_project_enabled
ix_geo_schedule_class_managed_enabled
ix_geo_schedule_execution_log_schedule_planned
ix_geo_schedule_execution_log_project_scope_planned
ix_geo_schedule_execution_log_finished
```

删除被替代的三个旧索引及仍带监测语义的约束；删除兼容 `project_id/run_id` 外键但保留可空列。PostgreSQL 大表索引按仓库既有并发迁移模式执行，SQLite 测试路径使用等价普通索引。

- [ ] **Step 5: 验证查询计划与 downgrade 数据保护**

PostgreSQL `EXPLAIN` 分别验证项目倒序分页和 `(finished_at,id)` 清理部分索引。0053 downgrade 只放宽约束/恢复 Release A 所需旧索引，不删除通用数据；存在平台历史也可退回 0052，因为 0052 已允许平台数据。

- [ ] **Step 6: 运行迁移专项并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py backend\tests\scheduler\test_schedule_expand_model.py`

Expected: unit PASS；PostgreSQL 用例可运行时 PASS，否则按 fixture SKIP。

```bash
git add backend/alembic/versions/20260826_0053-geo_monitoring_0053_contract_schedule_constraints.py backend/tests/test_migrations.py backend/tests/test_migration_roundtrip.py backend/tests/scheduler/test_schedule_expand_model.py
git commit -m "feat: contract unified schedule constraints"
```

### Task 15: 独立物理改名 revision 与 Release B 应用映射

**Files:**
- Create: `backend/alembic/versions/20260826_0054-geo_monitoring_0054_rename_unified_schedule_tables.py`
- Modify: `backend/app/models/schedule.py`
- Modify: `backend/alembic/env.py`
- Modify: `backend/tests/geo_monitoring/test_models.py`
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/test_migration_roundtrip.py`
- Modify: `scripts/init_geo_monitoring.sql`

**Interfaces:**
- Consumes: 0053 已验证约束、维护窗口内停止写入。
- Produces: `revision="geo_monitoring_0054"`；最终物理表 `geo_schedule` / `geo_schedule_execution_log`；可只靠反向改名回到 Release A 物理命名。

- [ ] **Step 1: 写物理改名与数据保护失败测试**

```python
def test_head_uses_only_final_schedule_table_names(connection):
    upgrade_to("geo_monitoring_0054")
    assert table_exists(connection, "geo_schedule")
    assert table_exists(connection, "geo_schedule_execution_log")
    assert not table_exists(connection, "geo_monitor_schedule")
    assert not table_exists(connection, "geo_monitor_schedule_execution_log")

def test_rename_downgrade_preserves_generic_data(connection):
    before = snapshot_all_generic_schedule_columns(connection)
    downgrade_to("geo_monitoring_0053")
    assert table_exists(connection, "geo_monitor_schedule")
    assert table_exists(connection, "geo_monitor_schedule_execution_log")
    assert snapshot_all_generic_schedule_columns(connection) == before
```

增加序列、主键、schedule_id FK、索引/约束最终名称断言；当前模型 metadata/空库 SQL 只出现新物理表名。

- [ ] **Step 2: 运行并确认 0054 和新 ORM 映射不存在**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_models.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py -k "schedule or model"`

Expected: FAIL，head/模型仍使用旧物理名。

- [ ] **Step 3: 实现只负责命名的 0054**

upgrade 顺序固定：先 rename schedule 表，再 rename execution log 表，再修正 log 的 schedule FK、序列、索引和约束名称。不得在 0054 新增/删除业务列或回填数据。downgrade 完全反序，只做名称恢复：

```python
def upgrade() -> None:
    op.rename_table("geo_monitor_schedule", "geo_schedule")
    op.rename_table("geo_monitor_schedule_execution_log", "geo_schedule_execution_log")
    rename_schedule_database_objects(to_final=True)

def downgrade() -> None:
    rename_schedule_database_objects(to_final=False)
    op.rename_table("geo_schedule_execution_log", "geo_monitor_schedule_execution_log")
    op.rename_table("geo_schedule", "geo_monitor_schedule")
```

PostgreSQL 使用明确 `ALTER INDEX/CONSTRAINT ... RENAME TO ...`；SQLite roundtrip 使用 batch recreate，保留全部行和 ID。

- [ ] **Step 4: 将 Release B ORM 切到新物理表**

`GeoSchedule.__tablename__="geo_schedule"`；`GeoScheduleExecutionLog.__tablename__="geo_schedule_execution_log"`；`schedule_id` FK 改为 `geo_schedule.id`。旧兼容列仍映射，支持反向改名后部署 Release A commit；调度公共层和本任务修改到的调用方使用 `GeoSchedule*`，未触及调用方可继续通过 Release A 临时 alias 工作，Task 16 再一次性删除 alias 并完成全仓当前代码导入切换。

- [ ] **Step 5: 同步最终空库 SQL**

`scripts/init_geo_monitoring.sql` 的 schedule 两表、字段、默认值、检查约束、部分唯一/查询/清理索引与 0054 head 完全一致。只修改当前空库结构段，不批量改写历史迁移文本。

- [ ] **Step 6: 运行 Alembic 与模型验证**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_models.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py`

Run: `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`

Expected: pytest unit PASS；单一 head 为 `geo_monitoring_0054`；PostgreSQL roundtrip 可用时 PASS。

- [ ] **Step 7: Commit**

```bash
git add backend/alembic/versions/20260826_0054-geo_monitoring_0054_rename_unified_schedule_tables.py backend/app/models/schedule.py backend/alembic/env.py backend/tests/geo_monitoring/test_models.py backend/tests/test_migrations.py backend/tests/test_migration_roundtrip.py scripts/init_geo_monitoring.sql
git commit -m "feat: rename unified schedule tables"
```

### Task 16: 稳定观察后删除兼容列、fallback 与死代码

**Files:**
- Create: `backend/alembic/versions/20260826_0055-geo_monitoring_0055_drop_legacy_schedule_columns.py`
- Modify: `backend/app/models/schedule.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Modify: `backend/app/geo_monitoring/schemas.py:1084-1118`
- Modify: `backend/app/geo_monitoring/services/schedules.py`
- Modify: `backend/app/geo_monitoring/repositories/projects.py`
- Modify: `backend/app/geo_monitoring/services/project_overview.py`
- Modify: `backend/app/scheduler/trigger.py`
- Modify: `backend/app/scheduler/bootstrap.py`
- Modify: `backend/app/scheduler/executor.py`
- Modify: `backend/app/scheduler/platform_schedules.py`
- Modify: `backend/app/scheduler/migrate_legacy_schedule_settings.py`
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_nacos_config.py`
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/test_migration_roundtrip.py`
- Modify: `scripts/init_geo_monitoring.sql`
- Delete: `backend/app/scheduler/schedule_view.py`

**Interfaces:**
- Consumes: Gate B2 已满足、0054 最终物理表、通用列完整。
- Produces: `revision="geo_monitoring_0055"`；数据库不再有监测专用 schedule/log 兼容列；直接消费 `GeoSchedule` 通用字段；外部 schema 继续兼容。

- [ ] **Step 1: 写 cleanup 数据保护与 API 映射失败测试**

```python
def test_cleanup_removes_legacy_columns_but_preserves_api_fields(connection, client):
    upgrade_to("geo_monitoring_0055")
    assert "project_id" not in columns(connection, "geo_schedule")
    assert {"project_id", "run_id", "blocking_run_id"}.isdisjoint(
        columns(connection, "geo_schedule_execution_log")
    )
    response = client.get(f"/api/geo-monitoring/schedules/{project_schedule_id}").json()["data"]
    assert response["project_id"] == project_id
    log = client.get(f"/api/geo-monitoring/projects/{project_id}/schedule-execution-logs").json()["data"]["items"][0]
    assert log["run_id"] == monitor_run_id

def test_no_runtime_code_reads_legacy_columns_or_missed_time_helper():
    source = read_runtime_schedule_sources()
    assert "resolve_missed_fire_time" not in source
    assert "align_planned_fire_time" not in source
    assert "LegacyCompatibleScheduleView" not in source
```

再断言旧六个触发 Settings 键从模型、Nacos allowlist、`.env.example` 当前配置段消失；`SCHEDULER_POLL_SECONDS`、执行租约、日志保留和所有业务内部参数仍保留。

- [ ] **Step 2: 运行并确认兼容列/fallback 仍存在**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py backend\tests\scheduler backend\tests\test_config.py backend\tests\test_nacos_config.py -k "schedule or scheduler or work_citation"`

Expected: FAIL，0055 不存在且运行时代码仍读旧列。

- [ ] **Step 3: 实现 0055 可审计列清理**

upgrade 前验证：所有 project schedule 的 `scope_id` 非空；所有旧 `project_id` 与 `scope_id` 一致；所有非空 `run_id/blocking_run_id` 已正确映射到 `subject_*/blocking_subject_*`。任一不一致即拒绝。通过后删除 schedule `project_id` 和 execution log 的 `project_id/run_id/blocking_run_id`；更新空库 SQL。

downgrade 只重建可空兼容列并从通用列确定性回填：project scope 回填 `project_id`；`subject_type=monitor_run` 回填 `run_id`；`blocking_subject_type=monitor_run` 回填 `blocking_run_id`。全局与其他 subject 类型保持 NULL，不删除通用数据。

- [ ] **Step 4: 删除 runtime fallback 并保持外部旧字段**

把 `LegacyCompatibleScheduleView` 替换为 `ScheduleConfigView.from_model(row)`，该构造只复制通用字段，不提供旧列 fallback；类放在 `trigger.py`。删除 `schedule_view.py`。项目 API 输出通过显式 adapter：

```python
def project_schedule_out(schedule: GeoSchedule) -> ScheduleOut:
    return ScheduleOut(
        id=schedule.id,
        project_id=require_project_scope_id(schedule),
        name=schedule.name,
        cron_expr=cast(str, schedule.cron_expr),
        timezone=cast(str, schedule.timezone),
        enabled=schedule.enabled,
        misfire_policy=schedule.misfire_policy,
        next_run_at=schedule.next_run_at,
        last_run_at=schedule.last_run_at,
        created_at=schedule.created_at,
        updated_at=schedule.updated_at,
    )

def project_execution_log_out(log: GeoScheduleExecutionLog) -> ScheduleExecutionLogOut:
    return ScheduleExecutionLogOut(
        id=log.id,
        schedule_id=log.schedule_id,
        project_id=cast(int, log.scope_id),
        planned_fire_time=log.planned_fire_time,
        actual_fire_time=log.actual_fire_time,
        finished_at=log.finished_at,
        status=log.status,
        skip_reason=log.skip_reason,
        run_id=int(log.subject_id) if log.subject_type == "monitor_run" and log.subject_id else None,
        blocking_run_id=int(log.blocking_subject_id) if log.blocking_subject_type == "monitor_run" and log.blocking_subject_id else None,
        idempotency_key=log.idempotency_key,
        error_code=log.error_code,
        error_message=log.error_message,
        details_json=log.details_json,
        created_at=log.created_at,
        updated_at=log.updated_at,
    )
```

- [ ] **Step 5: 删除监测专用公共执行死代码**

从 `schedules.py` 删除 `_iter_cron_fire_times`、`align_planned_fire_time`、`resolve_missed_fire_time`、`fire_schedule` 及旧日志 acquire/finish 实现；保留项目 CRUD、频次协调、预检、Actor MonitorRun 创建和手工触发。删除只覆盖这些死代码的测试；保留外部行为测试。

- [ ] **Step 6: 删除旧触发 Settings**

移除 `GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS`、`WORK_CITATION_PROJECTION_SCAN_SECONDS`、`WORK_CITATION_MAINTENANCE_ENABLED/HOUR/MINUTE/TIMEZONE`。领域内部保留 reconcile batch size、作品引用能力开关、维护 batch/max candidates 等执行参数。全仓断言运行时代码不再读取这些键；作品链接的下次维护边界只使用 Task 10 已加入 Actor 消息的 `maintenance_timezone`。`platform_schedules.py` 的 create-missing fallback 改用已确认的静态默认值；平台行之后只由 CLI 的已落库值控制时间。final CLI 不再读取已删除键，`migrate-legacy` 模式在 0055 应用中返回明确“Release A 已完成”的非零错误，`create-missing` 和 `legacy-rollback` 仍可用。

- [ ] **Step 7: 更新全部导入到最终类名**

应用和当前测试统一从 `app.models.schedule` 导入 `GeoSchedule` / `GeoScheduleExecutionLog`；`geo_monitoring.models` 不再 re-export `MonitorSchedule*`。历史 migration 源码文本不修改。

- [ ] **Step 8: 运行 cleanup 回归并提交**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler backend\tests\geo_monitoring\test_models.py backend\tests\test_config.py backend\tests\test_nacos_config.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py`

Expected: unit PASS；可用 PostgreSQL roundtrip PASS。

```bash
git add backend/alembic/versions/20260826_0055-geo_monitoring_0055_drop_legacy_schedule_columns.py backend/app/models/schedule.py backend/app/geo_monitoring/models.py backend/app/geo_monitoring/schemas.py backend/app/geo_monitoring/services/schedules.py backend/app/geo_monitoring/repositories/projects.py backend/app/geo_monitoring/services/project_overview.py backend/app/scheduler/trigger.py backend/app/scheduler/bootstrap.py backend/app/scheduler/executor.py backend/app/scheduler/platform_schedules.py backend/app/scheduler/migrate_legacy_schedule_settings.py backend/app/core/config.py .env.example backend/tests/test_config.py backend/tests/test_nacos_config.py backend/tests/test_migrations.py backend/tests/test_migration_roundtrip.py scripts/init_geo_monitoring.sql
git rm backend/app/scheduler/schedule_view.py
git commit -m "refactor: remove legacy schedule compatibility columns"
```

### Task 17: 活文档、发布演练与最终验证

**Files:**
- Create: `docs/change-notes/unified-geo-schedule.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/ER图.md`
- Modify: `docs/geo-monitor/数据流转说明.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `README.md`
- Modify: `.env.example`
- Verify only: `docs/API接口文档.md`
- Verify only: `docs/原型功能_API映射整合精简版.md`

**Interfaces:**
- Consumes: 最终代码行为、0055 head、Release A/B 演练结果。
- Produces: 监测 change-note、生成域功能变化记录、活文档与可复现验证证据；不直接修改功能分支上的监测总 API 文档和原型映射。

- [ ] **Step 1: 写监测 change-note**

`docs/change-notes/unified-geo-schedule.md` 必须包含：最终表名与 task type；项目 API schema 不变；`success=Broker 接收`、`run_id` 可短暂为空、Actor 回填；暂停/非活动周期日志改为 skipped；手工 trigger 不写通用日志；预检后竞态 no-op；平台任务权限；配置废弃；maintenance Worker/队列；expand-contract/回滚；专项测试和部署影响。

- [ ] **Step 2: 更新生命周期、ER 与数据流**

生命周期说明写清真实 `scheduled_run_time`、SUBMITTED/MISSED/MAX_INSTANCES、执行租约/unknown 恢复、monitor Actor 时序；ER 图使用 `geo_schedule` / `geo_schedule_execution_log` 的通用 scope/subject 关系且不画监测域外键；数据流把作品引用 60 秒/每日任务改为表控 Handler → `work_tracking` Actor，不再写“均不写 schedule 行”。

- [ ] **Step 3: 更新 GEO Generate 变化记录**

在 `FEATURE_CHANGES.md` 新增 2026-08-26 条目：优化分析、骨架日扫和 reconciliation 从 `main.py` 静态注册迁入统一表控；调度时间来源变化但领域幂等和 Actor 队列不变；列出专项验证命令。本跨域基础设施主题不新建 GEO Generate 产品主题目录。

- [ ] **Step 4: 执行 Release A 数据与回滚演练**

在隔离 PostgreSQL 演练库记录：升级 0052；旧列 INSERT；滚动期重复回填；平台 CLI `migrate-legacy` 两次幂等；启动同步；执行 `legacy-rollback` 后启用集合只剩项目 `monitor_run`；恢复旧 Scheduler 前无平台 enabled 行。记录数量、ID、日志关联和命令退出码，不运行真实业务 Actor。

- [ ] **Step 5: 执行 Release B 改名与回滚演练**

从 Release A 快照升级 0053/0054；核对行数、序列、约束、索引、FK；downgrade 0054 到 0053 反向改名并重新读取所有通用数据；再升级 0054；满足观察模拟后升级 0055 并验证兼容列映射。演练失败不得用 `docker compose down -v` 清库，使用专用迁移测试库重建机制。

- [ ] **Step 6: 运行 Scheduler 和跨域专项回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\scheduler`

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\skeleton backend\tests\geo_generate\test_optimization_analysis_actors.py`

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_subscription.py`

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\worker\test_schedule_tasks_actor.py backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py backend\tests\geo_monitoring\test_work_citation_projection_dispatch.py`

Expected: 全部 PASS；不发真实 Broker 网络请求。

- [ ] **Step 7: 运行配置、迁移与 Alembic 验证**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\test_nacos_config.py backend\tests\test_deployment_contract.py backend\tests\test_migrations.py backend\tests\test_migration_roundtrip.py`

Run: `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`

Run: `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`

Expected: pytest unit PASS；可用 PostgreSQL roundtrip PASS；Alembic 仅一个 `geo_monitoring_0055` head；离线 SQL 成功生成且包含 0052→0055 顺序。

- [ ] **Step 8: 运行风险匹配的完整后端回归**

Run: `backend\.venv\Scripts\python.exe -m pytest -q backend\tests`

Expected: PASS。若出现与本改动无关的既有失败，必须用干净基线复现并在交付报告列出原始命令、失败用例和对比证据，不能把专项通过表述为全量通过。

- [ ] **Step 9: 检查文档、敏感信息与最终 diff**

Run: `git diff --check`

Run: `rg -n "(Bearer[[:space:]]+[A-Za-z0-9._-]{20,}|api[_-]?key[[:space:]]*[:=][[:space:]]*['\"][^'\"]+|Authorization[[:space:]]*[:=][[:space:]]*['\"][^'\"]+)" backend/app backend/alembic docs/change-notes docs/geo-monitor README.md .env.example`

Run: `git status --short`

Expected: `git diff --check` 无输出；敏感扫描无新增真实凭证；状态只含本计划范围文件和用户原有未提交设计文档。若实现时仓库存在 `.codegraph/`，再按 AGENTS.md 执行 `codegraph status` → `codegraph sync` → `codegraph status`；当前制定计划时仓库无 `.codegraph/`，不初始化索引。

- [ ] **Step 10: 核对功能分支文档边界**

确认本分支没有修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`；change-note 已列出集成分支需要同步的 §2.12.1/§12 调度说明和原型覆盖。历史 revisions、归档 specs/plans/change-notes 的旧表名未批量改写。

- [ ] **Step 11: Commit**

```bash
git add docs/change-notes/unified-geo-schedule.md docs/geo-monitor/采集任务生命周期说明.md docs/geo-monitor/ER图.md docs/geo-monitor/数据流转说明.md docs/geo-generate/FEATURE_CHANGES.md README.md .env.example
git commit -m "docs: document unified schedule rollout"
```

---

## Spec Coverage Matrix

| 设计主题 | 实施任务 |
| --- | --- |
| 数据模型、索引、指纹、日志保留 | Tasks 1, 2, 5, 14, 15, 16 |
| Cron/Interval、misfire、真实计划时刻 | Tasks 2, 4, 6, 11 |
| Handler 注册、安全 payload、Broker 分类 | Tasks 3, 6, 8, 9, 10 |
| 同步、next_run_at、启动前 pending Job、稳定零写 | Tasks 2, 11 |
| 幂等、租约、失败重试、unknown 恢复、列所有权 | Tasks 5, 6, 8 |
| 项目 API、monitor_frequency、租户和平台 404 | Task 7 |
| MonitorRun Actor 化与观察语义 | Task 8 |
| 优化/骨架/竞争及维护任务迁移 | Tasks 9, 10, 12 |
| Settings/Nacos 单一事实来源与 Worker 队列 | Tasks 10, 13, 16 |
| expand-contract、CLI、改名、回滚和 cleanup | Tasks 1, 12, 14, 15, 16, 17 |
| 文档、验收、敏感信息和发布门 | Task 17 |

## Integration Checkpoints

- Tasks 1–5 完成后：公共 schema、Trigger、注册表、时刻交接和租约存储可独立测试，但生产行为尚未切换。
- Tasks 6–13 完成后：形成可部署的 Release A commit；必须完成 Gate A0/A1/A2 才能继续生产 contract。
- Tasks 14–15 完成后：形成 Release B contract commit；必须在写入停止窗口升级，并保留 0054 反向改名演练记录。
- Task 16 只能在 Gate B2 后部署；Task 17 的完整回归、文档和发布证据是最终完成条件。
