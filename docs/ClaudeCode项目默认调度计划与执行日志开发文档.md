# Project Default Schedules and Execution Logs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 创建项目完成后自动生成周一 00:00 与周四 00:00 两个默认监测调度，并在每次调度触发时记录可排查的执行日志；若同项目已有监测运行未结束，则本次调度跳过且留痕。

**Architecture:** 复用现有 `MonitorSchedule + APScheduler` 链路，不新建第二套调度系统。项目创建事务内写入两条默认 `geo_monitor_schedule` 记录；调度执行时通过幂等键、事务锁和同项目运行中检查决定创建 Run、跳过或记录失败。

**Tech Stack:** Python, FastAPI, SQLAlchemy 2.0, Alembic, APScheduler, PostgreSQL advisory lock, pytest.

---

## 执行前置规则

- 当前 worktree 必须是 `D:\workspace\GEO-Platform\.worktrees\geo-scheduler-runflow`。
- 当前分支必须是 `feat/geo-scheduler-runflow`。
- 后端命令必须使用 `backend\.venv\Scripts\python.exe` 或 `backend\.venv\Scripts\alembic.exe`。
- 中文文档和命令输出按 UTF-8 处理。
- 代码改动前先写失败测试；完成前运行验收命令。
- 功能分支不得直接修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`，本任务使用 `docs/change-notes/` 记录接口与行为变化。
- 本计划不自动给历史项目补默认调度；只影响新创建项目。历史项目如需补齐，另做人工确认的 backfill 脚本。

## 业务口径

- 业务最终确认含义是“周日/周三 24:00”，执行前将 cron 改成：
  - 周四：`0 0 * * thu`
  - 周一：`0 0 * * mon`
- 默认调度时区固定为 `Asia/Shanghai`。
- 默认 misfire 策略沿用现有默认值 `fire_once`。
- 同项目已有运行中 Run 时，本次调度不创建新 Run，记录日志状态 `skipped`，跳过原因为 `running_run_exists`。
- 运行中 Run 状态集合：`pending`, `collecting`, `analyzing`, `reporting`。
- Run 终态集合：`completed`, `partial_success`, `failed`, `cancelled`。

## 现有代码入口

- 项目创建服务：`backend/app/geo_monitoring/services/projects.py`
- 调度服务：`backend/app/geo_monitoring/services/schedules.py`
- 调度 API：`backend/app/geo_monitoring/api/schedules.py`
- 调度器任务同步：`backend/app/scheduler/jobs.py`
- 业务模型：`backend/app/geo_monitoring/models.py`
- 调度测试：`backend/tests/scheduler/test_schedules_service.py`
- 调度器测试：`backend/tests/scheduler/test_schedule_jobs.py`
- 项目 API 测试：`backend/tests/geo_monitoring/test_projects.py`
- 项目 setup API 测试：`backend/tests/geo_monitoring/test_project_setup_api.py`
- Alembic 版本目录：`backend/alembic/versions/`
- 当前最新迁移：`geo_monitoring_0017`

## 新增与修改文件

- Modify: `backend/app/geo_monitoring/models.py`
  - 新增 `MonitorScheduleExecutionLog` ORM。
- Modify: `backend/app/geo_monitoring/schemas.py`
  - 新增 `ScheduleExecutionLogOut`，可选新增日志分页响应使用。
- Modify: `backend/app/geo_monitoring/services/schedules.py`
  - 新增默认调度 helper。
  - 新增调度执行日志写入与状态流转。
  - 新增同项目运行中检查。
- Modify: `backend/app/geo_monitoring/services/projects.py`
  - 在 `create_project()` 和 `setup_project()` 中创建默认调度。
- Modify: `backend/app/geo_monitoring/api/schedules.py`
  - 新增项目调度执行日志查询接口。
- Create: `backend/alembic/versions/20260706_0018-geo_monitoring_0018_schedule_execution_log.py`
  - 创建 `geo_monitor_schedule_execution_log` 表和索引。
- Modify: `backend/tests/scheduler/test_schedules_service.py`
  - 覆盖默认调度、跳过、成功、失败、幂等日志。
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`
  - 覆盖 APScheduler 触发后的日志结果。
- Modify: `backend/tests/geo_monitoring/test_projects.py`
  - 覆盖普通项目创建自动生成默认调度。
- Modify: `backend/tests/geo_monitoring/test_project_setup_api.py`
  - 覆盖一步创建项目自动生成默认调度。
- Modify: `backend/tests/test_migrations.py`
  - 覆盖新 migration 创建表、索引、约束。
- Modify: `backend/tests/test_migration_roundtrip.py`
  - 覆盖 PostgreSQL roundtrip。
- Create: `docs/change-notes/scheduler-default-project-schedules.md`
  - 记录接口、行为与日志表变化。

---

### Task 1: 写默认调度创建的失败测试

**Files:**
- Modify: `backend/tests/geo_monitoring/test_projects.py`
- Modify: `backend/tests/geo_monitoring/test_project_setup_api.py`

- [ ] **Step 1: 在普通项目创建测试文件中新增断言**

在 `backend/tests/geo_monitoring/test_projects.py` 增加测试：

```python
from sqlalchemy import select

from app.geo_monitoring.models import MonitorSchedule


def test_create_project_creates_default_weekly_schedules(client, session_factory):
    response = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "默认调度项目", "industry": "文旅"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    project_id = body["data"]["id"]

    with session_factory() as db:
        schedules = list(
            db.execute(
                select(MonitorSchedule)
                .where(
                    MonitorSchedule.project_id == project_id,
                    MonitorSchedule.is_deleted.is_(False),
                )
                .order_by(MonitorSchedule.name)
            )
            .scalars()
            .all()
        )

    assert [(item.name, item.cron_expr, item.timezone, item.enabled) for item in schedules] == [
        ("默认周三零点监测", "0 0 * * wed", "Asia/Shanghai", True),
        ("默认周日零点监测", "0 0 * * sun", "Asia/Shanghai", True),
    ]
    assert all(item.next_run_at is not None for item in schedules)
```

- [ ] **Step 2: 在一步创建项目测试文件中新增断言**

在 `backend/tests/geo_monitoring/test_project_setup_api.py` 增加测试。若文件中已有创建 setup 的 fixture，复用现有 fixture；没有则使用下面的最小请求体，并按现有 schema 字段名调整导入和 payload 位置：

```python
from sqlalchemy import select

from app.geo_monitoring.models import MonitorSchedule


def test_setup_project_creates_default_weekly_schedules(client, session_factory):
    payload = {
        "project": {
            "project_name": "一步创建默认调度项目",
            "industry": "文旅",
        },
        "monitor_setup": {
            "brand": {
                "brand_name": "测试品牌",
                "brand_type": "target",
            },
            "competitors": [],
            "core_keywords": [],
            "prompt_set": {
                "set_name": "默认问题集",
                "version_no": "v1",
                "prompts": [
                    {
                        "prompt_code": "DEFAULT_SCHEDULE_PROMPT_001",
                        "prompt_text": "测试品牌怎么样？",
                    }
                ],
            },
            "activate_prompt_set": True,
        },
        "run_after_create": False,
    }
    response = client.post("/api/geo-monitoring/projects/setup", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    project_id = body["data"]["project"]["id"]

    with session_factory() as db:
        schedules = list(
            db.execute(
                select(MonitorSchedule)
                .where(
                    MonitorSchedule.project_id == project_id,
                    MonitorSchedule.is_deleted.is_(False),
                )
                .order_by(MonitorSchedule.name)
            )
            .scalars()
            .all()
        )

    assert [(item.name, item.cron_expr) for item in schedules] == [
        ("默认周三零点监测", "0 0 * * wed"),
        ("默认周日零点监测", "0 0 * * sun"),
    ]
```

- [ ] **Step 3: 运行失败测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_projects.py::test_create_project_creates_default_weekly_schedules backend\tests\geo_monitoring\test_project_setup_api.py::test_setup_project_creates_default_weekly_schedules
```

Expected:

- 两个测试失败。
- 普通项目创建测试失败原因是查不到默认调度。
- setup 测试如因 payload 与现有 schema 不一致失败，先查看同文件已有成功用例，调整 payload 后再次确认失败点变成查不到默认调度。

---

### Task 2: 实现项目创建后默认调度

**Files:**
- Modify: `backend/app/geo_monitoring/services/schedules.py`
- Modify: `backend/app/geo_monitoring/services/projects.py`

- [ ] **Step 1: 在调度服务中新增默认调度常量和 helper**

在 `backend/app/geo_monitoring/services/schedules.py` 中加入：

```python
DEFAULT_PROJECT_SCHEDULES = (
    ("默认周三零点监测", "0 0 * * wed"),
    ("默认周日零点监测", "0 0 * * sun"),
)
DEFAULT_PROJECT_SCHEDULE_TIMEZONE = "Asia/Shanghai"


def ensure_default_project_schedules(
    db: Session,
    project_id: int,
    *,
    commit: bool = True,
) -> list[MonitorSchedule]:
    require_active_project(db, project_id)
    created: list[MonitorSchedule] = []
    existing_names = set(
        db.execute(
            select(MonitorSchedule.name).where(
                MonitorSchedule.project_id == project_id,
                MonitorSchedule.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    for name, cron_expr in DEFAULT_PROJECT_SCHEDULES:
        if name in existing_names:
            continue
        validate_cron_expr(cron_expr)
        get_zoneinfo(DEFAULT_PROJECT_SCHEDULE_TIMEZONE)
        schedule = MonitorSchedule(
            project_id=project_id,
            name=name,
            cron_expr=cron_expr,
            timezone=DEFAULT_PROJECT_SCHEDULE_TIMEZONE,
            enabled=True,
            misfire_policy="fire_once",
            next_run_at=to_store(
                compute_next_fire_time(
                    cron_expr,
                    DEFAULT_PROJECT_SCHEDULE_TIMEZONE,
                )
            ),
        )
        db.add(schedule)
        created.append(schedule)
    if commit:
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise BusinessException(
                message="同一项目下调度名称已存在",
                code=40904,
                status_code=409,
            ) from exc
        for schedule in created:
            db.refresh(schedule)
    else:
        db.flush()
    return created
```

- [ ] **Step 2: 在普通项目创建入口调用 helper**

在 `backend/app/geo_monitoring/services/projects.py` 的 `create_project()` 中改为事务式创建：

```python
def create_project(db: Session, payload: ProjectCreate) -> MonitorProject:
    from app.geo_monitoring.services import schedules as schedule_service

    project = MonitorProject(**payload.model_dump(), status="active")
    stamp_tenant_fields(project)
    try:
        project_repo.add(db, project)
        db.flush()
        schedule_service.ensure_default_project_schedules(
            db,
            project.id,
            commit=False,
        )
        db.commit()
        db.refresh(project)
    except Exception:
        db.rollback()
        raise
    return project
```

- [ ] **Step 3: 在一步创建项目入口调用 helper**

在 `setup_project()` 的同一个事务中、`project` 已 `flush()` 后调用：

```python
        schedule_service.ensure_default_project_schedules(
            db,
            project.id,
            commit=False,
        )
```

为避免顶部循环导入，在函数内部已有 lazy import 的区域增加：

```python
    from app.geo_monitoring.services import schedules as schedule_service
```

- [ ] **Step 4: 运行 Task 1 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_projects.py::test_create_project_creates_default_weekly_schedules backend\tests\geo_monitoring\test_project_setup_api.py::test_setup_project_creates_default_weekly_schedules
```

Expected: PASS.

---

### Task 3: 写调度执行日志 migration 的失败测试

**Files:**
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/test_migration_roundtrip.py`

- [ ] **Step 1: 在 migration 文本测试中新增检查**

在 `backend/tests/test_migrations.py` 中新增 helper 和测试：

```python
SCHEDULE_EXECUTION_LOG_NAME = (
    "20260706_0018-geo_monitoring_0018_schedule_execution_log.py"
)


def _schedule_execution_log_migration_text() -> str:
    return _migration_text(SCHEDULE_EXECUTION_LOG_NAME)


def test_schedule_execution_log_revision_extends_latest_revision():
    migration = _schedule_execution_log_migration_text()

    assert 'revision = "geo_monitoring_0018"' in migration
    assert 'down_revision = "geo_monitoring_0017"' in migration


def test_schedule_execution_log_revision_creates_log_table():
    migration = _schedule_execution_log_migration_text()

    assert '"geo_monitor_schedule_execution_log"' in migration
    for name in {
        "ck_geo_schedule_execution_log_status",
        "uq_geo_schedule_execution_log_idempotency_key",
        "ix_geo_schedule_execution_log_project_planned",
        "ix_geo_schedule_execution_log_schedule_planned",
        "ix_geo_schedule_execution_log_status",
    }:
        assert name in migration
```

如果当前文件 helper 名不是 `_migration_text`，使用文件中已有的读取 migration 文本 helper 名称。

- [ ] **Step 2: 在 PostgreSQL roundtrip 测试中新增检查**

在 `backend/tests/test_migration_roundtrip.py` 中新增：

```python
def test_schedule_execution_log_migration_roundtrip_on_postgresql(postgres_database_url):
    database_url = postgres_database_url
    upgrade_to(database_url, "geo_monitoring_0018")
    assert table_exists(database_url, "geo_monitor_schedule_execution_log")

    downgrade_to(database_url, "geo_monitoring_0017")
    assert not table_exists(database_url, "geo_monitor_schedule_execution_log")

    upgrade_to(database_url, "head")
    assert table_exists(database_url, "geo_monitor_schedule_execution_log")
```

如果当前文件使用的 fixture 或 helper 名称不同，按文件已有 roundtrip 测试同名模式替换。

- [ ] **Step 3: 运行失败测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_migrations.py::test_schedule_execution_log_revision_extends_latest_revision backend\tests\test_migrations.py::test_schedule_execution_log_revision_creates_log_table
```

Expected: FAIL，原因是 migration 文件不存在。

---

### Task 4: 新增调度执行日志模型和 migration

**Files:**
- Modify: `backend/app/geo_monitoring/models.py`
- Create: `backend/alembic/versions/20260706_0018-geo_monitoring_0018_schedule_execution_log.py`

- [ ] **Step 1: 新增 ORM 模型**

在 `MonitorSchedule` 后、`ProjectDraft` 前新增：

```python
class MonitorScheduleExecutionLog(BaseModel):
    __tablename__ = "geo_monitor_schedule_execution_log"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_geo_schedule_execution_log_idempotency_key",
        ),
        CheckConstraint(
            "status IN ('started', 'success', 'skipped', 'failed')",
            name="ck_geo_schedule_execution_log_status",
        ),
        Index(
            "ix_geo_schedule_execution_log_project_planned",
            "project_id",
            "planned_fire_time",
        ),
        Index(
            "ix_geo_schedule_execution_log_schedule_planned",
            "schedule_id",
            "planned_fire_time",
        ),
        Index("ix_geo_schedule_execution_log_status", "status", "created_at"),
    )

    schedule_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_schedule.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    planned_fire_time: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    actual_fire_time: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        default="started",
        server_default="started",
        nullable=False,
    )
    skip_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="SET NULL"),
        nullable=True,
    )
    blocking_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[dict] = mapped_column(
        JSON_VALUE,
        default=dict,
        server_default=text("'{}'"),
        nullable=False,
    )
```

- [ ] **Step 2: 创建 Alembic migration**

新建 `backend/alembic/versions/20260706_0018-geo_monitoring_0018_schedule_execution_log.py`：

```python
"""Add schedule execution log table."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

try:
    from sqlalchemy.dialects import postgresql
except ImportError:  # pragma: no cover
    postgresql = None

revision = "geo_monitoring_0018"
down_revision = "geo_monitoring_0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.TypeEngine:
    if op.get_context().dialect.name == "postgresql" and postgresql is not None:
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "geo_monitor_schedule_execution_log",
        sa.Column("schedule_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("planned_fire_time", sa.DateTime(), nullable=False),
        sa.Column("actual_fire_time", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="started", nullable=False),
        sa.Column("skip_reason", sa.String(length=64), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column("blocking_run_id", sa.BigInteger(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("details_json", _json_type(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "status IN ('started', 'success', 'skipped', 'failed')",
            name="ck_geo_schedule_execution_log_status",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["geo_monitor_project.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["geo_monitor_run.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["schedule_id"],
            ["geo_monitor_schedule.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_geo_schedule_execution_log_idempotency_key",
        ),
    )
    op.create_index(
        "ix_geo_schedule_execution_log_project_planned",
        "geo_monitor_schedule_execution_log",
        ["project_id", "planned_fire_time"],
    )
    op.create_index(
        "ix_geo_schedule_execution_log_schedule_planned",
        "geo_monitor_schedule_execution_log",
        ["schedule_id", "planned_fire_time"],
    )
    op.create_index(
        "ix_geo_schedule_execution_log_status",
        "geo_monitor_schedule_execution_log",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_schedule_execution_log_status",
        table_name="geo_monitor_schedule_execution_log",
    )
    op.drop_index(
        "ix_geo_schedule_execution_log_schedule_planned",
        table_name="geo_monitor_schedule_execution_log",
    )
    op.drop_index(
        "ix_geo_schedule_execution_log_project_planned",
        table_name="geo_monitor_schedule_execution_log",
    )
    op.drop_table("geo_monitor_schedule_execution_log")
```

- [ ] **Step 3: 运行 migration 文本测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_migrations.py::test_schedule_execution_log_revision_extends_latest_revision backend\tests\test_migrations.py::test_schedule_execution_log_revision_creates_log_table
```

Expected: PASS.

---

### Task 5: 写调度执行跳过与日志失败测试

**Files:**
- Modify: `backend/tests/scheduler/test_schedules_service.py`

- [ ] **Step 1: 导入新增模型**

调整导入：

```python
from app.geo_monitoring.models import MonitorRun, MonitorSchedule, MonitorScheduleExecutionLog
```

- [ ] **Step 2: 新增“有运行中任务则跳过”测试**

```python
def test_fire_schedule_skips_when_project_has_running_run(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    running_run = MonitorRun(
        run_no="RUNNING-SCHEDULE-BLOCKER",
        project_id=schedule_setup["project_id"],
        prompt_set_id=schedule_setup["prompt_set_id"],
        prompt_set_version="v1",
        trigger_type="manual",
        status="collecting",
        collection_status="running",
        analysis_status="skipped",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["deepseek"],
        expected_query_count=1,
        total_tasks=1,
    )
    db.add(running_run)
    db.commit()

    planned = schedule_service.as_utc(schedule.next_run_at)
    result = schedule_service.fire_schedule(db, schedule.id, planned)

    assert result is None
    logs = list(
        db.execute(
            select(MonitorScheduleExecutionLog).where(
                MonitorScheduleExecutionLog.schedule_id == schedule.id
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].status == "skipped"
    assert logs[0].skip_reason == "running_run_exists"
    assert logs[0].blocking_run_id == running_run.id
    assert logs[0].run_id is None
    db.refresh(schedule)
    assert schedule.next_run_at is not None
    assert schedule.next_run_at > schedule.last_run_at if schedule.last_run_at else True
```

- [ ] **Step 3: 新增“成功执行写日志”测试**

```python
def test_fire_schedule_writes_success_execution_log(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    run = schedule_service.fire_schedule(db, schedule.id, planned)

    log = db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.schedule_id == schedule.id
        )
    ).scalar_one()
    assert log.status == "success"
    assert log.run_id == run.id
    assert log.idempotency_key == run.result_json["schedule_idempotency_key"]
    assert log.finished_at is not None
```

- [ ] **Step 4: 新增“同一计划时间幂等不重复写日志”测试**

```python
def test_fire_schedule_reuses_execution_log_for_same_planned_time(db, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = schedule_service.as_utc(schedule.next_run_at)

    first = schedule_service.fire_schedule(db, schedule.id, planned)
    second = schedule_service.fire_schedule(db, schedule.id, planned)

    assert second.id == first.id
    logs = list(
        db.execute(
            select(MonitorScheduleExecutionLog).where(
                MonitorScheduleExecutionLog.schedule_id == schedule.id
            )
        )
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].status == "success"
```

- [ ] **Step 5: 运行失败测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_skips_when_project_has_running_run backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_writes_success_execution_log backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_reuses_execution_log_for_same_planned_time
```

Expected: FAIL，原因是 `MonitorScheduleExecutionLog` 或日志写入逻辑不存在。

---

### Task 6: 实现调度执行日志与运行中检查

**Files:**
- Modify: `backend/app/geo_monitoring/services/schedules.py`

- [ ] **Step 1: 新增状态常量**

在 `schedules.py` 中加入：

```python
RUNNING_RUN_STATUSES = ("pending", "collecting", "analyzing", "reporting")
```

- [ ] **Step 2: 新增日志和运行中查询 helper**

```python
def _find_running_project_run(db: Session, project_id: int) -> MonitorRun | None:
    return db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.status.in_(RUNNING_RUN_STATUSES),
        )
        .order_by(MonitorRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def _get_execution_log_by_key(
    db: Session,
    idempotency_key: str,
) -> MonitorScheduleExecutionLog | None:
    return db.execute(
        select(MonitorScheduleExecutionLog).where(
            MonitorScheduleExecutionLog.idempotency_key == idempotency_key,
            MonitorScheduleExecutionLog.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def _create_execution_log(
    db: Session,
    schedule: MonitorSchedule,
    *,
    idempotency_key: str,
    planned_fire_time: datetime,
) -> MonitorScheduleExecutionLog:
    log = MonitorScheduleExecutionLog(
        schedule_id=schedule.id,
        project_id=schedule.project_id,
        planned_fire_time=to_store(planned_fire_time),
        actual_fire_time=now_store(),
        status="started",
        idempotency_key=idempotency_key,
        details_json={},
    )
    db.add(log)
    db.flush()
    return log


def _finish_execution_log(
    log: MonitorScheduleExecutionLog,
    *,
    status: str,
    run_id: int | None = None,
    skip_reason: str | None = None,
    blocking_run_id: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    details_json: dict | None = None,
) -> None:
    log.status = status
    log.run_id = run_id
    log.skip_reason = skip_reason
    log.blocking_run_id = blocking_run_id
    log.error_code = error_code
    log.error_message = error_message
    log.details_json = details_json or log.details_json or {}
    log.finished_at = now_store()
```

确保文件顶部导入 `MonitorScheduleExecutionLog`。

- [ ] **Step 3: 新增跳过时推进 next_run_at 的 helper**

```python
def _advance_schedule_after_skip(schedule: MonitorSchedule) -> None:
    now_store_at = now_store()
    schedule.next_run_at = to_store(
        compute_next_fire_time(
            schedule.cron_expr,
            schedule.timezone,
            after=as_utc(now_store_at),
        )
    )
```

- [ ] **Step 4: 修改 `fire_schedule()`**

将 `fire_schedule()` 调整为：

```python
def fire_schedule(
    db: Session,
    schedule_id: int,
    planned_fire_time: datetime,
) -> MonitorRun | None:
    schedule = get_schedule(db, schedule_id)
    if not schedule.enabled:
        raise BusinessException(message="监测调度未启用", code=40053)
    project = require_active_project(db, schedule.project_id)
    require_monitoring_not_paused(project)
    normalized = align_planned_fire_time(schedule, planned_fire_time)
    idempotency_key = build_idempotency_key(schedule.id, normalized)
    existing = _find_run_by_idempotency_key(db, idempotency_key)
    if existing is not None:
        return existing
    existing_log = _get_execution_log_by_key(db, idempotency_key)
    if existing_log is not None and existing_log.status == "skipped":
        return None
    if not _try_acquire_schedule_lock(db, idempotency_key):
        existing = _find_run_by_idempotency_key(db, idempotency_key)
        if existing is not None:
            return existing
        raise BusinessException(message="调度触发正在处理中", code=40905, status_code=409)

    existing = _find_run_by_idempotency_key(db, idempotency_key)
    if existing is not None:
        return existing
    log = _get_execution_log_by_key(db, idempotency_key)
    if log is None:
        log = _create_execution_log(
            db,
            schedule,
            idempotency_key=idempotency_key,
            planned_fire_time=normalized,
        )
    elif log.status == "skipped":
        return None

    blocking_run = _find_running_project_run(db, schedule.project_id)
    if blocking_run is not None:
        _advance_schedule_after_skip(schedule)
        _finish_execution_log(
            log,
            status="skipped",
            skip_reason="running_run_exists",
            blocking_run_id=blocking_run.id,
            details_json={
                "blocking_run_status": blocking_run.status,
                "planned_fire_time": normalized.astimezone(timezone.utc).isoformat(),
            },
        )
        db.commit()
        return None

    try:
        run = _create_scheduled_run(
            db,
            schedule,
            idempotency_key=idempotency_key,
            planned_fire_time_utc=normalized,
            commit=False,
        )
        _finish_execution_log(log, status="success", run_id=run.id)
        db.commit()
        db.refresh(run)
        _start_collection(db, run.id)
        db.refresh(run)
        return run
    except Exception as exc:
        _finish_execution_log(
            log,
            status="failed",
            error_code=exc.__class__.__name__,
            error_message=str(exc),
        )
        db.commit()
        raise
```

- [ ] **Step 5: 修改 `_create_scheduled_run()` 支持事务外提交控制**

将签名改成：

```python
def _create_scheduled_run(
    db: Session,
    schedule: MonitorSchedule,
    *,
    idempotency_key: str,
    planned_fire_time_utc: datetime,
    commit: bool = True,
) -> MonitorRun:
```

在函数末尾替换原来的 `db.commit()`、`db.refresh(run)`、`_start_collection()` 为：

```python
    if commit:
        db.commit()
        db.refresh(run)
        _start_collection(db, run.id)
        db.refresh(run)
    else:
        db.flush()
    return run
```

保留 `trigger_schedule_now()` 现有行为，让它继续使用默认 `commit=True`。

- [ ] **Step 6: 运行 Task 5 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_skips_when_project_has_running_run backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_writes_success_execution_log backend\tests\scheduler\test_schedules_service.py::test_fire_schedule_reuses_execution_log_for_same_planned_time
```

Expected: PASS.

---

### Task 7: 新增调度日志查询接口

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/app/geo_monitoring/services/schedules.py`
- Modify: `backend/app/geo_monitoring/api/schedules.py`
- Modify: `backend/tests/scheduler/test_schedule_api.py`

- [ ] **Step 1: 写 API 失败测试**

在 `backend/tests/scheduler/test_schedule_api.py` 增加：

```python
def test_list_schedule_execution_logs(client, db, schedule_setup):
    project_id = schedule_setup["project_id"]
    schedule = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={"name": "日志计划", "cron_expr": "0 0 * * wed"},
    ).json()["data"]

    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/schedule-execution-logs"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["items"] == []
```

- [ ] **Step 2: 新增 schema**

在 `backend/app/geo_monitoring/schemas.py` 中增加：

```python
class ScheduleExecutionLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    schedule_id: int
    project_id: int
    planned_fire_time: datetime
    actual_fire_time: datetime
    finished_at: datetime | None
    status: str
    skip_reason: str | None
    run_id: int | None
    blocking_run_id: int | None
    idempotency_key: str
    error_code: str | None
    error_message: str | None
    details_json: dict
    created_at: datetime
    updated_at: datetime
```

- [ ] **Step 3: 新增 service list 函数**

在 `schedules.py` 中增加：

```python
def list_schedule_execution_logs(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
    schedule_id: int | None = None,
    status: str | None = None,
) -> tuple[list[MonitorScheduleExecutionLog], int]:
    require_active_project(db, project_id)
    conditions = [
        MonitorScheduleExecutionLog.project_id == project_id,
        MonitorScheduleExecutionLog.is_deleted.is_(False),
    ]
    if schedule_id is not None:
        conditions.append(MonitorScheduleExecutionLog.schedule_id == schedule_id)
    if status is not None:
        conditions.append(MonitorScheduleExecutionLog.status == status)
    total = db.scalar(
        select(func.count())
        .select_from(MonitorScheduleExecutionLog)
        .where(*conditions)
    ) or 0
    items = list(
        db.execute(
            select(MonitorScheduleExecutionLog)
            .where(*conditions)
            .order_by(MonitorScheduleExecutionLog.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total
```

- [ ] **Step 4: 新增 API endpoint**

在 `api/schedules.py` 导入 `ScheduleExecutionLogOut`，并新增：

```python
@router.get(
    "/projects/{project_id}/schedule-execution-logs",
    summary="分页查询项目调度执行日志",
)
def list_schedule_execution_logs(
    project_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    schedule_id: int | None = Query(None, ge=1),
    status: str | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    items, total = schedule_service.list_schedule_execution_logs(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
        schedule_id=schedule_id,
        status=status,
    )
    data = [
        ScheduleExecutionLogOut.model_validate(item).model_dump(mode="json")
        for item in items
    ]
    return paginate(data, total=total, page=page, page_size=page_size)
```

- [ ] **Step 5: 运行 API 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler\test_schedule_api.py::test_list_schedule_execution_logs
```

Expected: PASS.

---

### Task 8: 补 APScheduler 执行链路测试

**Files:**
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`

- [ ] **Step 1: 写执行器跳过测试**

新增：

```python
def test_execute_schedule_fire_skips_when_project_has_running_run(
    db,
    session_factory,
    schedule_setup,
):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    running_run = MonitorRun(
        run_no="RUNNING-SCHEDULER-JOB-BLOCKER",
        project_id=schedule_setup["project_id"],
        prompt_set_id=schedule_setup["prompt_set_id"],
        prompt_set_version="v1",
        trigger_type="manual",
        status="collecting",
        collection_status="running",
        analysis_status="skipped",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["deepseek"],
        expected_query_count=1,
        total_tasks=1,
    )
    db.add(running_run)
    db.commit()

    result = scheduler_jobs.execute_schedule_fire(
        schedule.id,
        session_factory=session_factory,
        planned_fire_time=schedule_service.as_utc(schedule.next_run_at),
    )

    assert result is None
```

确保文件导入 `MonitorRun`。

- [ ] **Step 2: 运行测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler\test_schedule_jobs.py::test_execute_schedule_fire_skips_when_project_has_running_run backend\tests\scheduler\test_schedule_jobs.py::test_execute_schedule_fire_is_idempotent
```

Expected: PASS.

---

### Task 9: 补文档变更片段

**Files:**
- Create: `docs/change-notes/scheduler-default-project-schedules.md`

- [ ] **Step 1: 新增 change-note**

创建文件：

```markdown
# Scheduler Default Project Schedules Change Note

## 变更范围

- 新项目创建后自动生成两个启用的默认监测调度：
  - `默认周三零点监测`: `0 0 * * wed`, `Asia/Shanghai`
  - `默认周日零点监测`: `0 0 * * sun`, `Asia/Shanghai`
- 调度触发前检查同项目是否存在运行中 Run。
- 若存在运行中 Run，本次调度跳过执行并记录执行日志。
- 新增项目调度执行日志查询接口。

## 新增接口

- `GET /api/geo-monitoring/projects/{project_id}/schedule-execution-logs`

查询参数：

- `page`: 页码，默认 `1`
- `page_size`: 每页数量，默认 `10`，最大 `100`
- `schedule_id`: 可选，按调度计划过滤
- `status`: 可选，按日志状态过滤，取值为 `started`、`success`、`skipped`、`failed`

响应字段：

- `id`
- `schedule_id`
- `project_id`
- `planned_fire_time`
- `actual_fire_time`
- `finished_at`
- `status`
- `skip_reason`
- `run_id`
- `blocking_run_id`
- `idempotency_key`
- `error_code`
- `error_message`
- `details_json`
- `created_at`
- `updated_at`

## 数据库变化

- 新增表：`geo_monitor_schedule_execution_log`
- 新增唯一约束：`uq_geo_schedule_execution_log_idempotency_key`
- 新增状态约束：`ck_geo_schedule_execution_log_status`
- 新增索引：
  - `ix_geo_schedule_execution_log_project_planned`
  - `ix_geo_schedule_execution_log_schedule_planned`
  - `ix_geo_schedule_execution_log_status`

## 行为变化

- 新建项目默认有两个调度计划。
- 已有历史项目不会通过 migration 自动补默认调度。
- 调度触发时，如果同项目存在 `pending`、`collecting`、`analyzing` 或 `reporting` 状态的 Run，则本次调度不创建新 Run。
- 跳过、成功和失败都会写入调度执行日志。

## 测试影响

- 需要同步更新调度 service、scheduler job、项目创建、项目 setup、migration 测试。
- 不访问真实第三方采集接口。
```

- [ ] **Step 2: 验证文件存在**

Run:

```powershell
Get-Content -Encoding UTF8 -Path docs\change-notes\scheduler-default-project-schedules.md
```

Expected: 能正常显示中文，无乱码。

---

### Task 10: 运行验收命令

**Files:**
- No file changes.

- [ ] **Step 1: 运行调度相关测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler
```

Expected: PASS.

- [ ] **Step 2: 运行项目创建相关测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_projects.py backend\tests\geo_monitoring\test_project_setup_api.py
```

Expected: PASS.

- [ ] **Step 3: 运行 migration 测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_migrations.py
```

Expected: PASS.

- [ ] **Step 4: 检查 Alembic head**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
```

Expected: 输出包含单一 head `geo_monitoring_0018`。

- [ ] **Step 5: 生成 Alembic SQL**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: SQL 能生成成功，包含 `CREATE TABLE geo_monitor_schedule_execution_log`。

- [ ] **Step 6: 运行必要回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring backend\tests\scheduler
```

Expected: PASS.

- [ ] **Step 7: 同步 CodeGraph**

Run:

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: `codegraph sync` 成功；如索引失败，在汇报中说明失败原因，但不推翻已通过的 pytest 与 Alembic 验证。

---

## 实现注意事项

- `_create_scheduled_run()` 当前会提交事务并启动采集；为了让日志和 Run 创建保持同一事务，需要加 `commit` 参数。
- `fire_schedule()` 在成功创建 Run 后，必须先提交日志和 Run，再调用 `_start_collection()`，避免外部采集入队发生在未提交事务之前。
- 跳过执行时不要调用 `_start_collection()`。
- 跳过执行也要推进 `next_run_at`，避免 scheduler 下次同步后反复处理同一过期触发点。
- 手动触发 `POST /schedules/{schedule_id}/trigger` 是否也要执行“同项目运行中检查”取决于业务口径。本计划建议沿用同一保护，因为手动触发本质也是调度触发；如果产品要求手动强制执行，需要在 API payload 中另行设计 `force=true`，不放入本任务。
- 如果 SQLite 测试环境对 JSON server default 表达式敏感，按现有 migration 的 JSON 字段写法统一调整。
- 如 `test_project_setup_api.py` 的 setup payload 与本计划示例不同，以该文件已有成功用例为准，测试目标保持“setup 创建后有两条默认调度”。

## 完成汇报模板

```markdown
已完成项目默认调度与执行日志开发。

主要变更：
- 新建项目自动生成周三/周日 00:00 默认调度。
- 调度执行前检查同项目运行中 Run，存在则跳过并记录原因。
- 新增 `geo_monitor_schedule_execution_log` 和执行日志查询接口。
- 补充调度、项目创建、migration 与文档变更片段。

验证：
- `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\scheduler`：PASS
- `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_projects.py backend\tests\geo_monitoring\test_project_setup_api.py`：PASS
- `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_migrations.py`：PASS
- `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`：PASS，单一 head `geo_monitoring_0018`
- `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql`：PASS
- `codegraph status && codegraph sync && codegraph status`：PASS
```
