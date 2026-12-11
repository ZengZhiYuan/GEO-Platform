"""Task 8/9：monitor_run 与表控业务 Handler 的投递测试。

Task 8 覆盖 monitor_run 的只读预检与 Actor 投递（设计 §8/§10）：项目暂停/
非活动跳过、同项目运行中 Run 跳过（含 Release A blocking_run_id 双写）与
预检通过后的 Broker 投递（success=Broker 接受）。

Task 9 覆盖优化分析、骨架分析/调和与竞争订阅四个业务 Handler 只投递既有
领域 Actor：details 携带队列名；竞争订阅按计划触发时刻（非实际 Handler
开始时间）计算上一自然周并传给 Actor。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services import schedules as schedule_service
from app.models.schedule import GeoScheduleExecutionLog
from app.scheduler.handlers.monitoring import handle_monitor_run
from app.scheduler.handlers.reports import handle_competitive_subscription
from app.scheduler.task_registry import (
    CompetitiveSubscriptionPayload,
    EmptyPayload,
    ScheduleTaskContext,
    TaskRegistry,
    register_business_task_definitions,
)
from app.worker.actors import optimization_analysis as opt_actor
from app.worker.actors import skeleton_analysis as skeleton_actor
from app.worker.actors.report import run_competitive_subscription_batch
from app.worker.actors.schedule_tasks import run_scheduled_monitor

#: 稳定计划触发时刻（UTC）。
PLANNED = datetime(2026, 8, 26, 12, 0, 0, tzinfo=timezone.utc)


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


def _create_schedule(db, project_id):
    return schedule_service.create_schedule(
        db,
        project_id,
        ScheduleCreate(
            name="hourly",
            cron_expr="0 * * * *",
            timezone="UTC",
            enabled=True,
            misfire_policy="fire_once",
        ),
    )


def _monitor_context(project_id: int, schedule_id: int, execution_log_id: int) -> ScheduleTaskContext:
    return ScheduleTaskContext(
        schedule_id=schedule_id,
        execution_log_id=execution_log_id,
        schedule_code=None,
        task_type="monitor_run",
        scope_type="project",
        scope_id=project_id,
        planned_fire_time=PLANNED,
        schedule_timezone="UTC",
        payload=EmptyPayload(),
    )


def _started_log(db, schedule_id: int, project_id: int) -> GeoScheduleExecutionLog:
    log = GeoScheduleExecutionLog(
        schedule_id=schedule_id,
        planned_fire_time=PLANNED,
        actual_fire_time=PLANNED,
        status="started",
        idempotency_key=schedule_service.build_idempotency_key(schedule_id, PLANNED),
        attempt_count=1,
        scope_type="project",
        scope_id=project_id,
    )
    db.add(log)
    db.commit()
    return log


def _running_run(project_id: int, prompt_set_id: int) -> MonitorRun:
    return MonitorRun(
        run_no="RUN-SCHEDULE-BLOCKER",
        project_id=project_id,
        prompt_set_id=prompt_set_id,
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


class ActorSpy:
    """替换 run_scheduled_monitor.send，记录投递调用。"""

    def __init__(self, monkeypatch) -> None:
        self.calls = 0
        self.args: list[tuple] = []

        def spy(*args):
            self.calls += 1
            self.args.append(args)

        monkeypatch.setattr(run_scheduled_monitor, "send", spy)


@pytest.fixture
def actor_spy(monkeypatch) -> ActorSpy:
    return ActorSpy(monkeypatch)


@pytest.mark.parametrize(
    "project_state,reason",
    [
        ("paused", "project_paused"),
        ("disabled", "project_inactive"),
    ],
)
def test_monitor_handler_skips_project_state_without_dispatch(
    project_state, reason, actor_spy, db, session_factory, schedule_setup
):
    project_id = schedule_setup["project_id"]
    schedule = _create_schedule(db, project_id)
    log = _started_log(db, schedule.id, project_id)
    with session_factory() as inner:
        project = inner.get(MonitorProject, project_id)
        if project_state == "paused":
            project.monitoring_paused = True
        else:
            # status 列合法值：active / disabled / archived（ck_geo_monitor_project_status）
            project.status = "disabled"
        inner.commit()

    result = handle_monitor_run(
        _monitor_context(project_id, schedule.id, log.id),
        session_factory=session_factory,
    )

    assert (result.status, result.skip_reason, actor_spy.calls) == (
        "skipped",
        reason,
        0,
    )


def test_monitor_handler_preserves_running_run_skip(
    actor_spy, db, session_factory, schedule_setup
):
    project_id = schedule_setup["project_id"]
    schedule = _create_schedule(db, project_id)
    log = _started_log(db, schedule.id, project_id)
    running_run = _running_run(project_id, schedule_setup["prompt_set"]["id"])
    db.add(running_run)
    db.commit()

    result = handle_monitor_run(
        _monitor_context(project_id, schedule.id, log.id),
        session_factory=session_factory,
    )

    assert result.skip_reason == "running_run_exists"
    assert result.blocking_subject_type == "monitor_run"
    assert result.blocking_subject_id == str(running_run.id)
    assert actor_spy.calls == 0
    # Task 16（0054 后）：Handler 不再写日志行，blocking 引用只经返回结果
    # 由 Executor 单点回填 blocking_subject_*
    with session_factory() as inner:
        stored = inner.get(GeoScheduleExecutionLog, log.id)
        assert stored.blocking_subject_type is None
        assert stored.blocking_subject_id is None


def test_monitor_handler_dispatches_to_collection_actor(
    actor_spy, db, session_factory, schedule_setup
):
    project_id = schedule_setup["project_id"]
    schedule = _create_schedule(db, project_id)
    log = _started_log(db, schedule.id, project_id)

    result = handle_monitor_run(
        _monitor_context(project_id, schedule.id, log.id),
        session_factory=session_factory,
    )

    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "collection"}
    assert actor_spy.calls == 1
    assert actor_spy.args[0] == (
        schedule.id,
        log.id,
        PLANNED.astimezone(timezone.utc).isoformat(),
    )


# ---------- Task 9：表控业务 Handler 只投递既有领域 Actor ----------


class HandlerActorSpy:
    """替换领域 Actor 的 send，记录投递调用（calls 计数 + 最近一次 args）。"""

    def __init__(self, monkeypatch, actor) -> None:
        self.calls = 0
        self.args: tuple | None = None

        def spy(*args, **kwargs):
            self.calls += 1
            self.args = args

        monkeypatch.setattr(actor, "send", spy)


def global_context(
    task_type: str, *, planned: datetime = PLANNED
) -> ScheduleTaskContext:
    """global scope 业务任务上下文；competitive 使用注册表固定 payload。"""
    payload = (
        CompetitiveSubscriptionPayload()
        if task_type == "competitive_subscription"
        else EmptyPayload()
    )
    return ScheduleTaskContext(
        schedule_id=1,
        execution_log_id=1,
        schedule_code=None,
        task_type=task_type,
        scope_type="global",
        scope_id=None,
        planned_fire_time=planned,
        schedule_timezone="Asia/Shanghai",
        payload=payload,
    )


_business_registry: TaskRegistry | None = None


def resolve_handler(task_type: str):
    """从注册的业务 TaskDefinition 解析 Handler（表控注册，设计 §8）。"""
    global _business_registry
    if _business_registry is None:
        registry = TaskRegistry()
        register_business_task_definitions(registry)
        _business_registry = registry
    return _business_registry._definitions[task_type].execute


@pytest.fixture
def actor_spies(monkeypatch) -> dict[str, HandlerActorSpy]:
    """四个业务 Actor 的 send spy（key 为 task_type）。"""
    return {
        "optimization_analysis": HandlerActorSpy(
            monkeypatch, opt_actor.run_optimization_analysis_batch
        ),
        "skeleton_analysis": HandlerActorSpy(
            monkeypatch, skeleton_actor.run_skeleton_analysis_batch
        ),
        "skeleton_reconciliation": HandlerActorSpy(
            monkeypatch, skeleton_actor.reconcile_skeleton_tasks
        ),
        "competitive_subscription": HandlerActorSpy(
            monkeypatch, run_competitive_subscription_batch
        ),
    }


@pytest.fixture
def report_actor_spy(monkeypatch) -> HandlerActorSpy:
    return HandlerActorSpy(monkeypatch, run_competitive_subscription_batch)


@pytest.mark.parametrize("task_type,queue", [
    ("optimization_analysis", "optimization_analysis"),
    ("skeleton_analysis", "skeleton_analysis"),
    ("skeleton_reconciliation", "skeleton_analysis"),
])
def test_geo_generate_handler_dispatches_existing_actor(
    task_type, queue, actor_spies, session_factory
):
    result = resolve_handler(task_type)(
        global_context(task_type), session_factory=session_factory
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": queue}
    assert actor_spies[task_type].calls == 1


def test_competitive_handler_uses_planned_time_for_previous_week(
    report_actor_spy, session_factory
):
    context = global_context(
        "competitive_subscription", planned=utc(2026, 8, 31, 23, 0)
    )
    handle_competitive_subscription(context, session_factory=session_factory)
    assert report_actor_spy.args == (
        "weekly",
        "2026-08-24T00:00:00+08:00",
        "2026-08-31T00:00:00+08:00",
        1,
    )


# ---------------------------------------------------------------------------
# Task 10：系统维护 Handler 只投递 Worker，不执行重 service/外部 HTTP/LLM
# ---------------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402

from app.scheduler.handlers.maintenance import (  # noqa: E402
    handle_failed_collection_backfill,
    handle_fact_integrity_audit,
    handle_llm_failure_log_purge,
    handle_projection_recovery,
    handle_schedule_execution_log_purge,
    handle_work_citation_daily_maintenance,
)


class _SqlSpy:
    """SQL 捕获：监听 test engine 的 before_cursor_execute。

    ``has_unbounded_fact_scan`` 只在缺少 LIMIT 的 monitor_run SELECT 时
    为 True（Handler 候选预检必须带 LIMIT 1，禁止无界事实巡检）。
    """

    def __init__(self, captured: list[str]) -> None:
        self._captured = captured

    @property
    def statements(self) -> list[str]:
        return list(self._captured)

    @property
    def has_unbounded_fact_scan(self) -> bool:
        return any(
            "select" in sql
            and "monitor_run" in sql
            and " limit " not in sql
            for sql in self._captured
        )


@pytest.fixture
def sql_spy(db) -> _SqlSpy:
    from sqlalchemy import event

    engine = db.get_bind()
    captured: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _context, _many) -> None:
        captured.append(str(statement).lower())

    event.listen(engine, "before_cursor_execute", _capture)
    yield _SqlSpy(captured)
    event.remove(engine, "before_cursor_execute", _capture)


@pytest.fixture
def settings(monkeypatch) -> SimpleNamespace:
    """可变 Settings 命名空间：作品能力开关默认开启，其余复制真实配置。"""
    from app.core.config import get_settings

    values = SimpleNamespace(**get_settings().model_dump())
    values.WORK_CITATION_PROJECTION_ENABLED = True
    values.WORK_CITATION_TRACKING_ENABLED = True
    values.WORK_TRACKING_LINK_CHECK_ENABLED = True
    monkeypatch.setattr("app.core.config.get_settings", lambda: values)
    return values


def settings_for(projection: bool, tracking: bool, link_check: bool) -> SimpleNamespace:
    """投影恢复能力开关命名空间（设计 §13.2 OR 语义）。"""
    return SimpleNamespace(
        WORK_CITATION_PROJECTION_ENABLED=projection,
        WORK_CITATION_TRACKING_ENABLED=tracking,
        WORK_TRACKING_LINK_CHECK_ENABLED=link_check,
    )


@pytest.fixture
def maintenance_actor_spies(monkeypatch) -> dict[str, HandlerActorSpy]:
    """六个系统维护 Actor 的 send spy（key 为 task_type）。"""
    from app.worker.actors import schedule_tasks as maintenance_actors

    return {
        "failed_collection_backfill": HandlerActorSpy(
            monkeypatch, maintenance_actors.run_failed_collection_backfill_scan
        ),
        "fact_integrity_audit": HandlerActorSpy(
            monkeypatch, maintenance_actors.run_fact_integrity_audit
        ),
        "llm_failure_log_purge": HandlerActorSpy(
            monkeypatch, maintenance_actors.run_llm_failure_log_purge
        ),
        "schedule_execution_log_purge": HandlerActorSpy(
            monkeypatch, maintenance_actors.run_schedule_execution_log_purge
        ),
        "work_citation_projection_recovery": HandlerActorSpy(
            monkeypatch, maintenance_actors.run_work_citation_projection_recovery
        ),
        "work_citation_daily_maintenance": HandlerActorSpy(
            monkeypatch, maintenance_actors.run_work_citation_daily_maintenance_task
        ),
    }


def _fact_audit_candidate(db, run_no: str = "RUN-FACT-CANDIDATE") -> MonitorRun:
    """INSERT-only 的事实巡检候选：最近 24h 内 passed 且带 schema 版本。"""
    now = datetime.now(timezone.utc)
    run = MonitorRun(
        run_no=run_no,
        project_id=1,
        prompt_set_id=1,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="molizhishu",
        platform_codes=["deepseek"],
        expected_query_count=1,
        total_tasks=1,
        fact_integrity_status="passed",
        fact_schema_version="v1",
        fact_integrity_checked_at=now,
        completed_at=now,
    )
    db.add(run)
    db.commit()
    return run


def _daily_maintenance_schedule(timezone_name: str = "Asia/Shanghai"):
    from app.models.schedule import GeoSchedule

    return GeoSchedule(
        name="作品引用每日维护",
        code="work_citation.daily_maintenance",
        task_type="work_citation_daily_maintenance",
        trigger_type="cron",
        scope_type="global",
        timezone=timezone_name,
    )


def _projection_recovery_context() -> ScheduleTaskContext:
    return global_context("work_citation_projection_recovery")


def test_fact_audit_handler_only_checks_candidate_and_dispatches(
    maintenance_actor_spies, sql_spy, session_factory
):
    result = handle_fact_integrity_audit(
        global_context("fact_integrity_audit"), session_factory=session_factory
    )
    assert result.status in {"success", "skipped"}
    assert sql_spy.has_unbounded_fact_scan is False
    # 无候选时不投递 fact_integrity_audit Actor（spy 必须打在 handler 实际
    # 投递的 run_fact_integrity_audit 上，而非 run_scheduled_monitor）
    assert maintenance_actor_spies["fact_integrity_audit"].calls == 0


def test_fact_audit_handler_dispatches_when_candidate_exists(
    maintenance_actor_spies, sql_spy, db, session_factory
):
    _fact_audit_candidate(db)
    result = handle_fact_integrity_audit(
        global_context("fact_integrity_audit"), session_factory=session_factory
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "analysis"}
    assert maintenance_actor_spies["fact_integrity_audit"].calls == 1
    assert maintenance_actor_spies["fact_integrity_audit"].args == (1,)
    assert sql_spy.has_unbounded_fact_scan is False


def test_fact_audit_handler_no_candidates_skips(
    maintenance_actor_spies, sql_spy, session_factory
):
    result = handle_fact_integrity_audit(
        global_context("fact_integrity_audit"), session_factory=session_factory
    )
    assert (result.status, result.skip_reason) == ("skipped", "no_candidates")
    assert maintenance_actor_spies["fact_integrity_audit"].calls == 0
    assert sql_spy.has_unbounded_fact_scan is False


def test_llm_retention_zero_is_feature_disabled_without_actor(
    actor_spy, settings, session_factory
):
    settings.LLM_FAILURE_LOG_RETENTION_DAYS = 0
    result = handle_llm_failure_log_purge(
        global_context("llm_failure_log_purge"), session_factory=session_factory
    )
    assert (result.status, result.skip_reason, actor_spy.calls) == (
        "skipped", "feature_disabled", 0,
    )


def test_llm_retention_zero_never_dispatches_maintenance_actor(
    maintenance_actor_spies, session_factory, settings
):
    settings.LLM_FAILURE_LOG_RETENTION_DAYS = 0
    result = handle_llm_failure_log_purge(
        global_context("llm_failure_log_purge"), session_factory=session_factory
    )
    assert (result.status, result.skip_reason) == ("skipped", "feature_disabled")
    assert maintenance_actor_spies["llm_failure_log_purge"].calls == 0


def test_llm_purge_handler_dispatches_to_maintenance_queue(
    maintenance_actor_spies, session_factory, settings
):
    settings.LLM_FAILURE_LOG_RETENTION_DAYS = 90
    result = handle_llm_failure_log_purge(
        global_context("llm_failure_log_purge"), session_factory=session_factory
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "maintenance"}
    assert maintenance_actor_spies["llm_failure_log_purge"].calls == 1


def test_schedule_execution_log_purge_handler_dispatches_to_maintenance_queue(
    maintenance_actor_spies, session_factory
):
    result = handle_schedule_execution_log_purge(
        global_context("schedule_execution_log_purge"),
        session_factory=session_factory,
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "maintenance"}
    assert maintenance_actor_spies["schedule_execution_log_purge"].calls == 1


@pytest.mark.parametrize("projection,tracking,link_check,expected", [
    (False, False, False, "skipped"),
    (True, False, False, "success"),
    (False, True, True, "success"),
    (True, True, True, "success"),
])
def test_projection_recovery_preserves_or_gate(projection, tracking, link_check, expected):
    result = handle_projection_recovery(
        _projection_recovery_context(),
        settings_for(projection, tracking, link_check),
    )
    assert result.status == expected


def test_projection_recovery_dispatches_with_daily_maintenance_row_timezone(
    maintenance_actor_spies, db, session_factory, settings
):
    """投影恢复 Handler 按固定 code 读取 daily maintenance 行时区（无论 enabled）。"""
    db.add(_daily_maintenance_schedule(timezone_name="Asia/Tokyo"))
    db.commit()
    result = handle_projection_recovery(
        _projection_recovery_context(),
        settings_for(True, False, False),
        session_factory=session_factory,
    )
    assert result.status == "success"
    assert maintenance_actor_spies["work_citation_projection_recovery"].args == (
        "Asia/Tokyo",
        1,
    )
    assert maintenance_actor_spies["work_citation_projection_recovery"].calls == 1


def test_projection_recovery_missing_schedule_row_fails_before_dispatch(
    maintenance_actor_spies, session_factory, settings
):
    with pytest.raises(RuntimeError, match="work_citation.daily_maintenance"):
        handle_projection_recovery(
            _projection_recovery_context(),
            settings_for(True, False, False),
            session_factory=session_factory,
        )
    assert maintenance_actor_spies["work_citation_projection_recovery"].calls == 0


def test_projection_recovery_invalid_row_timezone_fails_before_dispatch(
    maintenance_actor_spies, db, session_factory, settings
):
    db.add(_daily_maintenance_schedule(timezone_name="Not/AZone"))
    db.commit()
    with pytest.raises(RuntimeError):
        handle_projection_recovery(
            _projection_recovery_context(),
            settings_for(True, False, False),
            session_factory=session_factory,
        )
    assert maintenance_actor_spies["work_citation_projection_recovery"].calls == 0


def test_daily_maintenance_handler_dispatches_planned_fire_and_timezone(
    maintenance_actor_spies, session_factory, settings
):
    result = handle_work_citation_daily_maintenance(
        global_context("work_citation_daily_maintenance"),
        session_factory=session_factory,
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "work_tracking"}
    assert maintenance_actor_spies["work_citation_daily_maintenance"].args == (
        PLANNED.astimezone(timezone.utc).isoformat(),
        "Asia/Shanghai",
        1,
    )
    assert maintenance_actor_spies["work_citation_daily_maintenance"].calls == 1


def test_daily_maintenance_handler_feature_disabled_when_all_capabilities_off(
    maintenance_actor_spies, session_factory, settings
):
    settings.WORK_CITATION_PROJECTION_ENABLED = False
    settings.WORK_CITATION_TRACKING_ENABLED = False
    settings.WORK_TRACKING_LINK_CHECK_ENABLED = False
    result = handle_work_citation_daily_maintenance(
        global_context("work_citation_daily_maintenance"),
        session_factory=session_factory,
    )
    assert (result.status, result.skip_reason) == ("skipped", "feature_disabled")
    assert maintenance_actor_spies["work_citation_daily_maintenance"].calls == 0


def test_daily_maintenance_handler_missing_timezone_fails_before_dispatch(
    maintenance_actor_spies, session_factory, settings
):
    context = ScheduleTaskContext(
        schedule_id=1,
        execution_log_id=1,
        schedule_code=None,
        task_type="work_citation_daily_maintenance",
        scope_type="global",
        scope_id=None,
        planned_fire_time=PLANNED,
        schedule_timezone=None,
        payload=EmptyPayload(),
    )
    with pytest.raises(RuntimeError):
        handle_work_citation_daily_maintenance(
            context, session_factory=session_factory
        )
    assert maintenance_actor_spies["work_citation_daily_maintenance"].calls == 0


def test_failed_collection_backfill_handler_dispatches_planned_time_and_timezone(
    maintenance_actor_spies, session_factory
):
    result = handle_failed_collection_backfill(
        global_context("failed_collection_backfill"),
        session_factory=session_factory,
    )
    assert result.status == "success"
    assert result.details == {"dispatched": True, "queue": "maintenance"}
    assert maintenance_actor_spies["failed_collection_backfill"].args == (
        PLANNED.astimezone(timezone.utc).isoformat(),
        "Asia/Shanghai",
        1,
    )


def test_failed_collection_backfill_handler_rejects_missing_timezone(
    maintenance_actor_spies, session_factory
):
    context = ScheduleTaskContext(
        schedule_id=1,
        execution_log_id=1,
        schedule_code="monitoring.failed_collection_backfill",
        task_type="failed_collection_backfill",
        scope_type="global",
        scope_id=None,
        planned_fire_time=PLANNED,
        schedule_timezone=None,
        payload=EmptyPayload(),
    )
    with pytest.raises(RuntimeError, match="context.schedule_timezone"):
        handle_failed_collection_backfill(context, session_factory=session_factory)
    assert maintenance_actor_spies["failed_collection_backfill"].calls == 0


def test_purge_and_daily_handlers_do_not_query_database(
    maintenance_actor_spies, sql_spy, session_factory, settings
):
    """dispatch-only Handler 只读 Settings 能力开关：投递前零数据库查询。"""
    settings.LLM_FAILURE_LOG_RETENTION_DAYS = 90
    settings.WORK_CITATION_PROJECTION_ENABLED = True
    settings.WORK_CITATION_TRACKING_ENABLED = True
    settings.WORK_TRACKING_LINK_CHECK_ENABLED = True
    handle_llm_failure_log_purge(
        global_context("llm_failure_log_purge"), session_factory=session_factory
    )
    handle_schedule_execution_log_purge(
        global_context("schedule_execution_log_purge"),
        session_factory=session_factory,
    )
    handle_work_citation_daily_maintenance(
        global_context("work_citation_daily_maintenance"),
        session_factory=session_factory,
    )
    assert [
        sql for sql in sql_spy.statements if sql.startswith("select")
    ] == []
