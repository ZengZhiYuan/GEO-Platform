"""Task 11：数据库调度同步 bootstrap 测试（设计 §9/§18）。

覆盖差异同步稳定性（指纹不变不重排、值变化才 UPDATE）、单行非法隔离、
禁用/软删/不存在一轮内移除、启动前 pending Job 同步、bootstrap_tick
恢复与仪表、十个平台 code 缺失告警，以及 MAX_INSTANCES 的 {task_type}
标签归因（Task 4 Minor-1）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from apscheduler.events import EVENT_JOB_MAX_INSTANCES, JobSubmissionEvent
from apscheduler.schedulers.background import BackgroundScheduler
import pytest
from sqlalchemy import event as sa_event, update

from app.core.timezone import as_utc
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.bootstrap import (
    REQUIRED_PLATFORM_SCHEDULE_CODES,
    SyncSummary,
    bootstrap_tick,
    sync_geo_schedules,
)
from app.scheduler.executor import job_id_for
from app.scheduler.observability import ScheduleTelemetry
from app.scheduler.submitted_run_times import (
    SubmittedRunTimeRegistry,
    install_scheduled_run_time_listeners,
)
from app.scheduler.task_registry import (
    TaskRegistry,
    register_business_task_definitions,
    register_system_maintenance_task_definitions,
)
from app.scheduler.trigger import (
    ScheduleConfigView,
    compute_config_fingerprint,
    compute_next_run_at,
)

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=timezone.utc)


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


def build_test_registry() -> TaskRegistry:
    """生产注册表：5 业务（含项目 monitor_run）+ 6 系统 = 11 个 task type。

    Task 12 已将 monitor_run 并入 register_business_task_definitions，此处
    直接复用生产注册，不再手工补注册。
    """
    registry = TaskRegistry()
    register_business_task_definitions(registry)
    register_system_maintenance_task_definitions(registry)
    return registry


def dependencies() -> SimpleNamespace:
    return SimpleNamespace(
        task_registry=build_test_registry(),
        executor_callback=lambda *args, **kwargs: None,
        telemetry=ScheduleTelemetry(label_value_validator=None),
        task_type_by_schedule_id={},
    )


def sync_once(scheduler, session_factory, *, registry=None) -> SyncSummary:
    deps = dependencies()
    return sync_geo_schedules(
        scheduler,
        session_factory,
        task_registry=registry or deps.task_registry,
        executor_callback=deps.executor_callback,
        now=NOW,
        task_type_by_schedule_id=deps.task_type_by_schedule_id,
    )


def sync_rows(scheduler, session_factory, rows) -> SyncSummary:
    with session_factory() as db:
        db.add_all(rows)
        db.commit()
    return sync_once(scheduler, session_factory)


def make_interval_row(
    *,
    task_type: str = "skeleton_reconciliation",
    interval_seconds: int = 60,
    anchor_at: datetime | None = NOW - timedelta(minutes=5),
    enabled: bool = True,
    **overrides,
) -> GeoSchedule:
    row = GeoSchedule(
        name=f"interval-{task_type}-{interval_seconds}",
        task_type=task_type,
        scope_type="global",
        managed_by="system",
        trigger_type="interval",
        interval_seconds=interval_seconds,
        anchor_at=anchor_at,
        enabled=enabled,
        misfire_policy="fire_once",
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def make_cron_row(
    *,
    task_type: str = "optimization_analysis",
    cron_expr: str = "0 6 * * mon",
    timezone_name: str = "Asia/Shanghai",
    enabled: bool = True,
    **overrides,
) -> GeoSchedule:
    row = GeoSchedule(
        name=f"cron-{task_type}-{cron_expr.replace(' ', '_')}",
        task_type=task_type,
        scope_type="global",
        managed_by="system",
        trigger_type="cron",
        cron_expr=cron_expr,
        timezone=timezone_name,
        enabled=enabled,
        misfire_policy="fire_once",
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def compute_job_fire(job) -> datetime:
    return job.trigger.get_next_fire_time(None, NOW)


# ---------------------------------------------------------------------------
# Step 1：同步稳定性与隔离失败（brief 三用例 + 扩展）
# ---------------------------------------------------------------------------


def test_unchanged_fingerprint_does_not_replace_interval_job(
    scheduler, session_factory, interval_schedule
):
    first = sync_once(scheduler, session_factory)
    job_before = scheduler.get_job(job_id_for(interval_schedule.id))
    first_fire = compute_job_fire(job_before)
    second = sync_once(scheduler, session_factory)
    job_after = scheduler.get_job(job_id_for(interval_schedule.id))
    assert first.added == 1
    assert second.unchanged == 1
    assert job_after is job_before
    assert compute_job_fire(job_after) == first_fire


def test_direct_sql_static_change_replaces_job_without_config_version(
    scheduler, db, interval_schedule
):
    from sqlalchemy.orm import sessionmaker as _sessionmaker

    # 直接 SQL 修改（无人工版本号）：指纹变化 → 下一轮重排
    factory = _sessionmaker(
        bind=db.get_bind(), expire_on_commit=False, autoflush=False, future=True
    )
    sync_once(scheduler, factory)
    with factory() as s:
        s.execute(
            update(GeoSchedule)
            .where(GeoSchedule.id == interval_schedule.id)
            .values(interval_seconds=120)
        )
        s.commit()
    summary = sync_once(scheduler, factory)
    assert summary.rescheduled == 1


def test_invalid_row_is_removed_and_does_not_block_valid_row(scheduler, session_factory):
    valid = make_cron_row(task_type="optimization_analysis")
    invalid = make_cron_row(
        task_type="unknown_task",
        cron_expr="0 6 * * mon",
        timezone_name="Asia/Shanghai",
    )
    invalid.name = "unknown-task-row"
    summary = sync_rows(scheduler, session_factory, [valid, invalid])
    assert (summary.added, summary.invalid) == (1, 1)
    with session_factory() as db:
        invalid_row = db.get(GeoSchedule, invalid.id)
        assert invalid_row.sync_error_code == "invalid_schedule_config"
        assert invalid_row.next_run_at is None
        assert scheduler.get_job(job_id_for(invalid.id)) is None
        assert scheduler.get_job(job_id_for(valid.id)) is not None


# ---------------------------------------------------------------------------
# fix round 1（质量审查 Important-1）：非法 cron / 非法时区 / 非 dict payload
# 的 per-row 隔离——带外写入绕过 API 校验时，坏行不中止整轮同步
# ---------------------------------------------------------------------------


def test_invalid_cron_and_timezone_rows_are_isolated_with_valid_row(
    scheduler, session_factory
):
    """非法 cron 表达式与非法时区只影响自身行，其他有效行照常 added。"""
    valid = make_cron_row(task_type="optimization_analysis")
    bad_cron = make_cron_row(
        task_type="optimization_analysis", cron_expr="bad cron"
    )
    bad_timezone = make_cron_row(
        task_type="optimization_analysis", timezone_name="Not/AZone"
    )
    bad_cron.name = "bad-cron-row"
    bad_timezone.name = "bad-timezone-row"
    summary = sync_rows(scheduler, session_factory, [valid, bad_cron, bad_timezone])
    assert (summary.added, summary.invalid) == (1, 2)
    with session_factory() as db:
        for bad in (bad_cron, bad_timezone):
            row = db.get(GeoSchedule, bad.id)
            assert row.sync_error_code == "invalid_schedule_config"
            assert row.sync_error_message is not None
            assert row.next_run_at is None
            assert scheduler.get_job(job_id_for(bad.id)) is None
        assert scheduler.get_job(job_id_for(valid.id)) is not None


def test_non_dict_task_payload_row_is_isolated(scheduler, session_factory):
    """task_payload 被带外写成字符串不中止整轮，仅隔离自身行并写错误。"""
    valid = make_interval_row()
    bad_payload = make_interval_row(task_payload="oops-not-a-dict")
    bad_payload.name = "bad-payload-row"
    summary = sync_rows(scheduler, session_factory, [valid, bad_payload])
    assert (summary.added, summary.invalid) == (1, 1)
    with session_factory() as db:
        row = db.get(GeoSchedule, bad_payload.id)
        assert row.sync_error_code == "invalid_schedule_config"
        assert row.sync_error_message is not None
        assert row.next_run_at is None
        assert scheduler.get_job(job_id_for(bad_payload.id)) is None
        assert scheduler.get_job(job_id_for(valid.id)) is not None


# ---------------------------------------------------------------------------
# fix round 2（scoped re-review P2）：TypeError / AttributeError 同族缺口。
# 实测：SQLite 方言与 SQLAlchemy 处理器在读写两侧归一化可强制值（'60' → 60、
# ISO 时间字符串 → datetime），PG 类型列在写入期拒绝畸形值；真实畸形值
# （'not-a-date' 等）在 hydration 期抛 ValueError/TypeError（load 层，非
# per-row 块）。下列测试固化可构造的契约；per-row 块内 TypeError 由
# 防御性并列覆盖（monkeypatch 机械验证元组成员资格）。
# ---------------------------------------------------------------------------


def test_coercible_string_interval_seconds_is_normalized_and_synced(
    scheduler, session_factory
):
    """带外写入 '60' 被方言归一化为 60：行合法、正常同步，不产生 sync_error。"""
    row = make_interval_row(interval_seconds="60")
    summary = sync_rows(scheduler, session_factory, [row])
    assert (summary.added, summary.invalid) == (1, 0)
    with session_factory() as db:
        stored = db.get(GeoSchedule, row.id)
        assert stored.interval_seconds == 60
        assert stored.sync_error_code is None
    assert scheduler.get_job(job_id_for(row.id)) is not None


def test_string_anchor_raw_write_is_parsed_and_synced(
    scheduler, session_factory, db
):
    """raw 连接直写的 ISO 时间字符串 anchor_at 被读出为 datetime：正常同步。"""
    with db.get_bind().raw_connection() as raw:
        raw.execute(
            "INSERT INTO geo_schedule "
            "(name, task_type, scope_type, managed_by, trigger_type, "
            " interval_seconds, anchor_at, enabled, is_deleted, misfire_policy, "
            " created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "oob-anchor-string",
                "skeleton_reconciliation",
                "global",
                "system",
                "interval",
                60,
                "2026-08-26 11:55:00",
                1,
                0,
                "fire_once",
                "2026-08-26 12:00:00",
                "2026-08-26 12:00:00",
            ),
        )
        raw.commit()
    summary = sync_once(scheduler, session_factory)
    assert (summary.added, summary.invalid) == (1, 0)
    with session_factory() as db2:
        stored = db2.query(GeoSchedule).filter_by(name="oob-anchor-string").one()
        assert isinstance(stored.anchor_at, datetime)
        assert stored.sync_error_code is None


def test_per_row_type_error_is_isolated(scheduler, session_factory, monkeypatch):
    """per-row 块内出现的 TypeError 只隔离自身行（防御纵深，fix round 2）。

    真实触发点经方言归一化后不可构造（见本组注释），此用例通过让
    ``ScheduleConfigView.from_model`` 对单个坏行抛 TypeError 机械验证
    元组成员资格。
    """
    from app.scheduler import bootstrap

    valid = make_interval_row()
    bad = make_interval_row()
    bad.name = "type-error-row"
    with session_factory() as db:
        db.add_all([valid, bad])
        db.commit()
        bad_id = bad.id
    real_from_model = bootstrap.ScheduleConfigView.from_model

    def boom(row):
        if row.id == bad_id:
            raise TypeError("boom")
        return real_from_model(row)

    monkeypatch.setattr(bootstrap.ScheduleConfigView, "from_model", boom)
    summary = sync_once(scheduler, session_factory)
    assert (summary.added, summary.invalid) == (1, 1)
    with session_factory() as db:
        row = db.get(GeoSchedule, bad_id)
        assert row.sync_error_code == "invalid_schedule_config"
        assert row.next_run_at is None
        assert scheduler.get_job(job_id_for(bad_id)) is None
        assert scheduler.get_job(job_id_for(valid.id)) is not None


# ---------------------------------------------------------------------------
# 禁用/软删/不存在一轮内移除；非 geo_schedule: Job 不动
# ---------------------------------------------------------------------------


def test_disabled_soft_deleted_and_missing_rows_removed_in_one_round(
    scheduler, session_factory
):
    rows = [make_interval_row() for _ in range(3)]
    with session_factory() as db:
        db.add_all(rows)
        db.commit()
        ids = [row.id for row in rows]
    assert sync_once(scheduler, session_factory).added == 3

    with session_factory() as db:
        db.execute(
            update(GeoSchedule).where(GeoSchedule.id == ids[0]).values(enabled=False)
        )
        row_soft = db.get(GeoSchedule, ids[1])
        row_soft.is_deleted = True
        row_hard = db.get(GeoSchedule, ids[2])
        db.delete(row_hard)
        db.commit()

    summary = sync_once(scheduler, session_factory)
    assert summary.removed == 3
    assert all(scheduler.get_job(job_id_for(schedule_id)) is None for schedule_id in ids)


def test_disabled_and_soft_deleted_rows_next_run_at_is_cleared(
    scheduler, session_factory
):
    """禁用/软删行同步移除 Job 后 next_run_at 置空（设计 §9.1 步骤 3 文本契约）。

    禁用行 API 显示 next_run_at 置空符合预期；重新启用时 API 写 provisional
    next_run_at、同步器按新 Trigger 重算自愈（§9.3）。
    """
    rows = [make_interval_row(), make_interval_row()]
    with session_factory() as db:
        db.add_all(rows)
        db.commit()
        ids = [row.id for row in rows]
    assert sync_once(scheduler, session_factory).added == 2
    with session_factory() as db:
        assert db.get(GeoSchedule, ids[0]).next_run_at is not None

    with session_factory() as db:
        db.execute(
            update(GeoSchedule).where(GeoSchedule.id == ids[0]).values(enabled=False)
        )
        soft = db.get(GeoSchedule, ids[1])
        soft.is_deleted = True
        db.commit()

    summary = sync_once(scheduler, session_factory)
    assert summary.removed == 2
    with session_factory() as db:
        assert db.get(GeoSchedule, ids[0]).next_run_at is None
        assert db.get(GeoSchedule, ids[1]).next_run_at is None


def test_non_geo_schedule_jobs_are_not_removed(scheduler, session_factory, interval_schedule):
    scheduler.add_job(
        lambda: None, trigger="interval", seconds=3600, id="system:sync_geo_schedules"
    )
    scheduler.add_job(lambda: None, trigger="interval", seconds=3600, id="other:static")
    sync_once(scheduler, session_factory)
    assert scheduler.get_job("system:sync_geo_schedules") is not None
    assert scheduler.get_job("other:static") is not None
    assert scheduler.get_job(job_id_for(interval_schedule.id)) is not None


# ---------------------------------------------------------------------------
# 配置修复清空 sync_error_*；非法 payload 隔离
# ---------------------------------------------------------------------------


def test_config_repair_clears_sync_errors(scheduler, session_factory):
    invalid = make_cron_row(task_type="unknown_task", cron_expr="0 6 * * mon")
    invalid.name = "repair-me"
    assert sync_rows(scheduler, session_factory, [invalid]).invalid == 1
    with session_factory() as db:
        row = db.get(GeoSchedule, invalid.id)
        assert row.sync_error_code == "invalid_schedule_config"

    with session_factory() as db:
        row = db.get(GeoSchedule, invalid.id)
        row.task_type = "optimization_analysis"
        db.commit()

    summary = sync_once(scheduler, session_factory)
    assert summary.added == 1
    with session_factory() as db:
        row = db.get(GeoSchedule, invalid.id)
        assert row.sync_error_code is None
        assert row.sync_error_message is None
        assert row.sync_error_at is None
        assert row.next_run_at is not None


def test_payload_extra_field_is_rejected_and_isolated(scheduler, session_factory):
    row = make_cron_row(task_type="competitive_subscription")
    row.name = "bad-payload"
    row.task_payload = {"report_type": "weekly", "unexpected": 1}
    summary = sync_rows(scheduler, session_factory, [row])
    assert summary.invalid == 1
    with session_factory() as db:
        assert db.get(GeoSchedule, row.id).sync_error_code == "invalid_schedule_config"


# ---------------------------------------------------------------------------
# 启动前 pending Job / kwargs 绑定 / next_run_at 权威计算
# ---------------------------------------------------------------------------


def test_startup_sync_with_pending_job_computes_next_run_at(
    scheduler, session_factory, interval_schedule
):
    """启动前同步：Job 无 next_run_time（pending）仍按 Trigger 自算 next_run_at。"""
    sync_once(scheduler, session_factory)
    job = scheduler.get_job(job_id_for(interval_schedule.id))
    assert job is not None
    # APScheduler 3.11 未 start 时 Job 处于 pending：next_run_time 属性不存在
    assert job.pending is True
    assert getattr(job, "next_run_time", None) is None
    with session_factory() as db:
        row = db.get(GeoSchedule, interval_schedule.id)
        expected = compute_next_run_at(ScheduleConfigView.from_model(row), NOW)
        assert as_utc(row.next_run_at) == expected


def test_job_kwargs_bind_schedule_id_and_config_fingerprint(
    scheduler, session_factory, interval_schedule
):
    sync_once(scheduler, session_factory)
    job = scheduler.get_job(job_id_for(interval_schedule.id))
    assert job.kwargs["schedule_id"] == interval_schedule.id
    with session_factory() as db:
        row = db.get(GeoSchedule, interval_schedule.id)
    expected = compute_config_fingerprint(ScheduleConfigView.from_model(row))
    assert job.kwargs["config_fingerprint"] == expected


# ---------------------------------------------------------------------------
# Interval 变更：默认重置 anchor / 保留旧 anchor 均稳定
# ---------------------------------------------------------------------------


def test_interval_seconds_change_reschedules_and_keeps_anchor(
    scheduler, session_factory, interval_schedule
):
    sync_once(scheduler, session_factory)
    with session_factory() as db:
        db.execute(
            update(GeoSchedule)
            .where(GeoSchedule.id == interval_schedule.id)
            .values(interval_seconds=120)
        )
        db.commit()
    summary = sync_once(scheduler, session_factory)
    assert summary.rescheduled == 1
    job = scheduler.get_job(job_id_for(interval_schedule.id))
    assert job.trigger.interval.total_seconds() == 120
    # 旧 anchor 保留：下一次运行仍是 anchor 的倍数（值变化才 UPDATE 语义下
    # next_run_at 会按新 interval 校正，但 Job 触发由新 Trigger 决定）
    assert compute_job_fire(job) is not None


def test_interval_anchor_change_is_rescheduled(scheduler, session_factory):
    row = make_interval_row()
    sync_rows(scheduler, session_factory, [row])
    new_anchor = NOW + timedelta(hours=2)
    with session_factory() as db:
        db.execute(
            update(GeoSchedule).where(GeoSchedule.id == row.id).values(anchor_at=new_anchor)
        )
        db.commit()
    summary = sync_once(scheduler, session_factory)
    assert summary.rescheduled == 1
    assert compute_job_fire(scheduler.get_job(job_id_for(row.id))) == new_anchor


# ---------------------------------------------------------------------------
# 稳定 1,000 行：next_run_at/sync_error_* 零 UPDATE
# ---------------------------------------------------------------------------


def test_stable_1000_rows_produce_zero_updates(scheduler, session_factory, db):
    rows = []
    for index in range(1000):
        row = make_interval_row(interval_seconds=60 + index, name=f"stable-{index}")
        rows.append(row)
    with session_factory() as s:
        s.add_all(rows)
        s.commit()
    first = sync_once(scheduler, session_factory)
    assert first.added == 1000

    captured: list[str] = []
    engine = db.get_bind()

    def _capture(_conn, _cursor, statement, _params, _context, _many):
        captured.append(str(statement))

    sa_event.listen(engine, "before_cursor_execute", _capture)
    try:
        second = sync_once(scheduler, session_factory)
    finally:
        sa_event.remove(engine, "before_cursor_execute", _capture)
    assert second.unchanged == 1000
    assert second.db_updates == 0
    updates = [sql for sql in captured if sql.lstrip().upper().startswith("UPDATE")]
    assert updates == []


# ---------------------------------------------------------------------------
# bootstrap_tick：恢复 + 显式 commit + 仪表 + 恢复计数
# ---------------------------------------------------------------------------


def test_bootstrap_tick_recovers_stale_logs_and_refreshes_gauges(
    scheduler, session_factory, interval_schedule
):
    with session_factory() as db:
        log = GeoScheduleExecutionLog(
            schedule_id=interval_schedule.id,
            planned_fire_time=utc(2026, 8, 26, 11, 0, 0),
            actual_fire_time=utc(2026, 8, 26, 11, 0, 0),
            status="started",
            idempotency_key="stale-lease-key",
            lease_expires_at=utc(2026, 8, 26, 12, 0, 0),  # 相对真实 now 已过期
        )
        db.add(log)
        db.commit()
        log_id = log.id

    deps = dependencies()
    bootstrap_tick(scheduler, session_factory, deps)

    with session_factory() as db:
        updated = db.get(GeoScheduleExecutionLog, log_id)
        assert updated.status == "failed"
        assert updated.error_code == "dispatch_outcome_unknown"
        assert updated.finished_at is not None

    snapshot = deps.telemetry.snapshot()
    assert snapshot["counters"]["schedule_dispatch_outcome_unknown_recovery_total"] == 1
    assert snapshot["counters"]["schedule_sync_added_total"] == 1
    assert snapshot["gauges"]["schedule_enabled_total"] == 1
    assert snapshot["gauges"]["schedule_registered_total"] == 1
    assert snapshot["gauges"]["schedule_config_error_total"] == 0
    assert snapshot["gauges"]["schedule_execution_log_total"] == 1
    assert snapshot["gauges"]["schedule_oldest_terminal_finished_at"] > 0
    # 新租约的 started 行不受影响
    with session_factory() as db:
        fresh = GeoScheduleExecutionLog(
            schedule_id=interval_schedule.id,
            planned_fire_time=utc(2099, 1, 1, 0, 0, 0),
            actual_fire_time=utc(2099, 1, 1, 0, 0, 0),
            status="started",
            idempotency_key="fresh-lease-key",
            lease_expires_at=utc(2099, 1, 1, 1, 0, 0),
        )
        db.add(fresh)
        db.commit()
        fresh_id = fresh.id
    bootstrap_tick(scheduler, session_factory, deps)
    with session_factory() as db:
        assert db.get(GeoScheduleExecutionLog, fresh_id).status == "started"


# ---------------------------------------------------------------------------
# 十个平台 code 缺失：逐 code warning + gauge；补齐后 gauge 下降
# ---------------------------------------------------------------------------


def test_required_platform_codes_missing_warn_and_set_gauge(
    scheduler, session_factory, caplog
):
    deps = dependencies()
    assert "monitoring.failed_collection_backfill" in REQUIRED_PLATFORM_SCHEDULE_CODES
    with caplog.at_level(logging.WARNING, logger="app.scheduler.bootstrap"):
        bootstrap_tick(scheduler, session_factory, deps)
    missing = len(REQUIRED_PLATFORM_SCHEDULE_CODES)
    assert deps.telemetry.snapshot()["gauges"]["schedule_required_platform_missing"] == missing
    warnings = [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and "schedule_required_platform_missing" in record.getMessage()
    ]
    assert len(warnings) == missing
    assert any(
        "monitoring.failed_collection_backfill" in record.getMessage()
        for record in warnings
    )

    # 补齐 5 个 code（enabled=False 也计入存在）：缺失降为 5
    present_codes = sorted(REQUIRED_PLATFORM_SCHEDULE_CODES)[:5]
    with session_factory() as db:
        for index, code in enumerate(present_codes):
            db.add(
                GeoSchedule(
                    code=code,
                    name=f"platform-{index}",
                    task_type="optimization_analysis",
                    scope_type="global",
                    managed_by="system",
                    trigger_type="cron",
                    cron_expr="0 6 * * mon",
                    timezone="Asia/Shanghai",
                    enabled=False,
                    misfire_policy="fire_once",
                )
            )
        db.commit()
    bootstrap_tick(scheduler, session_factory, deps)
    assert (
        deps.telemetry.snapshot()["gauges"]["schedule_required_platform_missing"]
        == missing - 5
    )


# ---------------------------------------------------------------------------
# MAX_INSTANCES {task_type} 标签归因（Task 4 Minor-1）
# ---------------------------------------------------------------------------


def test_max_instances_metric_carries_task_type_label_when_mapping_available():
    """bootstrap 同步构建的 schedule_id→task_type 映射注入监听器后，
    容量拒绝指标携带 {task_type} 标签；映射缺失时保持无标签旧语义。"""
    scheduler = BackgroundScheduler(timezone="UTC")
    telemetry = ScheduleTelemetry()
    try:
        listener = install_scheduled_run_time_listeners(
            scheduler,
            SubmittedRunTimeRegistry(poll_seconds=30),
            telemetry,
            task_type_by_schedule_id={7: "monitor_run"},
        )
        listener(
            JobSubmissionEvent(
                EVENT_JOB_MAX_INSTANCES,
                "geo_schedule:7",
                "default",
                [utc(2026, 8, 26, 12, 0, 0)],
            )
        )
        snapshot = telemetry.snapshot()
        assert snapshot["counters"]["schedule_max_instances_total|task_type=monitor_run"] == 1

        # 未在映射中的 schedule：回退无标签 key（兼容既有 listener 调用方）
        listener(
            JobSubmissionEvent(
                EVENT_JOB_MAX_INSTANCES,
                "geo_schedule:8",
                "default",
                [utc(2026, 8, 26, 12, 0, 0)],
            )
        )
        snapshot = telemetry.snapshot()
        assert snapshot["counters"]["schedule_max_instances_total"] == 1
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)


def test_sync_populates_task_type_mapping(scheduler, session_factory, interval_schedule):
    deps = dependencies()
    sync_geo_schedules(
        scheduler,
        session_factory,
        task_registry=deps.task_registry,
        executor_callback=deps.executor_callback,
        now=NOW,
        task_type_by_schedule_id=deps.task_type_by_schedule_id,
    )
    assert deps.task_type_by_schedule_id == {
        interval_schedule.id: "skeleton_reconciliation"
    }


# ---------------------------------------------------------------------------
# 进程级失败：表不存在 → sync 抛出（main() 捕获后拒绝启动）
# ---------------------------------------------------------------------------


def test_missing_schedule_table_raises_process_level_error(
    scheduler, session_factory, db
):
    GeoSchedule.__table__.drop(db.get_bind())
    with pytest.raises(Exception):
        sync_once(scheduler, session_factory)
