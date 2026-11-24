"""核心业务结果监控：自然日/周、全部任务类型证据与未知状态。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.timezone import as_utc
from app.geo_generate.models import OptimizationAnalysis, SkeletonAnalysisRun
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.reports.storage import GeoReport
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.observability.core_results import collect_core_results_snapshot


class _Settings:
    OBSERVABILITY_MAX_SCHEDULES = 100
    OBSERVABILITY_MAX_RUNS = 1000
    OBSERVABILITY_MAX_EXECUTION_LOGS = 5000
    OBSERVABILITY_MAX_SLOTS_PER_SCHEDULE = 100
    OBSERVABILITY_DAILY_RUN_LOOKBACK_HOURS = 72
    OBSERVABILITY_RUN_CREATION_GRACE_SECONDS = 300
    OBSERVABILITY_RUN_COLLECTION_TIMEOUT_SECONDS = 14400
    OBSERVABILITY_RUN_ANALYSIS_TIMEOUT_SECONDS = 14400
    OBSERVABILITY_SCHEDULE_EXECUTION_LOOKBACK_HOURS = 48
    OBSERVABILITY_SCHEDULE_LATEST_LOOKBACK_DAYS = 35
    OBSERVABILITY_SCHEDULE_DISPATCH_GRACE_SECONDS = 300
    OBSERVABILITY_TASK_DEFAULT_TIMEOUT_SECONDS = 21600
    OBSERVABILITY_TASK_TIMEOUT_OVERRIDES = (
        "monitor_run=28800,optimization_analysis=86400,"
        "skeleton_analysis=86400,competitive_subscription=21600"
    )


SETTINGS = _Settings()
UTC = timezone.utc


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def _project(
    db, project_id: int = 1, *, monitoring_paused: bool = False
) -> MonitorProject:
    project = db.get(MonitorProject, project_id)
    if project is None:
        project = MonitorProject(
            id=project_id,
            project_name=f"project-{project_id}",
            monitoring_paused=monitoring_paused,
        )
        db.add(project)
        db.commit()
    return project


def _schedule(
    db,
    *,
    task_type: str = "monitor_run",
    code: str | None = None,
    cron_expr: str = "0 0 * * *",
    timezone_name: str = "Asia/Shanghai",
    trigger_type: str = "cron",
    interval_seconds: int | None = None,
    anchor_at: datetime | None = None,
    enabled: bool = True,
    is_deleted: bool = False,
    name: str | None = None,
    project_id: int = 1,
) -> GeoSchedule:
    if task_type == "monitor_run":
        _project(db, project_id)
    row = GeoSchedule(
        code=code or f"{task_type}.{uuid4().hex[:8]}",
        name=name or f"{task_type}-{uuid4().hex[:8]}",
        task_class="business" if task_type != "monitor_run" else "business",
        task_type=task_type,
        scope_type="global" if task_type != "monitor_run" else "project",
        scope_id=None if task_type != "monitor_run" else project_id,
        managed_by="platform",
        trigger_type=trigger_type,
        cron_expr=cron_expr if trigger_type == "cron" else None,
        interval_seconds=interval_seconds,
        timezone=timezone_name if trigger_type == "cron" else None,
        anchor_at=anchor_at,
        task_payload={},
        enabled=enabled,
        misfire_policy="fire_once",
        is_deleted=is_deleted,
    )
    db.add(row)
    db.commit()
    return row


def _log(
    db,
    schedule: GeoSchedule,
    *,
    planned: datetime,
    status: str = "success",
    subject_type: str | None = None,
    subject_id: str | None = None,
    business_status: str | None = None,
    business_expected_count: int | None = None,
    business_detail: dict | None = None,
    skip_reason: str | None = None,
    error_code: str | None = None,
    business_error_code: str | None = None,
    planned_override: datetime | None = None,
) -> GeoScheduleExecutionLog:
    planned_value = planned_override or planned
    row = GeoScheduleExecutionLog(
        schedule_id=schedule.id,
        planned_fire_time=planned_value,
        actual_fire_time=planned_value,
        finished_at=planned_value + timedelta(minutes=1),
        status=status,
        skip_reason=skip_reason,
        error_code=error_code,
        idempotency_key=f"schedule:{schedule.id}:{as_utc(planned_value).isoformat()}",
        attempt_count=1,
        schedule_code=schedule.code,
        task_class=schedule.task_class,
        task_type=schedule.task_type,
        trigger_type=schedule.trigger_type,
        scope_type=schedule.scope_type,
        scope_id=schedule.scope_id,
        subject_type=subject_type,
        subject_id=subject_id,
        business_status=business_status,
        business_expected_count=business_expected_count,
        business_detail=business_detail,
        business_error_code=business_error_code,
    )
    db.add(row)
    db.commit()
    return row


def _run(
    db,
    *,
    created_at: datetime,
    status: str = "completed",
    collection_status: str = "completed",
    analysis_status: str = "completed",
    trigger_type: str = "manual",
    triggered_by: int | None = None,
    completed_at: datetime | None = None,
    project_id: int = 1,
) -> MonitorRun:
    _project(db, project_id)
    row = MonitorRun(
        run_no=f"RUN-{uuid4().hex[:12]}",
        project_id=project_id,
        prompt_set_id=1,
        prompt_set_version="v1",
        trigger_type=trigger_type,
        triggered_by=triggered_by,
        status=status,
        collection_status=collection_status,
        analysis_status=analysis_status,
        report_status="skipped",
        collection_source="official",
        platform_codes=[],
        expected_query_count=1,
        total_tasks=1,
        created_at=created_at,
        completed_at=completed_at,
    )
    db.add(row)
    db.commit()
    return row


def _report(
    db,
    *,
    log_id: int,
    status: str,
    period_start: datetime,
    period_end: datetime,
    project_id: int = 1,
) -> GeoReport:
    row = GeoReport(
        project_id=project_id,
        run_id=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=period_start,
        period_end=period_end,
        generation_no=1,
        schedule_execution_log_id=log_id,
        status=status,
        format="html",
        file_name=f"report-{uuid4().hex[:8]}.html",
    )
    db.add(row)
    db.commit()
    return row


def _snapshot(db, now: datetime) -> dict:
    return collect_core_results_snapshot(db, now=now, settings=SETTINGS)


def _inventory_report(db, *, project_id=1, generation_no=1, status="completed", **changes):
    _project(db, project_id)
    values = dict(
        project_id=project_id, report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=utc(2026, 11, 15, 16), period_end=utc(2026, 11, 22, 16),
        generation_no=generation_no, status=status, format="html",
        file_name=f"inventory-{uuid4().hex}.html",
        created_at=utc(2026, 11, 29, 23),  # 下周重生成仍属原内容周
    )
    values.update(changes)
    row = GeoReport(**values)
    db.add(row)
    db.commit()
    return row


def test_weekly_inventory_unlinked_eight_completed_keeps_batch_unknown(session_factory):
    with session_factory() as db:
        schedule = _schedule(db, task_type="competitive_subscription", cron_expr="0 7 * * mon")
        _log(db, schedule, planned=utc(2026, 11, 22, 23))
        for project_id in range(1, 9):
            _inventory_report(db, project_id=project_id)
        result = _snapshot(db, utc(2026, 11, 23, 1))
    inventory = result["weekly_report_inventory"]["last_week"]
    assert inventory["created"] == inventory["version_rows"] == 8
    assert inventory["status_counts"] == dict(pending=0, generating=0, completed=8, failed=0)
    assert inventory["unlinked_latest"] == 8
    assert inventory["query_complete"] == 1
    assert result["weekly_reports"]["this_week"]["schedule_created"] == 1
    assert result["weekly_reports"]["this_week"]["evidence_complete"] == 0


@pytest.mark.parametrize("latest_status", ["failed", "generating", "pending", "completed"])
def test_weekly_inventory_ten_versions_eight_latest_across_formats(session_factory, latest_status):
    with session_factory() as db:
        for project_id in range(1, 9):
            _inventory_report(db, project_id=project_id, format="pdf")
        for project_id in (1, 2):
            _inventory_report(db, project_id=project_id, generation_no=2, status=latest_status,
                              schedule_execution_log_id=999)
        result = _snapshot(db, utc(2026, 11, 23, 1))["weekly_report_inventory"]["last_week"]
    assert result["created"] == 8
    assert result["version_rows"] == 10
    assert result["unlinked_latest"] == 6
    assert result["status_counts"][latest_status] == (8 if latest_status == "completed" else 2)
    assert result["status_counts"]["completed"] == (8 if latest_status == "completed" else 6)
    assert sum(result["status_counts"].values()) == result["created"]


@pytest.mark.parametrize("now", [utc(2026, 11, 22, 22, 59), utc(2026, 11, 22, 23), utc(2026, 11, 23, 1)])
def test_weekly_inventory_exact_shanghai_periods_scope_and_deleted(session_factory, now):
    with session_factory() as db:
        _inventory_report(db)
        _inventory_report(db, generation_no=2, status="failed", is_deleted=True)
        _inventory_report(db, template_code="structured")
        _inventory_report(db, report_type="monthly")
        _inventory_report(db, project_id=2, period_start=utc(2026, 11, 15, 16, 0, 1))
        _inventory_report(db, project_id=3, period_end=utc(2026, 11, 22, 15, 59, 59))
        _inventory_report(db, project_id=4, period_start=utc(2026, 11, 8, 16), period_end=utc(2026, 11, 15, 16))
        _inventory_report(db, project_id=5, period_start=utc(2026, 11, 22, 16), period_end=utc(2026, 11, 29, 16))
        _project(db).monitoring_paused = True
        db.commit()
        result = _snapshot(db, now)["weekly_report_inventory"]
    last = result["last_week"]
    assert last["created"] == last["version_rows"] == last["status_counts"]["completed"] == 1
    assert last["content_start"] == utc(2026, 11, 15, 16).timestamp()
    assert last["content_end"] == utc(2026, 11, 22, 16).timestamp()
    assert result["week_before_last"]["created"] == 1
    assert result["week_before_last"]["content_start"] == utc(2026, 11, 8, 16).timestamp()


def test_weekly_inventory_rollover_and_empty_period(session_factory):
    with session_factory() as db:
        _inventory_report(db)
        before = _snapshot(db, utc(2026, 11, 22, 15, 59))["weekly_report_inventory"]
        after = _snapshot(db, utc(2026, 11, 29, 16))["weekly_report_inventory"]
    assert before["last_week"]["created"] == 0
    assert after["last_week"]["created"] == 0
    assert after["week_before_last"]["created"] == 1
    assert after["last_week"]["query_complete"] == 1


def test_weekly_inventory_quota_does_not_publish_partial_counts(session_factory):
    with session_factory() as db:
        _inventory_report(db)
        _inventory_report(db, generation_no=2)
        result = collect_core_results_snapshot(db, now=utc(2026, 11, 23, 1),
            settings=SimpleNamespace(**{**vars(_Settings), "OBSERVABILITY_MAX_EXECUTION_LOGS": 2}))
    inventory = result["weekly_report_inventory"]["last_week"]
    assert inventory["query_complete"] == 0
    assert inventory["created"] is None
    assert inventory["version_rows"] is None
    assert inventory["status_counts"] == {}


@pytest.mark.parametrize("now,expected,outcome", [
    (utc(2026, 11, 22, 22, 59), 0, "not_yet_due"),
    (utc(2026, 11, 22, 23), 1, "in_progress"),
    (utc(2026, 11, 22, 23, 4), 1, "in_progress"),
    (utc(2026, 11, 22, 23, 6), 1, "anomaly"),
])
def test_weekly_due_exact_fire_and_dispatch_grace(session_factory, now, expected, outcome):
    with session_factory() as db:
        _schedule(db, task_type="competitive_subscription", cron_expr="0 7 * * mon")
        result = _snapshot(db, now)["weekly_reports"]["this_week"]
    assert result["schedule_expected"] == expected
    assert result["outcome"] == outcome
    assert result["planned_generation"] == utc(2026, 11, 22, 23).timestamp()


def test_weekly_truncated_schedules_hide_due_count_but_keep_report_facts(session_factory):
    class LimitedSettings(_Settings):
        OBSERVABILITY_MAX_SCHEDULES = 1

    with session_factory() as db:
        _schedule(db)  # consumes the single configuration row allowance
        _schedule(db, task_type="competitive_subscription", cron_expr="0 7 * * mon")
        _inventory_report(db)
        result = collect_core_results_snapshot(
            db, now=utc(2026, 11, 22, 23, 6), settings=LimitedSettings()
        )
    weekly = result["weekly_reports"]["this_week"]
    assert weekly["schedule_expected"] is None
    assert weekly["schedule_created"] == 0
    assert weekly["planned_generation"] is None
    assert weekly["outcome"] == "unknown"
    assert weekly["evidence_complete"] == 0
    assert weekly["unknown"]["schedules_truncated"] == 1
    assert result["weekly_report_inventory"]["last_week"]["created"] == 1
    assert result["weekly_report_inventory"]["last_week"]["query_complete"] == 1


def test_weekly_truncated_logs_hide_actual_count_but_keep_due_schedule(session_factory):
    class LimitedSettings(_Settings):
        OBSERVABILITY_MAX_EXECUTION_LOGS = 1

    with session_factory() as db:
        schedule = _schedule(db, task_type="competitive_subscription", cron_expr="0 7 * * mon")
        _log(db, schedule, planned=utc(2026, 11, 15, 23), business_status="completed", business_expected_count=0)
        _log(db, schedule, planned=utc(2026, 11, 22, 23), business_status="completed", business_expected_count=0)
        result = collect_core_results_snapshot(
            db, now=utc(2026, 11, 22, 23, 6), settings=LimitedSettings()
        )
    weekly = result["weekly_reports"]["this_week"]
    assert weekly["schedule_expected"] == 1
    assert weekly["schedule_created"] is None
    assert weekly["outcome"] == "unknown"
    assert weekly["evidence_complete"] == 0
    assert weekly["unknown"]["logs_truncated"] == 1
    assert result["weekly_report_inventory"]["last_week"]["query_complete"] == 1


def test_daily_run_all_completed_uses_planned_slot_and_stage_status(session_factory):
    now = utc(2026, 11, 19, 16, 30)  # 2026-11-20 00:30 Asia/Shanghai
    planned = utc(2026, 11, 19, 16, 0)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 5),
            completed_at=utc(2026, 11, 19, 16, 20),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _log(
            db,
            schedule,
            planned=planned,
            subject_type="monitor_run",
            subject_id=str(run.id),
            business_status="pending",
        )

        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["expected"] == 1
    assert today["created"] == 1
    assert today["scheduled_created"] == 1
    assert today["collection_completed"] == 1
    assert today["analysis_completed"] == 1
    assert today["completed"] == 1
    assert today["outcome"] == "all_completed"
    assert today["evidence_complete"] == 1
    assert today["not_completed"]["missed"] == 0


@pytest.mark.parametrize("window,days_ago", [("today", 0), ("yesterday", 1)])
@pytest.mark.parametrize("trigger_type", ["manual", "schedule"])
def test_daily_run_excludes_paused_project_runs_and_slots(
    session_factory, window, days_ago, trigger_type
):
    now = utc(2026, 11, 19, 16, 30)
    planned = utc(2026, 11, 19, 16, 0) - timedelta(days=days_ago)
    with session_factory() as db:
        _project(db, 2, monitoring_paused=True)
        for project_id in (1, 2):
            schedule = (
                _schedule(db, project_id=project_id)
                if trigger_type == "schedule"
                else None
            )
            run = _run(
                db,
                project_id=project_id,
                created_at=planned,
                completed_at=planned,
                trigger_type=trigger_type,
                triggered_by=schedule.id if schedule else None,
            )
            if schedule:
                _log(
                    db,
                    schedule,
                    planned=planned,
                    subject_type="monitor_run",
                    subject_id=str(run.id),
                    business_status="completed",
                )
        daily = _snapshot(db, now)["daily_runs"][window]

    assert daily["expected"] == (1 if trigger_type == "schedule" else 0)
    assert daily["scheduled_created"] == (1 if trigger_type == "schedule" else 0)
    for key in ("created", "collection_completed", "analysis_completed", "completed"):
        assert daily[key] == 1
    for key in ("status_counts", "collection_status_counts", "analysis_status_counts"):
        assert daily[key]["completed"] == 1
        assert sum(daily[key].values()) == 1
    assert sum(daily["not_completed"].values()) == 0
    assert daily["outcome"] == "all_completed"


def test_daily_run_paused_project_skip_is_not_missed(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        _project(db, monitoring_paused=True)
        schedule = _schedule(db)
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),
            status="skipped",
            skip_reason="project_paused",
            business_status="skipped",
        )
        result = _snapshot(db, now)

    daily = result["daily_runs"]["today"]
    assert daily["expected"] == 0
    assert daily["created"] == 0
    assert sum(daily["not_completed"].values()) == 0
    assert daily["outcome"] == "empty"
    tasks = {item["schedule_id"]: item for item in result["schedule_tasks"]["tasks"]}
    assert tasks[schedule.id]["state"] == "skipped"
    assert tasks[schedule.id]["skipped_executions"]["project_paused"] == 1


def test_daily_run_resumed_project_restores_existing_run_and_slot(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    planned = utc(2026, 11, 19, 16, 0)
    with session_factory() as db:
        project = _project(db, monitoring_paused=True)
        schedule = _schedule(db)
        run = _run(
            db,
            created_at=planned,
            completed_at=planned,
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _log(
            db,
            schedule,
            planned=planned,
            subject_type="monitor_run",
            subject_id=str(run.id),
            business_status="completed",
        )
        paused = _snapshot(db, now)["daily_runs"]["today"]
        project.monitoring_paused = False
        db.commit()
        resumed = _snapshot(db, now)["daily_runs"]["today"]

    assert paused["expected"] == paused["created"] == 0
    assert paused["outcome"] == "empty"
    assert resumed["expected"] == resumed["created"] == resumed["completed"] == 1
    assert resumed["outcome"] == "all_completed"


def test_daily_run_paused_projects_do_not_consume_query_caps(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    planned = utc(2026, 11, 19, 16, 0)
    with session_factory() as db:
        _project(db, 2, monitoring_paused=True)
        for project_id in (2, 1):
            schedule = _schedule(db, project_id=project_id)
            run = _run(
                db,
                project_id=project_id,
                created_at=planned,
                completed_at=planned,
                trigger_type="schedule",
                triggered_by=schedule.id,
            )
            _log(
                db,
                schedule,
                planned=planned,
                subject_type="monitor_run",
                subject_id=str(run.id),
                business_status="completed",
            )
        result = collect_core_results_snapshot(
            db,
            now=now,
            settings=SimpleNamespace(
                OBSERVABILITY_MAX_RUNS=1,
                OBSERVABILITY_MAX_SCHEDULES=1,
                OBSERVABILITY_MAX_EXECUTION_LOGS=1,
            ),
        )

    daily = result["daily_runs"]["today"]
    assert daily["evidence_complete"] == 1
    assert daily["expected"] == daily["created"] == daily["completed"] == 1
    assert daily["outcome"] == "all_completed"


def test_daily_run_truncated_active_logs_remain_unknown(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    planned = utc(2026, 11, 19, 16, 0)
    with session_factory() as db:
        for _ in range(2):
            schedule = _schedule(db)
            run = _run(
                db,
                created_at=planned,
                completed_at=planned,
                trigger_type="schedule",
                triggered_by=schedule.id,
            )
            _log(
                db,
                schedule,
                planned=planned,
                subject_type="monitor_run",
                subject_id=str(run.id),
                business_status="completed",
            )
        daily = collect_core_results_snapshot(
            db, now=now, settings=SimpleNamespace(OBSERVABILITY_MAX_EXECUTION_LOGS=1)
        )["daily_runs"]["today"]

    assert daily["evidence_complete"] == 0
    assert daily["unknown"]["logs_truncated"] == 1
    assert daily["outcome"] == "unknown"


@pytest.mark.parametrize("enabled,is_deleted", [(False, False), (True, True)])
def test_daily_run_preserves_existing_run_attribution_for_inactive_schedule(
    session_factory, enabled, is_deleted
):
    now = utc(2026, 11, 19, 16, 30)
    planned = utc(2026, 11, 19, 15, 55)  # 上海 11-19 23:55，跨午夜创建。
    with session_factory() as db:
        schedule = _schedule(db, enabled=enabled, is_deleted=is_deleted)
        run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 5),
            completed_at=utc(2026, 11, 19, 16, 20),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        log = _log(
            db,
            schedule,
            planned=planned,
            subject_type="monitor_run",
            subject_id=str(run.id),
            business_status="completed",
        )
        # 旧日志可能没有 scope 快照，计划归属仍应能沿 schedule_id 找回。
        log.scope_type = log.scope_id = None
        db.commit()
        result = _snapshot(db, now)

    assert result["daily_runs"]["today"]["created"] == 0
    assert result["daily_runs"]["yesterday"]["created"] == 1
    assert result["daily_runs"]["yesterday"]["completed"] == 1
    assert result["daily_runs"]["yesterday"]["unknown"]["missing_planned_time"] == 0


def test_daily_run_cross_midnight_attribution_by_planned_fire_time(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        before_midnight_run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 5),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 15, 0),  # 2026-11-19 23:00 北京时间
            subject_type="monitor_run",
            subject_id=str(before_midnight_run.id),
        )
        after_midnight_run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 6),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),  # 2026-11-20 00:00 北京时间
            subject_type="monitor_run",
            subject_id=str(after_midnight_run.id),
        )

        result = _snapshot(db, now)

    assert result["daily_runs"]["today"]["created"] == 1
    assert result["daily_runs"]["yesterday"]["created"] == 1
    assert result["daily_runs"]["today"]["scheduled_created"] == 1
    assert result["daily_runs"]["yesterday"]["scheduled_created"] == 1


def test_daily_run_in_progress_timeout_missed_and_zero_tasks(session_factory):
    now = utc(2026, 11, 20, 4, 0)  # 2026-11-20 12:00 Asia/Shanghai
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 4 * * *")  # 12:00 上海 = 04:00 UTC
        _run(
            db,
            created_at=utc(2026, 11, 20, 3, 55),
            status="collecting",
            collection_status="running",
            analysis_status="skipped",
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _run(
            db,
            created_at=utc(2026, 11, 19, 17, 0),  # 今日 01:00，超过 4h
            status="collecting",
            collection_status="running",
            analysis_status="skipped",
            trigger_type="manual",
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["expected"] == 1
    assert today["created"] == 2
    assert today["not_completed"]["in_progress"] >= 1
    assert today["not_completed"]["timed_out"] >= 1
    assert today["outcome"] == "anomaly"


def test_daily_run_zero_tasks_is_empty_not_completed(session_factory):
    now = utc(2026, 11, 20, 4, 0)
    with session_factory() as db:
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["expected"] == 0
    assert today["created"] == 0
    assert today["completed"] == 0
    assert today["outcome"] == "empty"
    assert today["evidence_complete"] == 1


def test_daily_run_analysis_skipped_is_not_completed(session_factory):
    now = utc(2026, 11, 20, 4, 0)
    with session_factory() as db:
        _run(
            db,
            created_at=utc(2026, 11, 20, 3, 0),
            status="completed",
            collection_status="completed",
            analysis_status="skipped",
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["completed"] == 1
    assert today["analysis_completed"] == 0
    assert today["not_completed"]["analysis_non_completed"] == 1
    assert today["outcome"] == "anomaly"


def test_daily_run_future_slot_is_in_progress_not_missed(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        _schedule(db, cron_expr="0 23 * * *")  # 今日 23:00 上海
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["expected"] == 1
    assert today["not_completed"]["not_yet_due"] == 1
    assert today["not_completed"]["missed"] == 0
    assert today["outcome"] == "in_progress"


def test_weekly_report_completed_and_content_week_are_separate(session_factory):
    now = utc(2026, 11, 19, 16, 30)  # 周五 00:30 上海
    with session_factory() as db:
        schedule = _schedule(
            db,
            task_type="competitive_subscription",
            cron_expr="0 7 * * mon",
        )
        planned = utc(2026, 11, 8, 23, 0)  # 2026-11-09 07:00 上海
        log = _log(
            db,
            schedule,
            planned=planned,
            business_status="dispatched",
            business_expected_count=2,
        )
        _report(
            db,
            log_id=log.id,
            status="completed",
            period_start=utc(2026, 11, 1, 16, 0),
            period_end=utc(2026, 11, 8, 16, 0),
            project_id=1,
        )
        _report(
            db,
            log_id=log.id,
            status="completed",
            period_start=utc(2026, 11, 1, 16, 0),
            period_end=utc(2026, 11, 8, 16, 0),
            project_id=2,
        )
        result = _snapshot(db, now)

    last = result["weekly_reports"]["last_week"]
    assert last["schedule_expected"] == 1
    assert last["schedule_created"] == 1
    assert last["expected"] == 2
    assert last["created"] == 2
    assert last["completed"] == 2
    assert last["outcome"] == "all_completed"
    # 生成周为 11-09～11-16，报告内容周为 11-02～11-09。
    assert last["content_start"] == utc(2026, 11, 1, 16, 0).timestamp()
    assert last["content_end"] == utc(2026, 11, 8, 16, 0).timestamp()
    assert last["generation_start"] == utc(2026, 11, 8, 16, 0).timestamp()


def test_weekly_report_missing_and_not_yet_due(session_factory):
    now = utc(2026, 11, 15, 22, 0)  # 2026-11-16 06:00 上海，本周一 07:00 前
    with session_factory() as db:
        schedule = _schedule(
            db,
            task_type="competitive_subscription",
            cron_expr="0 7 * * mon",
        )
        planned = utc(2026, 11, 8, 23, 0)
        log = _log(
            db,
            schedule,
            planned=planned,
            business_status="dispatched",
            business_expected_count=2,
        )
        _report(
            db,
            log_id=log.id,
            status="completed",
            period_start=utc(2026, 11, 1, 16, 0),
            period_end=utc(2026, 11, 8, 16, 0),
        )
        result = _snapshot(db, now)

    last = result["weekly_reports"]["last_week"]
    assert last["expected"] == 2
    assert last["created"] == 1
    assert last["completed"] == 1
    assert last["not_completed"]["missing"] == 1
    assert last["outcome"] == "anomaly"

    this = result["weekly_reports"]["this_week"]
    assert this["outcome"] == "not_yet_due"
    assert this["schedule_expected"] == 0


def test_weekly_historical_log_without_business_evidence_is_unknown(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(
            db,
            task_type="competitive_subscription",
            cron_expr="0 7 * * mon",
        )
        _log(db, schedule, planned=utc(2026, 11, 8, 23, 0))  # business_status NULL
        result = _snapshot(db, now)

    last = result["weekly_reports"]["last_week"]
    assert last["outcome"] == "unknown"
    assert last["evidence_complete"] == 0
    assert last["unknown"]["historical_without_business_evidence"] == 1


def test_schedule_task_unfinished_task_count_vs_execution_count(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 18, 16, 0),
            status="failed",
            error_code="broker_dispatch_failed",
            business_status="pending",
        )
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),
            status="failed",
            error_code="broker_dispatch_failed",
            business_status="pending",
        )
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    assert summary["unfinished_tasks"] == 1
    assert summary["unfinished_executions"] == 2
    task = next(
        item
        for item in result["schedule_tasks"]["tasks"]
        if item["schedule_id"] == schedule.id
    )
    assert task["unfinished"] == 1
    assert task["unfinished_executions"]["failed"] == 2


def test_schedule_task_skipped_disabled_and_historical_unknown(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        skipped_schedule = _schedule(db, cron_expr="0 0 * * *")
        for planned in (utc(2026, 11, 18, 16, 0), utc(2026, 11, 19, 16, 0)):
            _log(
                db,
                skipped_schedule,
                planned=planned,
                status="skipped",
                skip_reason="running_run_exists",
                business_status="pending",
            )
        disabled_schedule = _schedule(
            db, cron_expr="0 0 * * *", enabled=False
        )
        _log(
            db,
            disabled_schedule,
            planned=utc(2026, 11, 19, 16, 0),
            status="failed",
            error_code="handler_pre_dispatch_failed",
        )
        deleted_schedule = _schedule(
            db, cron_expr="0 0 * * *", is_deleted=True
        )
        _log(
            db,
            deleted_schedule,
            planned=utc(2026, 11, 19, 16, 0),
            status="failed",
            error_code="handler_pre_dispatch_failed",
        )
        historical = _schedule(db, cron_expr="0 0 * * *")
        _log(
            db,
            historical,
            planned=utc(2026, 11, 19, 16, 0),
            status="success",
            subject_type=None,
            business_status=None,
        )
        result = _snapshot(db, now)

    tasks = {item["schedule_id"]: item for item in result["schedule_tasks"]["tasks"]}
    assert disabled_schedule.id not in tasks
    assert deleted_schedule.id not in tasks
    assert tasks[skipped_schedule.id]["state"] == "skipped"
    assert tasks[skipped_schedule.id]["skipped_executions"]["running_run_exists"] == 2
    assert tasks[skipped_schedule.id]["unfinished"] == 0
    assert tasks[historical.id]["state"] == "unknown"
    assert tasks[historical.id]["unknown"]["historical_without_subject"] == 1
    assert result["schedule_tasks"]["summary"]["evidence_complete"] == 0


def test_schedule_task_invalid_config_is_unknown(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        _schedule(db, cron_expr="not-a-cron")
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    assert summary["evidence_complete"] == 0
    task = result["schedule_tasks"]["tasks"][0]
    assert task["state"] == "unknown"
    assert task["unknown"]["invalid_schedule_config"] == 1


def test_schedule_task_child_evidence_for_optimization_and_skeleton(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        optimization_schedule = _schedule(
            db, task_type="optimization_analysis", cron_expr="0 6 * * mon"
        )
        optimization_log = _log(
            db,
            optimization_schedule,
            planned=utc(2026, 11, 16, 22, 0),
            business_status="dispatched",
            business_expected_count=1,
        )
        db.add(
            OptimizationAnalysis(
                project_id=1,
                target_brand_id=1,
                period_start=utc(2026, 11, 9, 16, 0),
                period_end=utc(2026, 11, 16, 16, 0),
                monitor_run_ids=[],
                status="failed",
                schedule_execution_log_id=optimization_log.id,
            )
        )
        skeleton_schedule = _schedule(
            db, task_type="skeleton_analysis", cron_expr="0 22 * * sun"
        )
        skeleton_log = _log(
            db,
            skeleton_schedule,
            planned=utc(2026, 11, 15, 14, 0),
            business_status="dispatched",
            business_expected_count=1,
        )
        db.add(
            SkeletonAnalysisRun(
                project_id=1,
                status="partial_success",
                window_start=utc(2026, 11, 8, 16, 0),
                window_end=utc(2026, 11, 15, 14, 0),
                top_n=10,
                schedule_execution_log_id=skeleton_log.id,
            )
        )
        db.commit()
        result = _snapshot(db, now)

    tasks = {item["schedule_id"]: item for item in result["schedule_tasks"]["tasks"]}
    assert tasks[optimization_schedule.id]["state"] == "failed", tasks[
        optimization_schedule.id
    ]
    assert tasks[skeleton_schedule.id]["state"] == "partial_success", tasks[
        skeleton_schedule.id
    ]


def test_schedule_task_direct_worker_evidence(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(
            db,
            task_type="fact_integrity_audit",
            trigger_type="interval",
            interval_seconds=86400,
            anchor_at=utc(2026, 11, 18, 0, 0),
        )
        for planned in (utc(2026, 11, 18, 0, 0), utc(2026, 11, 19, 0, 0)):
            _log(
                db,
                schedule,
                planned=planned,
                business_status="completed",
                business_expected_count=1,
            )
        result = _snapshot(db, now)

    task = next(
        item
        for item in result["schedule_tasks"]["tasks"]
        if item["schedule_id"] == schedule.id
    )
    assert task["state"] == "completed"
    assert task["unfinished"] == 0


def test_all_registered_task_types_have_completion_evidence_mapping():
    from app.observability.core_results import TASK_EVIDENCE_SOURCES
    from app.scheduler.platform_schedules import build_platform_task_registry

    registry = build_platform_task_registry()
    assert set(TASK_EVIDENCE_SOURCES) == set(registry.task_types)
    assert len(TASK_EVIDENCE_SOURCES) == 11


def test_daily_run_due_slot_without_run_is_missed(session_factory):
    now = utc(2026, 11, 19, 16, 30)  # 2026-11-20 00:30 Asia/Shanghai
    with session_factory() as db:
        _schedule(db, cron_expr="0 0 * * *")
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["expected"] == 1
    assert today["created"] == 0
    assert today["not_completed"]["missed"] == 1
    assert today["outcome"] == "anomaly"


def test_schedule_task_config_change_skip_is_not_failure(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        for planned in (utc(2026, 11, 18, 16, 0), utc(2026, 11, 19, 16, 0)):
            _log(
                db,
                schedule,
                planned=planned,
                status="skipped",
                skip_reason="config_changed_before_fire",
            )
        result = _snapshot(db, now)

    task = result["schedule_tasks"]["tasks"][0]
    assert task["state"] == "skipped"
    assert task["skipped_executions"]["config_changed_before_fire"] == 2
    assert task["unfinished"] == 0


def test_monitor_run_dispatched_without_run_is_in_progress_then_timeout(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),
            business_status="pending",
        )
        result = _snapshot(db, now)
    task = result["schedule_tasks"]["tasks"][0]
    assert task["state"] == "in_progress"

    later = utc(2026, 11, 20, 4, 0)  # 超过 monitor_run 8h 允许时限
    with session_factory() as db:
        result = _snapshot(db, later)
    task = result["schedule_tasks"]["tasks"][0]
    assert task["state"] == "timed_out"


def test_query_cap_marks_evidence_incomplete_instead_of_zero(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        _schedule(db, cron_expr="0 0 * * *")
        _schedule(db, cron_expr="0 0 * * *")

        class _TinySettings(_Settings):
            OBSERVABILITY_MAX_SCHEDULES = 1

        result = collect_core_results_snapshot(db, now=now, settings=_TinySettings())

    assert result["schedule_tasks"]["summary"]["evidence_complete"] == 0
    assert result["daily_runs"]["today"]["evidence_complete"] == 0
    assert result["daily_runs"]["today"]["outcome"] == "unknown"


def test_schedule_task_timezone_converts_to_beijing_window(session_factory):
    """任务配置时区先算计划时刻，再换算北京时间；每日 12:00 New York
    对应北京时间次日 01:00。"""
    now = utc(2026, 11, 20, 4, 0)  # 2026-11-20 12:00 Beijing
    with session_factory() as db:
        schedule = _schedule(
            db,
            cron_expr="0 12 * * *",
            timezone_name="America/New_York",
        )
        result = _snapshot(db, now)

    task = result["schedule_tasks"]["tasks"][0]
    # 2026-11-19 12:00 EST == 2026-11-19 17:00 UTC == 2026-11-20 01:00 Beijing
    assert task["latest_expected"] == utc(2026, 11, 19, 17, 0).timestamp()
    assert task["next_expected"] == utc(2026, 11, 20, 17, 0).timestamp()


def test_daily_run_partial_failed_cancelled_are_anomalies(session_factory):
    now = utc(2026, 11, 20, 4, 0)
    with session_factory() as db:
        _run(
            db,
            created_at=utc(2026, 11, 20, 1, 0),
            status="partial_success",
            collection_status="partial_success",
            analysis_status="completed",
        )
        _run(
            db,
            created_at=utc(2026, 11, 20, 2, 0),
            status="failed",
            collection_status="failed",
            analysis_status="skipped",
        )
        _run(
            db,
            created_at=utc(2026, 11, 20, 3, 0),
            status="cancelled",
            collection_status="cancelled",
            analysis_status="skipped",
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["created"] == 3
    assert today["completed"] == 0
    assert today["status_counts"]["partial_success"] == 1
    assert today["status_counts"]["failed"] == 1
    assert today["status_counts"]["cancelled"] == 1
    assert today["not_completed"]["terminal_non_completed"] == 3
    assert today["outcome"] == "anomaly"


def test_zero_expected_count_does_not_hide_existing_pending_children(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(
            db, task_type="competitive_subscription", cron_expr="0 7 * * mon"
        )
        log = _log(
            db,
            schedule,
            planned=utc(2026, 11, 8, 23, 0),
            business_status="dispatched",
            business_expected_count=0,
        )
        _report(
            db,
            log_id=log.id,
            status="pending",
            period_start=utc(2026, 11, 1, 16, 0),
            period_end=utc(2026, 11, 8, 16, 0),
        )
        result = _snapshot(db, now)

    last = result["weekly_reports"]["last_week"]
    assert last["created"] == 1
    assert last["completed"] == 0
    assert last["not_completed"]["pending"] == 1
    assert last["outcome"] == "in_progress"


def test_direct_worker_skipped_or_partial_is_not_completed(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        skipped_schedule = _schedule(
            db,
            task_type="work_citation_daily_maintenance",
            cron_expr="0 4 * * *",
        )
        for planned in (utc(2026, 11, 17, 20, 0), utc(2026, 11, 18, 20, 0)):
            _log(
                db,
                skipped_schedule,
                planned=planned,
                business_status="skipped",
                business_expected_count=1,
            )
        partial_schedule = _schedule(
            db,
            task_type="work_citation_projection_recovery",
            cron_expr="0 0 * * *",
        )
        for planned in (utc(2026, 11, 18, 16, 0), utc(2026, 11, 19, 16, 0)):
            _log(
                db,
                partial_schedule,
                planned=planned,
                business_status="partial_success",
                business_expected_count=1,
            )
        result = _snapshot(db, now)

    tasks = {item["schedule_id"]: item for item in result["schedule_tasks"]["tasks"]}
    assert tasks[skipped_schedule.id]["state"] == "skipped"
    assert tasks[skipped_schedule.id]["unfinished"] == 0
    assert tasks[partial_schedule.id]["state"] == "partial_success"
    assert tasks[partial_schedule.id]["unfinished"] == 1


def test_daily_run_historical_missing_planned_gap_stays_on_its_created_day(
    session_factory,
):
    """回看窗口只用于跨午夜计划 Run；历史缺口不得计入今天。"""
    now = utc(2026, 11, 19, 16, 30)  # 2026-11-20 00:30 Asia/Shanghai
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        today_run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 5),
            completed_at=utc(2026, 11, 19, 16, 20),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),
            subject_type="monitor_run",
            subject_id=str(today_run.id),
        )
        # 昨天创建的计划 Run 没有执行日志 subject 关联，缺口只属于昨天。
        _run(
            db,
            created_at=utc(2026, 11, 18, 16, 5),
            completed_at=utc(2026, 11, 18, 16, 20),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    yesterday = result["daily_runs"]["yesterday"]
    assert today["unknown"]["missing_planned_time"] == 0
    assert today["not_completed"]["unknown"] == 0
    assert today["outcome"] == "all_completed"
    assert yesterday["unknown"]["missing_planned_time"] == 1


def test_daily_run_own_missing_planned_gap_keeps_unknown(session_factory):
    """目标日自身的关联缺口仍为 unknown，不能为让面板变绿而清零。"""
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        _run(
            db,
            created_at=utc(2026, 11, 19, 16, 5),
            completed_at=utc(2026, 11, 19, 16, 20),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["unknown"]["missing_planned_time"] == 1
    assert today["not_completed"]["unknown"] == 1
    assert today["evidence_complete"] == 1
    assert today["outcome"] != "all_completed"


def test_daily_run_cross_midnight_created_run_keeps_planned_day(session_factory):
    now = utc(2026, 11, 20, 16, 30)  # 2026-11-21 00:30 Asia/Shanghai
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="55 23 * * *")
        run = _run(
            db,
            created_at=utc(2026, 11, 20, 16, 5),  # 2026-11-21 00:05 上海
            completed_at=utc(2026, 11, 20, 16, 20),
            trigger_type="schedule",
            triggered_by=schedule.id,
        )
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 20, 15, 55),  # 2026-11-20 23:55 上海
            subject_type="monitor_run",
            subject_id=str(run.id),
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    yesterday = result["daily_runs"]["yesterday"]
    assert today["created"] == 0
    assert today["unknown"]["missing_planned_time"] == 0
    assert yesterday["created"] == 1
    assert yesterday["scheduled_created"] == 1
    assert yesterday["outcome"] == "all_completed"


def test_daily_run_window_is_left_closed_right_open_across_utc_boundary(
    session_factory,
):
    now = utc(2026, 11, 20, 4, 0)  # 2026-11-20 12:00 Asia/Shanghai
    with session_factory() as db:
        _run(db, created_at=utc(2026, 11, 19, 16, 0))  # 上海 11-20 00:00
        _run(db, created_at=utc(2026, 11, 20, 16, 0))  # 上海 11-21 00:00
        result = _snapshot(db, now)

    assert result["daily_runs"]["today"]["created"] == 1
    assert result["daily_runs"]["yesterday"]["created"] == 0


def test_daily_run_scheduled_partial_and_analysis_skipped_keep_stage_counts(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        completed_schedule = _schedule(db, cron_expr="0 0 * * *")
        completed_run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 5),
            completed_at=utc(2026, 11, 19, 16, 20),
            trigger_type="schedule",
            triggered_by=completed_schedule.id,
        )
        _log(
            db,
            completed_schedule,
            planned=utc(2026, 11, 19, 16, 0),
            subject_type="monitor_run",
            subject_id=str(completed_run.id),
        )
        partial_schedule = _schedule(db, cron_expr="5 0 * * *")
        partial_run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 6),
            completed_at=utc(2026, 11, 19, 16, 20),
            status="partial_success",
            collection_status="partial_success",
            analysis_status="completed",
            trigger_type="schedule",
            triggered_by=partial_schedule.id,
        )
        _log(
            db,
            partial_schedule,
            planned=utc(2026, 11, 19, 16, 5),
            subject_type="monitor_run",
            subject_id=str(partial_run.id),
        )
        skipped_schedule = _schedule(db, cron_expr="10 0 * * *")
        skipped_run = _run(
            db,
            created_at=utc(2026, 11, 19, 16, 11),
            completed_at=utc(2026, 11, 19, 16, 20),
            analysis_status="skipped",
            trigger_type="schedule",
            triggered_by=skipped_schedule.id,
        )
        _log(
            db,
            skipped_schedule,
            planned=utc(2026, 11, 19, 16, 10),
            subject_type="monitor_run",
            subject_id=str(skipped_run.id),
        )
        result = _snapshot(db, now)

    today = result["daily_runs"]["today"]
    assert today["created"] == 3
    assert today["completed"] == 2
    assert today["collection_completed"] == 2
    assert today["analysis_completed"] == 2
    assert today["status_counts"]["partial_success"] == 1
    assert today["analysis_status_counts"]["skipped"] == 1
    assert today["not_completed"]["terminal_non_completed"] == 1
    assert today["not_completed"]["analysis_non_completed"] == 1
    assert today["outcome"] == "anomaly"


def test_schedule_unknown_tasks_count_distinct_tasks_not_evidence_records(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(db, cron_expr="0 0 * * *")
        for planned in (utc(2026, 11, 18, 16, 0), utc(2026, 11, 19, 16, 0)):
            _log(db, schedule, planned=planned, status="success")
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    task = next(
        item
        for item in result["schedule_tasks"]["tasks"]
        if item["schedule_id"] == schedule.id
    )
    assert summary["unknown_tasks"] == 1
    assert summary["unknown_evidence_records"] == 2
    assert task["unknown"]["historical_without_subject"] == 2


def test_schedule_unknown_task_with_multiple_reasons_counts_once(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(
            db, task_type="fact_integrity_audit", cron_expr="0 0 * * *"
        )
        _log(db, schedule, planned=utc(2026, 11, 18, 16, 0))
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),
            business_status="unexpected",
        )
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    task = next(
        item
        for item in result["schedule_tasks"]["tasks"]
        if item["schedule_id"] == schedule.id
    )
    assert summary["unknown_tasks"] == 1
    assert summary["unknown_evidence_records"] == 2
    assert task["unknown"] == {
        "historical_without_business_evidence": 1,
        "unknown_status": 1,
    }


def test_schedule_unknown_tasks_only_counts_enabled_undeleted_tasks(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        first = _schedule(db, cron_expr="0 0 * * *")
        _log(db, first, planned=utc(2026, 11, 19, 16, 0))
        second = _schedule(db, cron_expr="0 0 * * *")
        _log(db, second, planned=utc(2026, 11, 19, 16, 0))
        disabled = _schedule(db, cron_expr="0 0 * * *", enabled=False)
        _log(db, disabled, planned=utc(2026, 11, 19, 16, 0))
        deleted = _schedule(db, cron_expr="0 0 * * *", is_deleted=True)
        _log(db, deleted, planned=utc(2026, 11, 19, 16, 0))
        result = _snapshot(db, now)

    tasks = {item["schedule_id"]: item for item in result["schedule_tasks"]["tasks"]}
    summary = result["schedule_tasks"]["summary"]
    assert disabled.id not in tasks
    assert deleted.id not in tasks
    assert len(tasks) == 2
    assert summary["unknown_tasks"] == 2
    assert summary["unknown_tasks"] <= len(tasks)
    assert summary["unknown_evidence_records"] == 2


def test_schedule_latest_completed_with_historical_unknown_still_counts_task(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(
            db, task_type="fact_integrity_audit", cron_expr="0 0 * * *"
        )
        _log(db, schedule, planned=utc(2026, 11, 18, 16, 0))
        _log(
            db,
            schedule,
            planned=utc(2026, 11, 19, 16, 0),
            business_status="completed",
            business_expected_count=1,
        )
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    task = next(
        item
        for item in result["schedule_tasks"]["tasks"]
        if item["schedule_id"] == schedule.id
    )
    assert task["state"] == "completed"
    assert summary["unknown_tasks"] == 1
    assert summary["unknown_evidence_records"] == 1


def test_schedule_latest_unknown_without_reason_dict_still_counts_task(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        # 2 月 31 日永不触发：有有效配置，但没有最近/下一个计划时刻。
        schedule = _schedule(db, cron_expr="0 0 31 2 *")
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    task = next(
        item
        for item in result["schedule_tasks"]["tasks"]
        if item["schedule_id"] == schedule.id
    )
    assert task["state"] == "unknown"
    assert task["unknown"] == {}
    assert summary["unknown_tasks"] == 1
    assert summary["unknown_evidence_records"] == 0


def test_schedule_unknown_tasks_zero_when_all_evidence_completed(session_factory):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        schedule = _schedule(
            db, task_type="fact_integrity_audit", cron_expr="0 0 * * *"
        )
        for planned in (utc(2026, 11, 18, 16, 0), utc(2026, 11, 19, 16, 0)):
            _log(
                db,
                schedule,
                planned=planned,
                business_status="completed",
                business_expected_count=1,
            )
        result = _snapshot(db, now)

    summary = result["schedule_tasks"]["summary"]
    assert summary["unknown_tasks"] == 0
    assert summary["unknown_evidence_records"] == 0
    assert summary["evidence_complete"] == 1


def test_schedule_query_truncation_is_not_reported_as_all_tasks_unknown(
    session_factory,
):
    now = utc(2026, 11, 19, 16, 30)
    with session_factory() as db:
        first = _schedule(
            db, task_type="fact_integrity_audit", cron_expr="0 0 * * *"
        )
        _log(
            db,
            first,
            planned=utc(2026, 11, 19, 16, 0),
            business_status="completed",
            business_expected_count=1,
        )
        _schedule(db, task_type="fact_integrity_audit", cron_expr="0 0 * * *")

        class _TinySettings(_Settings):
            OBSERVABILITY_MAX_SCHEDULES = 1

        result = collect_core_results_snapshot(
            db, now=now, settings=_TinySettings()
        )

    summary = result["schedule_tasks"]["summary"]
    assert summary["evidence_complete"] == 0
    assert summary["unknown_tasks"] == 0
    assert summary["unknown_evidence_records"] == 0
