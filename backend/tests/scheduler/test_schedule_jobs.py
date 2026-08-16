"""APScheduler job 同步与触发测试。"""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from freezegun import freeze_time
import pytest

from app.core.timezone import from_store
from app.geo_monitoring.models import MonitorRun, TrackedWork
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


def test_register_work_citation_projection_dispatch_scan_merged_job(
    monkeypatch, session_factory
):
    """60 秒兜底 Job 合并 Dispatcher 恢复与首次 URL 补偿（设计 §10.3 / 计划 §18）。

    固定 ID ``work_citation_projection_dispatch_scan``；interval 由
    ``WORK_CITATION_PROJECTION_SCAN_SECONDS`` 控制；Dispatcher 或链路任一能力
    开启即注册；双写开关全关时不注册；``replace_existing/max_instances/coalesce``
    保证单实例幂等。
    """
    from types import SimpleNamespace

    assert scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID == "work_citation_projection_dispatch_scan"

    # 仅 Dispatcher 开启
    scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_SCAN_SECONDS=60,
            WORK_CITATION_TRACKING_ENABLED=False,
            WORK_TRACKING_LINK_CHECK_ENABLED=False,
        ),
    )
    scheduler_jobs.register_work_citation_projection_job(scheduler, session_factory)
    job = scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID)
    assert job is not None
    assert job.trigger.interval.total_seconds() == 60
    assert job.max_instances == 1
    assert job.coalesce is True
    # replace_existing 幂等：重复注册不产生第二个 Job
    scheduler_jobs.register_work_citation_projection_job(scheduler, session_factory)
    assert (
        len(
            [
                j
                for j in scheduler.get_jobs()
                if j.id == scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID
            ]
        )
        == 1
    )

    # 仅链路开启（首次 URL 补偿）同样注册，interval 仍取扫描周期而非旧链接周期
    link_only_scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=False,
            WORK_CITATION_PROJECTION_SCAN_SECONDS=60,
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
        ),
    )
    scheduler_jobs.register_work_citation_projection_job(
        link_only_scheduler, session_factory
    )
    assert link_only_scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID) is not None

    # 双写全关时不注册
    disabled_scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=False,
            WORK_CITATION_PROJECTION_SCAN_SECONDS=60,
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=False,
        ),
    )
    scheduler_jobs.register_work_citation_projection_job(
        disabled_scheduler, session_factory
    )
    assert disabled_scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID) is None


@freeze_time("2026-06-17 09:00:00")
def test_work_link_check_scan_compensates_only_first_checks_without_lease(
    monkeypatch,
    session_factory,
):
    """60 秒轻量恢复只选择 last_checked_at IS NULL 且无有效派发租约的作品。

    周期复查候选（last_checked_at IS NOT NULL）与带有效租约的在飞首次检查
    均不得被 60 秒扫描投递；同一扫描周期重复 Job 不得产生两个有效 token。
    """
    from types import SimpleNamespace

    now = scheduler_jobs.now_store()
    rows = [
        TrackedWork(
            project_id=1,
            title="待首次检查",
            source_url="https://example.com/first",
            normalized_url="https://example.com/first",
            url_match_hash="1" * 64,
            normalized_domain="example.com",
            next_check_at=None,
        ),
        TrackedWork(
            project_id=1,
            title="首次检查租约已过期",
            source_url="https://example.com/expired-lease",
            normalized_url="https://example.com/expired-lease",
            url_match_hash="2" * 64,
            normalized_domain="example.com",
            next_check_at=now - timedelta(minutes=5),
        ),
        TrackedWork(
            project_id=1,
            title="首次检查在飞租约有效",
            source_url="https://example.com/inflight",
            normalized_url="https://example.com/inflight",
            url_match_hash="3" * 64,
            normalized_domain="example.com",
            next_check_at=now + timedelta(minutes=30),
        ),
        TrackedWork(
            project_id=1,
            title="首次检查带有效 token",
            source_url="https://example.com/token-lease",
            normalized_url="https://example.com/token-lease",
            url_match_hash="4" * 64,
            normalized_domain="example.com",
            next_check_at=now + timedelta(minutes=30),
            link_check_dispatch_token="valid-token",
        ),
        TrackedWork(
            project_id=1,
            title="周期复查到期",
            source_url="https://example.com/periodic-due",
            normalized_url="https://example.com/periodic-due",
            url_match_hash="5" * 64,
            normalized_domain="example.com",
            last_checked_at=now - timedelta(days=2),
            next_check_at=now - timedelta(hours=3),
        ),
        TrackedWork(
            project_id=1,
            title="周期复查未到期",
            source_url="https://example.com/periodic-future",
            normalized_url="https://example.com/periodic-future",
            url_match_hash="6" * 64,
            normalized_domain="example.com",
            last_checked_at=now - timedelta(days=1),
            next_check_at=now + timedelta(hours=3),
        ),
        TrackedWork(
            project_id=1,
            title="已删除",
            source_url="https://example.com/deleted",
            normalized_url="https://example.com/deleted",
            url_match_hash="7" * 64,
            normalized_domain="example.com",
            next_check_at=None,
            is_deleted=True,
            deleted_at=now - timedelta(days=1),
        ),
    ]
    with session_factory() as db:
        db.add_all(rows)
        db.commit()
        first_id, expired_lease_id = rows[0].id, rows[1].id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda work_id, dispatch_token: sent.append((work_id, dispatch_token)),
    )

    first_selected = scheduler_jobs.work_link_check_scan_callback(
        session_factory=session_factory
    )
    second_selected = scheduler_jobs.work_link_check_scan_callback(
        session_factory=session_factory
    )

    assert first_selected == 2
    assert second_selected == 0
    assert {work_id for work_id, _token in sent} == {first_id, expired_lease_id}
    assert all(dispatch_token for _work_id, dispatch_token in sent)


def test_work_link_check_scan_reselects_expired_lease_with_stale_token(
    monkeypatch,
    session_factory,
):
    """首次检查消息已预订成功但从未被认领（token 残留、租约已过期，如 broker
    重启丢消息）时，60 秒扫描必须重新选中并派发新 token；重复 Job 不再投递。

    旧 token 消息到达时由 Actor 认领 CAS（link_check_dispatch_token ==
    dispatch_token）判定失效并 no-op，见
    test_link_check_actor_only_claims_the_current_dispatch_token。
    """
    from types import SimpleNamespace

    now = scheduler_jobs.now_store()
    work = TrackedWork(
        project_id=1,
        title="残留过期 token 的首次检查",
        source_url="https://example.com/stale-token",
        normalized_url="https://example.com/stale-token",
        url_match_hash="8" * 64,
        normalized_domain="example.com",
        next_check_at=now - timedelta(minutes=5),
        link_check_dispatch_token="stale-token",
    )
    with session_factory() as db:
        db.add(work)
        db.commit()
        work_id = work.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda work_id, dispatch_token: sent.append((work_id, dispatch_token)),
    )

    first_selected = scheduler_jobs.work_link_check_scan_callback(
        session_factory=session_factory
    )
    second_selected = scheduler_jobs.work_link_check_scan_callback(
        session_factory=session_factory
    )

    assert first_selected == 1
    assert second_selected == 0
    assert [work_id for work_id, _token in sent] == [work_id]
    new_token = sent[0][1]
    assert new_token and new_token != "stale-token"
    with session_factory() as db:
        stored = db.get(TrackedWork, work_id)
        assert stored is not None
        assert stored.link_check_dispatch_token == new_token
        assert from_store(stored.next_check_at) > scheduler_jobs.now_store()


@freeze_time("2026-06-17 09:00:00")
def test_work_link_check_scan_releases_reservation_when_send_fails(
    monkeypatch,
    session_factory,
):
    from types import SimpleNamespace

    work = TrackedWork(
        project_id=1,
        title="投递失败",
        source_url="https://example.com/send-failed",
        normalized_url="https://example.com/send-failed",
        url_match_hash="6" * 64,
        normalized_domain="example.com",
    )
    with session_factory() as db:
        db.add(work)
        db.commit()
        work_id = work.id

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link.send",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("broker unavailable")),
    )

    with pytest.raises(RuntimeError, match="broker unavailable"):
        scheduler_jobs.work_link_check_scan_callback(session_factory=session_factory)

    with session_factory() as db:
        stored = db.get(TrackedWork, work_id)
        assert stored is not None
        assert stored.link_check_dispatch_token is None
        assert from_store(stored.next_check_at) == scheduler_jobs.now_store()


def _tracked_work_row(
    *,
    title: str,
    url_hash: str,
    last_checked_at=None,
    next_check_at=None,
) -> TrackedWork:
    return TrackedWork(
        project_id=1,
        title=title,
        source_url=f"https://example.com/{title}",
        normalized_url=f"https://example.com/{title}",
        url_match_hash=url_hash,
        normalized_domain="example.com",
        last_checked_at=last_checked_at,
        next_check_at=next_check_at,
    )


@freeze_time("2026-06-17 09:00:00")
def test_periodic_link_rechecks_dispatch_due_works_with_deterministic_delay(
    monkeypatch,
    session_factory,
):
    """04:00 维护只投递 last_checked_at IS NOT NULL 且到期作品；消息携带
    maintenance_date 与确定性抖动延迟；同一维护日重复 Job 不再投递。"""
    from types import SimpleNamespace

    from app.geo_monitoring.services.work_link_checker import (
        deterministic_link_check_delay_seconds,
    )

    now = scheduler_jobs.now_store()
    maintenance_date = date(2026, 6, 17)
    maintenance_boundary = datetime(
        2026, 6, 17, 4, 0, tzinfo=ZoneInfo("Asia/Shanghai")
    ).astimezone(timezone.utc)
    rows = [
        _tracked_work_row(
            title="到期复查",
            url_hash="1" * 64,
            last_checked_at=now - timedelta(days=2),
            next_check_at=now - timedelta(days=1),
        ),
        _tracked_work_row(
            title="恰在边界到期",
            url_hash="2" * 64,
            last_checked_at=now - timedelta(days=1),
            next_check_at=maintenance_boundary,
        ),
        _tracked_work_row(
            title="未到期复查",
            url_hash="3" * 64,
            last_checked_at=now - timedelta(days=1),
            next_check_at=now + timedelta(hours=3),
        ),
        _tracked_work_row(
            title="待首次检查",
            url_hash="4" * 64,
            next_check_at=None,
        ),
    ]
    with session_factory() as db:
        db.add_all(rows)
        db.commit()
        due_id, boundary_due_id = rows[0].id, rows[1].id

    sent: list[dict] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_JITTER_SECONDS=7200,
            WORK_CITATION_MAINTENANCE_MAX_CANDIDATES=5000,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link"
        ".send_with_options",
        lambda *, args, delay, **kwargs: sent.append({"args": args, "delay": delay}),
    )

    first_selected = scheduler_jobs.dispatch_periodic_link_rechecks(
        session_factory=session_factory,
        maintenance_date=maintenance_date,
        maintenance_boundary=maintenance_boundary,
    )
    second_selected = scheduler_jobs.dispatch_periodic_link_rechecks(
        session_factory=session_factory,
        maintenance_date=maintenance_date,
        maintenance_boundary=maintenance_boundary,
    )

    assert first_selected == 2
    assert second_selected == 0
    assert {item["args"][0] for item in sent} == {due_id, boundary_due_id}
    for item in sent:
        work_id, dispatch_token, sent_date = item["args"]
        assert work_id in {due_id, boundary_due_id}
        assert dispatch_token
        assert sent_date == "2026-06-17"
        expected_ms = (
            deterministic_link_check_delay_seconds(work_id, maintenance_date, 7200)
            * 1000
        )
        assert item["delay"] == expected_ms


@freeze_time("2026-06-17 09:00:00")
def test_periodic_link_rechecks_releases_reservation_when_send_fails(
    monkeypatch,
    session_factory,
):
    from types import SimpleNamespace

    now = scheduler_jobs.now_store()
    work = _tracked_work_row(
        title="周期投递失败",
        url_hash="8" * 64,
        last_checked_at=now - timedelta(days=2),
        next_check_at=now - timedelta(days=1),
    )
    with session_factory() as db:
        db.add(work)
        db.commit()
        work_id = work.id

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_JITTER_SECONDS=7200,
            WORK_CITATION_MAINTENANCE_MAX_CANDIDATES=5000,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_link_check.check_tracked_work_link"
        ".send_with_options",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("broker unavailable")),
    )

    with pytest.raises(RuntimeError, match="broker unavailable"):
        scheduler_jobs.dispatch_periodic_link_rechecks(
            session_factory=session_factory,
            maintenance_date=date(2026, 6, 17),
            maintenance_boundary=datetime(
                2026, 6, 17, 4, 0, tzinfo=ZoneInfo("Asia/Shanghai")
            ).astimezone(timezone.utc),
        )

    with session_factory() as db:
        stored = db.get(TrackedWork, work_id)
        assert stored is not None
        assert stored.link_check_dispatch_token is None
        assert from_store(stored.next_check_at) == scheduler_jobs.now_store()


def test_register_work_citation_projection_job_only_when_enabled(monkeypatch, session_factory):
    from types import SimpleNamespace

    scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_SCAN_SECONDS=60,
        ),
    )
    scheduler_jobs.register_work_citation_projection_job(scheduler, session_factory)
    job = scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID)
    assert job is not None
    assert job.trigger.interval.total_seconds() == 60

    disabled_scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(WORK_CITATION_PROJECTION_ENABLED=False),
    )
    scheduler_jobs.register_work_citation_projection_job(disabled_scheduler, session_factory)
    assert disabled_scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID) is None


def test_work_citation_projection_scan_returns_zero_when_disabled(monkeypatch, session_factory):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(WORK_CITATION_PROJECTION_ENABLED=False),
    )
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    assert work_citation_projection_scan_callback(session_factory=session_factory) == 0


def test_work_citation_projection_scan_dispatches_pending_run(
    monkeypatch, session_factory
):
    from types import SimpleNamespace

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="扫描项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()
        run = MonitorRun(
            run_no="RUN-SCAN",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="pending",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()
        run_id = run.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    assert dispatched == 1
    assert sent[0][0] == run_id
    assert sent[0][1]


def test_work_citation_projection_scan_releases_lease_on_send_failure(
    monkeypatch, session_factory
):
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="发送失败项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()
        run = MonitorRun(
            run_no="RUN-SENDFAIL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="pending",
                projection_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()
        run_id = run.id

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("broker down")),
    )

    with pytest.raises(RuntimeError, match="broker down"):
        work_citation_projection_scan_callback(session_factory=session_factory)

    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one()
        assert state.status == "pending"
        assert state.dispatch_token is None
        assert state.lease_until is None


def test_work_citation_projection_scan_leaves_outdated_completed_untouched(
    monkeypatch, session_factory
):
    """统一 Dispatcher：60 秒扫描不再 requeue 版本失配的 completed 状态。

    requeue/补建语义已按设计 §10.3 移交每日 04:00 维护任务；扫描只派发
    pending/过期租约/到期可重试候选，completed 状态保持原样。
    """
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="过期投影项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()
        run = MonitorRun(
            run_no="RUN-STALE-RESCAN",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(run)
        db.flush()
        # completed 但投影算法版本过期（99）
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="completed",
                projection_version=99,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                project_timezone_snapshot="Asia/Shanghai",
                processed_at=datetime(2026, 8, 10, 12, 5, 0),
            )
        )
        db.commit()
        run_id = run.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=100,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    # 版本失配 completed 不属于派发候选：不得投递、不得改状态
    assert dispatched == 0
    assert sent == []
    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one()
        assert state.status == "completed"
        assert state.dispatch_token is None


def test_work_citation_projection_scan_does_not_requeue_trailing_stale(
    monkeypatch, session_factory
):
    """统一 Dispatcher：60 秒扫描不再重建 stale 状态（移交每日维护）。"""
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="饥饿项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()

        # 前 3 个「当前」completed 状态（BATCH_SIZE 用 3 模拟），末尾 1 个 stale
        for index in range(3):
            run = MonitorRun(
                run_no=f"RUN-CURRENT-{index}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                completed_at=datetime(2026, 8, 10, 12, 0, 0),
            )
            db.add(run)
            db.flush()
            db.add(
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=run.id,
                    status="completed",
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                    processed_at=datetime(2026, 8, 10, 12, 5, 0),
                )
            )
            db.flush()

        stale_run = MonitorRun(
            run_no="RUN-STALE-TRAILING",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        db.add(stale_run)
        db.flush()
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=stale_run.id,
                status="stale",
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        db.commit()
        stale_run_id = stale_run.id

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=3,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    # stale 状态不属于派发候选：不得投递、不得改状态（requeue 移交每日维护）
    assert dispatched == 0
    assert sent == []
    with session_factory() as db:
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == stale_run_id
            )
        ).scalar_one()
        assert state.status == "stale"


def test_work_citation_projection_scan_leaves_requeue_candidates_untouched(
    monkeypatch, session_factory
):
    """统一 Dispatcher：大量「当前」completed 状态存在时，扫描不执行 requeue 补偿。

    requeue（stale/版本失配 → pending）已按设计 §10.3 移交每日 04:00 维护任务；
    60 秒扫描的候选 SQL 只命中 pending/过期租约/到期可重试，尾部 stale 与失配
    completed 即使存在也必须保持原样，不允许越界扫描与状态改写。
    """
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        WorkCitationProjectionState,
    )
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
        work_citation_projection_scan_callback,
    )

    with session_factory() as db:
        project = MonitorProject(project_name="预算边界项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"))
        db.flush()

        # 前 1003 个均为「当前」completed 状态（BATCH_SIZE=3 → scan_budget=1000，
        # 批次间预算检查最远可越界扫到 id≈1002，尾部候选 id 均在其后）
        current_runs = [
            MonitorRun(
                run_no=f"RUN-BUDGET-CURRENT-{index}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                completed_at=datetime(2026, 8, 10, 12, 0, 0),
            )
            for index in range(1003)
        ]
        db.add_all(current_runs)
        db.flush()
        db.add_all(
            [
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=run.id,
                    status="completed",
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                    processed_at=datetime(2026, 8, 10, 12, 5, 0),
                )
                for run in current_runs
            ]
        )

        # 尾部：1 个可发布 stale + 1 个版本失配 completed（id 均在前 1000 之后）
        trailing_runs = [
            MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                completed_at=datetime(2026, 8, 10, 12, 0, 0),
            )
            for run_no in ("RUN-BUDGET-STALE", "RUN-BUDGET-OUTDATED")
        ]
        db.add_all(trailing_runs)
        db.flush()
        db.add_all(
            [
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=trailing_runs[0].id,
                    status="stale",
                    projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                ),
                WorkCitationProjectionState(
                    project_id=project.id,
                    run_id=trailing_runs[1].id,
                    status="completed",
                    projection_version=99,
                    source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                    project_timezone_snapshot="Asia/Shanghai",
                    processed_at=datetime(2026, 8, 10, 12, 5, 0),
                ),
            ]
        )
        db.commit()
        trailing_run_ids = {run.id for run in trailing_runs}

    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_PROJECTION_ENABLED=True,
            WORK_CITATION_PROJECTION_BATCH_SIZE=3,
            WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
            WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=366,
        ),
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
        lambda run_id, token: sent.append((run_id, token)),
    )

    dispatched = work_citation_projection_scan_callback(session_factory=session_factory)

    # 尾部 stale 与版本失配 completed 均不属于派发候选：不投递、不改状态
    assert dispatched == 0
    assert sent == []
    with session_factory() as db:
        statuses = db.execute(
            select(WorkCitationProjectionState.status).where(
                WorkCitationProjectionState.run_id.in_(trailing_run_ids)
            )
        ).scalars().all()
        assert sorted(statuses) == ["completed", "stale"]


def test_register_work_citation_maintenance_job_uses_config_cron(
    monkeypatch, session_factory
):
    """每日 04:00 维护 Cron：小时/分钟/时区来自配置，固定 ID 且单实例幂等。

    每周全量 dry-run 开关不挂入每日 Cron——除维护 Job 外不再注册任何系统 Job。
    """
    from types import SimpleNamespace

    from apscheduler.triggers.cron import CronTrigger

    assert (
        scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID == "work_citation_daily_maintenance"
    )

    scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_MAINTENANCE_ENABLED=True,
            WORK_CITATION_MAINTENANCE_HOUR=5,
            WORK_CITATION_MAINTENANCE_MINUTE=30,
            WORK_CITATION_MAINTENANCE_TIMEZONE="Asia/Shanghai",
            WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED=True,
        ),
    )
    scheduler_jobs.register_work_citation_maintenance_job(scheduler, session_factory)
    job = scheduler.get_job(scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID)
    assert job is not None
    assert isinstance(job.trigger, CronTrigger)
    trigger_text = str(job.trigger)
    assert "hour='5'" in trigger_text
    assert "minute='30'" in trigger_text
    assert job.trigger.timezone.key == "Asia/Shanghai"
    assert job.max_instances == 1
    assert job.coalesce is True
    # dry-run 开关开启也不产生额外 Job
    assert {j.id for j in scheduler.get_jobs()} == {
        scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID
    }

    disabled_scheduler = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(
            WORK_CITATION_MAINTENANCE_ENABLED=False,
            WORK_CITATION_MAINTENANCE_HOUR=4,
            WORK_CITATION_MAINTENANCE_MINUTE=0,
            WORK_CITATION_MAINTENANCE_TIMEZONE="Asia/Shanghai",
        ),
    )
    scheduler_jobs.register_work_citation_maintenance_job(
        disabled_scheduler, session_factory
    )
    assert (
        disabled_scheduler.get_job(scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID)
        is None
    )


def test_work_citation_daily_maintenance_fire_invokes_service(
    monkeypatch, session_factory
):
    """维护 Job 触发体：透传 session_factory 并返回维护结果。"""
    called = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_maintenance.run_work_citation_daily_maintenance",
        lambda factory, **kwargs: called.append(factory),
    )
    scheduler_jobs.work_citation_daily_maintenance_fire(
        session_factory=session_factory
    )
    assert called == [session_factory]


def test_work_citation_dispatch_scan_fire_invokes_both_callbacks(
    monkeypatch, session_factory
):
    """60 秒兜底触发体：同一触发同时调用 Dispatcher 恢复与首次 URL 补偿。"""
    calls = {"projection": 0, "link": 0}

    def _fake_projection_scan(*, session_factory):
        calls["projection"] += 1
        return 1

    def _fake_link_scan(*, session_factory):
        calls["link"] += 1
        return 0

    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection.work_citation_projection_scan_callback",
        _fake_projection_scan,
    )
    monkeypatch.setattr(
        "app.scheduler.jobs.work_link_check_scan_callback", _fake_link_scan
    )
    dispatched = scheduler_jobs.work_citation_projection_dispatch_scan_fire(
        session_factory=session_factory
    )
    assert calls == {"projection": 1, "link": 1}
    assert dispatched == 1


def test_work_citation_dispatch_scan_sql_capture_guard(
    monkeypatch, db, session_factory
):
    """空闲 60 秒 Job 的 SQL 只访问带索引状态表与首次 URL 候选。

    不得触碰 Citation/Event/Daily/Observation 大表（Review checkpoint 断言）。
    """
    from types import SimpleNamespace

    from sqlalchemy import event

    from app.geo_monitoring.models import (
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        TrackedWork,
        WorkCitationProjectionState,
    )

    with session_factory() as session:
        project = MonitorProject(project_name="SQL捕获项目", status="active")
        session.add(project)
        session.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        session.add(prompt_set)
        session.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"
        )
        session.add(prompt)
        session.flush()
        run = MonitorRun(
            run_no="RUN-SQL-GUARD",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            trigger_type="manual",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=1,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 12, 0, 0),
        )
        session.add(run)
        session.flush()
        session.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="pending",
                projection_version=1,
                source_fact_schema_version=1,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
        session.add(
            TrackedWork(
                project_id=project.id,
                title="首次URL候选",
                source_url="https://example.com/first",
                normalized_url="https://example.com/first",
                url_match_hash="h" * 64,
                normalized_domain="example.com",
                next_check_at=None,
            )
        )
        session.commit()

    captured = []
    engine = db.get_bind()

    def _capture(_conn, _cursor, statement, _params, _context, _many):
        captured.append(str(statement).lower())

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        monkeypatch.setattr(
            "app.core.config.get_settings",
            lambda: SimpleNamespace(
                WORK_CITATION_PROJECTION_ENABLED=True,
                WORK_CITATION_PROJECTION_BATCH_SIZE=100,
                WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS=900,
                WORK_CITATION_PROJECTION_MAX_ATTEMPTS=5,
                WORK_CITATION_TRACKING_ENABLED=True,
                WORK_TRACKING_LINK_CHECK_ENABLED=True,
                WORK_TRACKING_LINK_CHECK_BATCH_SIZE=100,
            ),
        )
        monkeypatch.setattr(
            "app.worker.actors.work_tracking.rebuild_run_work_citation_projection.send",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(
            "app.worker.actors.work_link_check.check_tracked_work_link.send",
            lambda *args, **kwargs: None,
        )
        scheduler_jobs.work_citation_projection_dispatch_scan_fire(
            session_factory=session_factory
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert captured, "60 秒兜底 Job 应实际执行 SQL"
    forbidden = ("geo_work_citation_event", "geo_work_citation_daily", "geo_observation")
    for sql in captured:
        assert not any(token in sql for token in forbidden), sql
