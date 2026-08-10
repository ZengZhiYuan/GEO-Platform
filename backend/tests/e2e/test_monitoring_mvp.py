"""Backend MVP end-to-end tests using mock platform and Agent LLM."""

from __future__ import annotations

from datetime import datetime, timezone

from freezegun import freeze_time
from sqlalchemy import func, select

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services import schedules as schedule_service
from app.scheduler import jobs as scheduler_jobs
from tests.e2e.conftest import (
    configure_molizhishu_collection_runtime,
    seed_molizhishu_platform,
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
    first = scheduler_jobs.execute_schedule_fire(
        schedule_id,
        session_factory=session_factory,
        planned_fire_time=planned,
    )
    second = scheduler_jobs.execute_schedule_fire(
        schedule_id,
        session_factory=session_factory,
        planned_fire_time=planned,
    )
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
