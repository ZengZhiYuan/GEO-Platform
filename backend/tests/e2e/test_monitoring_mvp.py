"""Backend MVP end-to-end tests using mock platform and Agent LLM."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from queue import Empty

from dramatiq import Message
from freezegun import freeze_time
from sqlalchemy import func, select

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services import schedules as schedule_service
from app.scheduler.executor import execute_schedule, job_id_for
from app.scheduler.handlers.monitoring import handle_monitor_run
from app.scheduler.observability import ScheduleTelemetry
from app.scheduler.submitted_run_times import SubmittedRunTimeRegistry
from app.scheduler.task_registry import EmptyPayload, TaskDefinition, TaskRegistry
from app.scheduler.trigger import ScheduleConfigView, compute_config_fingerprint
from app.worker.actors.schedule_tasks import run_scheduled_monitor
from tests.e2e.conftest import (
    configure_molizhishu_collection_runtime,
    seed_molizhishu_platform,
)


def _monitor_registry() -> TaskRegistry:
    """monitor_run 生产定义（Task 8 验收口径）。"""
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="monitor_run",
            allowed_scopes={"project"},
            allowed_trigger_types={"cron"},
            payload_model=EmptyPayload,
            execute=handle_monitor_run,
            retry_failed_slot=True,
            failed_slot_retry_window_seconds=3600,
            retryable_error_codes={
                "broker_dispatch_failed",
                "handler_pre_dispatch_failed",
            },
        )
    )
    return registry


def _drain_collection_queue() -> None:
    """清空 stub broker collection 队列（进程内共享，避免跨测试残留消息）。"""
    queue = run_scheduled_monitor.broker.queues["collection"]
    while True:
        try:
            queue.get_nowait()
        except Empty:
            return


def _fire_schedule(schedule_id: int, session_factory, planned: datetime):
    """Executor 全流程触发：认领 → 投递 → 消费消息 → 领域 service 建 Run。

    等价于 Worker 中 ``run_scheduled_monitor`` Actor 的执行体；第二次触发
    因幂等键去重不投递新消息，回退返回既有 Run（保持 first.id == second.id
    的既有断言语义）。
    """
    _drain_collection_queue()
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        job_id_for(schedule_id), planned, planned + timedelta(hours=1)
    )
    with session_factory() as db:
        schedule = schedule_service.get_schedule(db, schedule_id)
    execute_schedule(
        schedule_id,
        compute_config_fingerprint(ScheduleConfigView.from_model(schedule)),
        session_factory=session_factory,
        submitted_run_times=registry,
        task_registry=_monitor_registry(),
        lease_seconds=60,
        telemetry=ScheduleTelemetry(),
    )
    queue = run_scheduled_monitor.broker.queues["collection"]
    if queue.empty():
        # 幂等去重：同槽位已终态，不再投递；返回既有 Run
        with session_factory() as db:
            return db.scalar(
                select(MonitorRun).where(MonitorRun.triggered_by == schedule_id)
            )
    raw = queue.get_nowait()
    _schedule_id, execution_log_id, planned_fire_time_iso = Message.decode(raw).args
    _drain_collection_queue()
    return schedule_service.execute_dispatched_monitor_run(
        session_factory,
        schedule_id=_schedule_id,
        execution_log_id=execution_log_id,
        planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
    )


@freeze_time("2026-06-17 10:00:00")
def test_schedule_fire_is_idempotent_without_duplicate_runs(
    client, session_factory, e2e_project, monkeypatch
):
    configure_molizhishu_collection_runtime(session_factory, monkeypatch)
    seed_molizhishu_platform(session_factory)
    with session_factory() as db:
        schedule = schedule_service.create_schedule(
            db,
            e2e_project["project_id"],
            ScheduleCreate(
                name="e2e-hourly",
                cron_expr="0 * * * *",
                timezone="UTC",
                enabled=True,
            ),
        )
        schedule_id = schedule.id

    planned = datetime(2026, 6, 17, 10, 0, tzinfo=timezone.utc)
    first = _fire_schedule(schedule_id, session_factory, planned)
    second = _fire_schedule(schedule_id, session_factory, planned)
    assert first is not None
    assert first.id == second.id

    # 调度 Run 事实化：冻结事实版本；观察矩阵随 Run 预创建（Observation 行存在）
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )

    assert first.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    with session_factory() as db:
        observation_count = db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(Observation.run_id == first.id)
        )
        assert (observation_count or 0) > 0

    with session_factory() as db:
        count = db.scalar(
            select(func.count())
            .select_from(MonitorRun)
            .where(MonitorRun.triggered_by == schedule_id)
        )
    assert count == 1
