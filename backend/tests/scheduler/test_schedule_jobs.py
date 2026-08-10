"""APScheduler job 同步与触发测试。"""

from datetime import datetime, timezone
from unittest.mock import MagicMock

from apscheduler.schedulers.background import BackgroundScheduler
from freezegun import freeze_time

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services import schedules as schedule_service
from app.scheduler import jobs as scheduler_jobs


def _create_schedule(db, project_id: int, *, enabled: bool = True, **kwargs):
    payload = ScheduleCreate(
        name=kwargs.pop("name", "hourly"),
        cron_expr=kwargs.pop("cron_expr", "0 * * * *"),
        timezone=kwargs.pop("timezone", "UTC"),
        enabled=enabled,
        misfire_policy=kwargs.pop("misfire_policy", "fire_once"),
    )
    return schedule_service.create_schedule(db, project_id, payload)


@freeze_time("2026-06-17 09:00:00")
def test_sync_schedules_registers_enabled_jobs_only(db, session_factory, schedule_setup):
    enabled = _create_schedule(db, schedule_setup["project_id"], name="enabled")
    disabled = _create_schedule(
        db, schedule_setup["project_id"], name="disabled", enabled=False
    )
    scheduler = BackgroundScheduler(timezone="UTC")

    scheduler_jobs.sync_schedules(scheduler, session_factory)
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert scheduler_jobs.build_job_id(enabled.id) in job_ids
    assert scheduler_jobs.build_job_id(disabled.id) not in job_ids


@freeze_time("2026-06-17 09:00:00")
def test_sync_schedules_removes_stale_jobs(db, session_factory, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        lambda: None,
        trigger="interval",
        seconds=3600,
        id=scheduler_jobs.build_job_id(schedule.id),
    )

    schedule_service.set_schedule_enabled(db, schedule.id, False)

    scheduler_jobs.sync_schedules(scheduler, session_factory)
    assert scheduler.get_job(scheduler_jobs.build_job_id(schedule.id)) is None


@freeze_time("2026-06-17 09:00:00")
def test_execute_schedule_fire_is_idempotent(db, session_factory, schedule_setup):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    planned = datetime(2026, 6, 17, 9, 0, tzinfo=timezone.utc)

    first = scheduler_jobs.execute_schedule_fire(
        schedule.id,
        session_factory=session_factory,
        planned_fire_time=planned,
    )
    second = scheduler_jobs.execute_schedule_fire(
        schedule.id,
        session_factory=session_factory,
        planned_fire_time=planned,
    )

    assert first.id == second.id
    from sqlalchemy import func, select

    with session_factory() as session:
        count = session.scalar(
            select(func.count())
            .select_from(MonitorRun)
            .where(MonitorRun.triggered_by == schedule.id)
        )
    assert count == 1


def test_misfire_kwargs_for_ignore_policy():
    kwargs = scheduler_jobs.build_misfire_kwargs("ignore")
    assert kwargs["coalesce"] is False
    assert kwargs["misfire_grace_time"] == 1


def test_misfire_kwargs_for_fire_once_policy():
    kwargs = scheduler_jobs.build_misfire_kwargs("fire_once")
    assert kwargs["coalesce"] is True
    assert kwargs["max_instances"] == 1


def test_execute_schedule_fire_skips_when_project_has_running_run(
    db,
    session_factory,
    schedule_setup,
):
    schedule = _create_schedule(db, schedule_setup["project_id"])
    running_run = MonitorRun(
        run_no="RUNNING-SCHEDULER-JOB-BLOCKER",
        project_id=schedule_setup["project_id"],
        prompt_set_id=schedule_setup["prompt_set"]["id"],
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


def test_register_fact_integrity_audit_job_every_15_minutes():
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler_jobs.register_fact_integrity_audit_job(scheduler)
    job = scheduler.get_job(scheduler_jobs.FACT_INTEGRITY_AUDIT_JOB_ID)
    assert job is not None
    trigger = job.trigger
    assert trigger.interval.total_seconds() == 15 * 60


def test_register_llm_failure_log_purge_job_daily():
    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    scheduler_jobs.register_llm_failure_log_purge_job(scheduler)
    assert scheduler.get_job(scheduler_jobs.LLM_FAILURE_LOG_PURGE_JOB_ID) is not None


def test_llm_failure_log_purge_callback_retention_zero_skips(
    monkeypatch, session_factory
):
    from types import SimpleNamespace

    calls: list[object] = []

    def fake_purge(db, *, retention_days):
        calls.append((db, retention_days))
        return 0

    monkeypatch.setattr(
        "app.core.llm_failure_log.purge_expired_llm_failure_logs", fake_purge
    )
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(LLM_FAILURE_LOG_RETENTION_DAYS=0),
    )
    scheduler_jobs.llm_failure_log_purge_callback(session_factory=session_factory)
    assert calls == []


def test_llm_failure_log_purge_callback_uses_current_settings(
    monkeypatch, session_factory
):
    from types import SimpleNamespace

    calls: list[int] = []

    def fake_purge(db, *, retention_days):
        calls.append(retention_days)
        return 0

    monkeypatch.setattr(
        "app.core.llm_failure_log.purge_expired_llm_failure_logs", fake_purge
    )
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(LLM_FAILURE_LOG_RETENTION_DAYS=90),
    )
    scheduler_jobs.llm_failure_log_purge_callback(session_factory=session_factory)
    assert calls == [90]


def test_llm_failure_log_purge_callback_swallows_purge_exceptions(
    monkeypatch, session_factory
):
    def boom(db, *, retention_days):
        raise RuntimeError("purge failed")

    monkeypatch.setattr(
        "app.core.llm_failure_log.purge_expired_llm_failure_logs", boom
    )
    # 清理异常只记 warning，不向调度器抛出
    scheduler_jobs.llm_failure_log_purge_callback(session_factory=session_factory)


def test_fact_integrity_audit_callback_invokes_audit(monkeypatch, session_factory):
    from types import SimpleNamespace

    called: list[object] = []

    def fake_audit(db, *, within_hours: int = 24):
        called.append({"within_hours": within_hours, "db": db})
        return SimpleNamespace(checked_run_count=0, failed_run_count=0)

    monkeypatch.setattr(
        "app.geo_monitoring.services.fact_integrity.audit_recent_eligible_run_integrity",
        fake_audit,
    )
    scheduler_jobs.fact_integrity_audit_callback(session_factory=session_factory)
    assert len(called) == 1
    assert called[0]["within_hours"] == 24
