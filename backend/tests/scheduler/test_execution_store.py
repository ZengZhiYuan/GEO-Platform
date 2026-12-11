"""Task 5：执行日志幂等、租约、失败槽位重试与清理存储层测试。

覆盖设计 §9.4/§9.5/§10/§11 与 brief Step 1/2：
活跃 started 槽位不被重取；过期 started 只收敛为 dispatch_outcome_unknown 且不重放；
monitor_run 白名单错误在 3600 秒窗口内复用原日志重试并递增 attempt_count；
unknown/默认任务/窗口外不重试；success/skipped 去重；MonitorRun 终态联动；
Executor 终态写与 Actor subject 回填两种提交顺序列所有权互不覆盖；
复合 keyset 清理按 finished_at 批次删除且绝不删除 started。
"""

import sqlite3
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.timezone import as_utc
from app.geo_monitoring.models import MonitorRun
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.execution_store import (
    is_idempotency_key_conflict,  # 白盒：约束来源判定（fix round 1）
    acquire_execution,
    backfill_subject,
    finish_execution,
    purge_finished_schedule_execution_logs,
    record_business_outcome,
    recover_stale_schedule_executions,
)
from app.scheduler.task_registry import (
    EmptyPayload,
    ScheduleExecutionResult,
    TaskDefinition,
)


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


def slot_key(schedule: GeoSchedule, planned: datetime) -> str:
    # 与 execution_store 的幂等键生成保持一致，才能命中唯一键冲突分支
    return f"schedule:{schedule.id}:{planned.isoformat()}"


def _noop_handler(context, *, session_factory=None):
    return ScheduleExecutionResult(status="success")


def monitor_definition() -> TaskDefinition:
    return TaskDefinition(
        task_type="monitor_run",
        allowed_scopes={"project"},
        allowed_trigger_types={"cron", "interval"},
        payload_model=EmptyPayload,
        execute=_noop_handler,
        retry_failed_slot=True,
        failed_slot_retry_window_seconds=3600,
        retryable_error_codes={"broker_dispatch_failed", "handler_pre_dispatch_failed"},
    )


def default_definition(task_type="default_task") -> TaskDefinition:
    return TaskDefinition(
        task_type=task_type,
        allowed_scopes={"project"},
        allowed_trigger_types={"cron"},
        payload_model=EmptyPayload,
        execute=_noop_handler,
        retry_failed_slot=False,
        failed_slot_retry_window_seconds=None,
        retryable_error_codes=set(),
    )


@pytest.fixture
def project_schedule(db) -> GeoSchedule:
    schedule = GeoSchedule(
        name="hourly",
        code=None,
        task_class="business",
        task_type="monitor_run",
        scope_type="project",
        scope_id=7,
        managed_by="project",
        trigger_type="cron",
        cron_expr="0 * * * *",
        timezone="UTC",
        enabled=True,
    )
    db.add(schedule)
    db.commit()
    return schedule


@pytest.fixture
def handler_spy():
    class _Spy:
        def __init__(self) -> None:
            self.calls = 0

    return _Spy()


@pytest.fixture
def failed_slot(db):
    def make(
        schedule: GeoSchedule,
        error_code: str | None,
        *,
        attempt_count: int = 1,
        planned: datetime | None = None,
        status: str = "failed",
        subject_type: str | None = None,
        subject_id: str | None = None,
    ) -> GeoScheduleExecutionLog:
        planned = planned or utc(2026, 8, 26)
        log = GeoScheduleExecutionLog(
            schedule_id=schedule.id,
            planned_fire_time=planned,
            actual_fire_time=planned,
            status=status,
            error_code=error_code,
            finished_at=planned,
            attempt_count=attempt_count,
            idempotency_key=slot_key(schedule, planned),
            subject_type=subject_type,
            subject_id=subject_id,
        )
        db.add(log)
        db.commit()
        return log

    return make


def seed_execution_logs(
    db,
    *,
    terminal_older: int = 0,
    terminal_newer: int = 0,
    started_older: int = 0,
) -> None:
    schedule = GeoSchedule(
        name="purge-seed",
        task_class="business",
        task_type="monitor_run",
        scope_type="project",
        scope_id=11,
        trigger_type="cron",
        enabled=True,
    )
    db.add(schedule)
    db.commit()
    for index in range(terminal_older):
        db.add(
            GeoScheduleExecutionLog(
                schedule_id=schedule.id,
                planned_fire_time=utc(2026, 1, index % 28 + 1),
                actual_fire_time=utc(2026, 1, index % 28 + 1),
                status="failed",
                error_code="broker_dispatch_failed",
                finished_at=utc(2026, 4, index % 28 + 1),
                attempt_count=1,
                idempotency_key=f"purge-terminal-old-{index}",
            )
        )
    for index in range(terminal_newer):
        db.add(
            GeoScheduleExecutionLog(
                schedule_id=schedule.id,
                planned_fire_time=utc(2026, 6, 1),
                actual_fire_time=utc(2026, 6, 1),
                status="success",
                finished_at=utc(2026, 6, 2),
                attempt_count=1,
                idempotency_key=f"purge-terminal-new-{index}",
            )
        )
    for index in range(started_older):
        db.add(
            GeoScheduleExecutionLog(
                schedule_id=schedule.id,
                planned_fire_time=utc(2026, 1, 1),
                actual_fire_time=utc(2026, 1, 1),
                status="started",
                lease_expires_at=utc(2026, 1, 2),
                attempt_count=1,
                idempotency_key=f"purge-started-old-{index}",
            )
        )
    db.commit()


def count_status(db, status: str) -> int:
    return db.scalar(
        select(func.count())
        .select_from(GeoScheduleExecutionLog)
        .where(GeoScheduleExecutionLog.status == status)
    )


def _make_run(db, *, status: str) -> MonitorRun:
    run = MonitorRun(
        run_no=f"MR-{status}-{status in ('failed',)}",
        project_id=7,
        prompt_set_id=1,
        prompt_set_version="v1",
        status=status,
        trigger_type="schedule",
    )
    db.add(run)
    db.commit()
    return run


# ---------- 租约与重试状态机 ----------


def test_active_started_slot_is_not_reacquired(db, project_schedule):
    first = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    second = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0, 30),
        lease_seconds=60,
    )
    assert first.acquired is True
    assert second.acquired is False
    assert second.execution_log_id == first.execution_log_id


def test_expired_started_becomes_unknown_without_retry(db, project_schedule, handler_spy):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    recovered = recover_stale_schedule_executions(
        db, now=utc(2026, 8, 26, 0, 1, 1), batch_size=100
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert (recovered, log.status, log.error_code, log.attempt_count) == (
        1,
        "failed",
        "dispatch_outcome_unknown",
        1,
    )
    assert handler_spy.calls == 0


def test_monitor_explicit_failure_retries_inside_3600_seconds(db, project_schedule, failed_slot):
    failed_slot(
        project_schedule,
        "broker_dispatch_failed",
        attempt_count=1,
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 59),
        lease_seconds=60,
    )
    assert result.acquired is True
    assert result.attempt_count == 2


def test_retry_transition_renews_lease_and_clears_error(db, project_schedule, failed_slot):
    failed_slot(
        project_schedule,
        "handler_pre_dispatch_failed",
        attempt_count=1,
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 30),
        lease_seconds=60,
    )
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    assert result.acquired is True
    assert log.status == "started"
    assert log.attempt_count == 2
    assert as_utc(log.lease_expires_at) == utc(2026, 8, 26, 0, 31)
    assert log.finished_at is None
    assert log.error_code is None
    assert log.error_message is None


def test_unknown_failure_is_never_retried(db, project_schedule, failed_slot):
    failed_slot(
        project_schedule,
        "dispatch_outcome_unknown",
        attempt_count=1,
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 30),
        lease_seconds=60,
    )
    assert result.acquired is False
    assert result.attempt_count == 1
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    assert log.status == "failed"
    assert log.error_code == "dispatch_outcome_unknown"


def test_default_task_failure_is_not_retried(db, project_schedule, failed_slot):
    failed_slot(
        project_schedule,
        "broker_dispatch_failed",
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=default_definition(),
        now=utc(2026, 8, 26, 0, 30),
        lease_seconds=60,
    )
    assert result.acquired is False
    assert result.attempt_count == 1


def test_retry_outside_window_is_rejected(db, project_schedule, failed_slot):
    failed_slot(
        project_schedule,
        "broker_dispatch_failed",
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 1, 0, 1),
        lease_seconds=60,
    )
    assert result.acquired is False
    assert result.attempt_count == 1


def test_terminal_success_and_skipped_are_deduplicated(db, project_schedule, failed_slot):
    failed_slot(
        project_schedule,
        None,
        status="success",
        planned=utc(2026, 8, 26, 0, 0),
    )
    success = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 1),
        lease_seconds=60,
    )
    assert success.acquired is False
    assert success.existing_status == "success"

    failed_slot(
        project_schedule,
        None,
        status="skipped",
        planned=utc(2026, 8, 26, 1, 0),
    )
    skipped = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 1, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 1, 1),
        lease_seconds=60,
    )
    assert skipped.acquired is False
    assert skipped.existing_status == "skipped"


def test_non_failed_monitor_run_blocks_retry(db, project_schedule, failed_slot):
    run = _make_run(db, status="collecting")
    failed_slot(
        project_schedule,
        None,
        status="success",
        subject_type="monitor_run",
        subject_id=str(run.id),
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 30),
        lease_seconds=60,
    )
    assert result.acquired is False
    assert result.attempt_count == 1
    assert result.existing_status == "success"


def test_failed_monitor_run_allows_retry(db, project_schedule, failed_slot):
    run = _make_run(db, status="failed")
    failed_slot(
        project_schedule,
        None,
        status="success",
        subject_type="monitor_run",
        subject_id=str(run.id),
        planned=utc(2026, 8, 26, 0, 0),
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 30),
        lease_seconds=60,
    )
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    assert result.acquired is True
    assert result.attempt_count == 2
    assert log.status == "started"
    assert log.attempt_count == 2


def test_acquire_creates_snapshot_log_with_lease(db, project_schedule):
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    assert result.acquired is True
    assert result.existing_status is None
    assert result.reason == "created"
    assert log.status == "started"
    assert log.attempt_count == 1
    assert as_utc(log.lease_expires_at) == utc(2026, 8, 26, 0, 1)
    assert (
        log.schedule_code,
        log.task_class,
        log.task_type,
        log.trigger_type,
        log.scope_type,
        log.scope_id,
    ) == (None, "business", "monitor_run", "cron", "project", 7)


# ---------- 条件终态写与 subject 回填列所有权 ----------


def test_finish_does_not_overwrite_subject_and_backfill_keeps_terminal(
    db, project_schedule
):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    assert (
        backfill_subject(
            db,
            acquired.execution_log_id,
            subject_type="monitor_run",
            subject_id="42",
        )
        is True
    )
    assert (
        finish_execution(
            db,
            acquired.execution_log_id,
            owned_attempt=1,
            status="success",
            now=utc(2026, 8, 26, 0, 0, 10),
        )
        is True
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert (
        log.status,
        as_utc(log.finished_at),
        log.subject_type,
        log.subject_id,
    ) == ("success", utc(2026, 8, 26, 0, 0, 10), "monitor_run", "42")


def test_backfill_after_finish_does_not_touch_terminal_columns(db, project_schedule):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 1, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 1, 0),
        lease_seconds=60,
    )
    assert (
        finish_execution(
            db,
            acquired.execution_log_id,
            owned_attempt=1,
            status="skipped",
            now=utc(2026, 8, 26, 1, 0, 5),
            skip_reason="no_candidates",
        )
        is True
    )
    assert (
        backfill_subject(
            db,
            acquired.execution_log_id,
            subject_type="monitor_run",
            subject_id="43",
        )
        is True
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert (
        log.status,
        log.skip_reason,
        log.subject_type,
        log.subject_id,
    ) == ("skipped", "no_candidates", "monitor_run", "43")


def test_finish_with_wrong_attempt_count_is_lease_lost(db, project_schedule):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 2, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 2, 0),
        lease_seconds=60,
    )
    assert (
        finish_execution(
            db,
            acquired.execution_log_id,
            owned_attempt=2,
            status="success",
            now=utc(2026, 8, 26, 2, 0, 10),
        )
        is False
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert log.status == "started"
    assert log.finished_at is None


# ---------- 过期 started 恢复 ----------


def test_recover_skips_active_lease_and_converges_stale_in_batches(
    db, project_schedule
):
    # active 租约 600 秒 → 0:10:00 过期；stale 租约 60 秒 → 0:05:00 过期；
    # 恢复时刻 0:05:01 只收敛 stale，active 保持 started
    active = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=600,
    )
    stale = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 4),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 4),
        lease_seconds=60,
    )
    assert (
        recover_stale_schedule_executions(
            db, now=utc(2026, 8, 26, 0, 5, 1), batch_size=1
        )
        == 1
    )
    assert db.get(GeoScheduleExecutionLog, active.execution_log_id).status == "started"
    stale_log = db.get(GeoScheduleExecutionLog, stale.execution_log_id)
    assert stale_log.status == "failed"
    assert stale_log.error_code == "dispatch_outcome_unknown"


def test_acquire_converges_expired_started_to_unknown(db, project_schedule):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    result = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 1, 1),
        lease_seconds=60,
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert result.acquired is False
    assert log.status == "failed"
    assert log.error_code == "dispatch_outcome_unknown"
    assert log.attempt_count == 1
    assert as_utc(log.finished_at) == utc(2026, 8, 26, 0, 1, 1)


# ---------- 日志清理 ----------


def test_purge_uses_finished_at_id_keyset_and_never_deletes_started(db):
    seed_execution_logs(db, terminal_older=3, terminal_newer=1, started_older=1)
    deleted = purge_finished_schedule_execution_logs(
        db, cutoff=utc(2026, 5, 1), batch_size=2
    )
    assert deleted == 3
    assert count_status(db, "started") == 1
    assert count_status(db, "success") == 1
    assert count_status(db, "failed") == 0


def test_purge_is_idempotent_and_advances_cursor(db):
    seed_execution_logs(db, terminal_older=3)
    assert (
        purge_finished_schedule_execution_logs(
            db, cutoff=utc(2026, 5, 1), batch_size=2
        )
        == 3
    )
    assert (
        purge_finished_schedule_execution_logs(
            db, cutoff=utc(2026, 5, 1), batch_size=2
        )
        == 0
    )


# ---------- fix round 1：约束来源判定 / 防御上限 / 租约边界 ----------


class _FakePgDiag:
    def __init__(self, constraint_name: str | None) -> None:
        self.constraint_name = constraint_name


class _FakePgError(Exception):
    """模拟 psycopg2 风格带结构化 ``diag.constraint_name`` 的驱动异常。"""

    def __init__(self, constraint_name: str | None) -> None:
        super().__init__("fake postgres error")
        self.diag = _FakePgDiag(constraint_name)


@pytest.mark.parametrize(
    ("orig", "expected"),
    [
        # SQLite 方言：无结构化 diag，按消息文本识别
        (
            sqlite3.IntegrityError(
                "UNIQUE constraint failed: "
                "geo_schedule_execution_log.idempotency_key"
            ),
            True,
        ),
        (sqlite3.IntegrityError("FOREIGN KEY constraint failed"), False),
        (
            sqlite3.IntegrityError(
                "CHECK constraint failed: ck_geo_monitor_run_status"
            ),
            False,
        ),
        # PostgreSQL：结构化 constraint_name
        (_FakePgError("uq_geo_schedule_execution_log_idempotency_key"), True),
        (
            _FakePgError(
                "geo_schedule_execution_log_schedule_id_fkey"
            ),
            False,
        ),
        # 无 diag 驱动的消息回退（asyncpg 等）
        (
            Exception(
                'duplicate key value violates unique constraint '
                '"uq_geo_schedule_execution_log_idempotency_key"'
            ),
            True,
        ),
        (
            Exception(
                'insert or update on table '
                '"geo_schedule_execution_log" violates foreign key '
                'constraint '
                '"geo_schedule_execution_log_schedule_id_fkey"'
            ),
            False,
        ),
        (Exception("database is locked"), False),
    ],
)
def test_is_idempotency_key_conflict_distinguishes_constraint_sources(
    orig, expected
):
    exc = IntegrityError("INSERT INTO ...", {}, orig)
    assert is_idempotency_key_conflict(exc) is expected


def test_acquire_re_raises_foreign_key_conflict_without_spinning(
    db, project_schedule
):
    """SQLite 开启外键约束后，调度行被并发硬删除时 FK 冲突必须原样抛出。

    修复前：FK 冲突被误判为幂等冲突，进入 rollback→重查→continue 无界循环；
    修复后：非幂等键约束立即 re-raise，本测试立即收到 IntegrityError。
    """
    raw = db.bind.raw_connection()
    try:
        raw.execute("PRAGMA foreign_keys=ON")
    finally:
        raw.close()
    db.delete(project_schedule)
    db.commit()
    with pytest.raises(IntegrityError):
        acquire_execution(
            db,
            project_schedule,
            planned=utc(2026, 8, 26, 0, 0),
            definition=monitor_definition(),
            now=utc(2026, 8, 26, 0, 0),
            lease_seconds=60,
        )


def test_acquire_caps_runaway_idempotency_conflict_loop(
    db, project_schedule, monkeypatch
):
    """极端场景：冲突行存在但重查恒不可见 → 达到上限后放弃而不是无限 spin。"""
    acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    calls = {"n": 0}

    def scalar_that_loses_the_row(*args, **kwargs):
        calls["n"] += 1
        return None

    monkeypatch.setattr(db, "scalar", scalar_that_loses_the_row)
    with pytest.raises(RuntimeError, match="disappeared repeatedly"):
        acquire_execution(
            db,
            project_schedule,
            planned=utc(2026, 8, 26, 0, 0),
            definition=monitor_definition(),
            now=utc(2026, 8, 26, 0, 0),
            lease_seconds=60,
        )
    # 3 次容忍重试（重查各 1 次），第 4 次冲突在重查前即触发上限
    assert calls["n"] == 3


def test_recover_converges_at_exact_lease_expiry_moment(db, project_schedule):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    assert acquired.acquired is True
    # lease_expires_at == now（0:01:00）；<= 语义在边界时刻必须命中
    assert (
        recover_stale_schedule_executions(
            db, now=utc(2026, 8, 26, 0, 1), batch_size=10
        )
        == 1
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert log.status == "failed"
    assert log.error_code == "dispatch_outcome_unknown"
    assert log.attempt_count == 1


def test_recover_skips_one_second_before_lease_expiry(db, project_schedule):
    acquired = acquire_execution(
        db,
        project_schedule,
        planned=utc(2026, 8, 26, 0, 0),
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    assert acquired.acquired is True
    # lease_expires_at == 0:01:00，0:00:59 尚未过期：不得收敛
    assert (
        recover_stale_schedule_executions(
            db, now=utc(2026, 8, 26, 0, 0, 59), batch_size=10
        )
        == 0
    )
    log = db.get(GeoScheduleExecutionLog, acquired.execution_log_id)
    assert log.status == "started"
    assert log.error_code is None


# ---------- fix round 2：NULL 租约遗留行收敛 / recover evaluate 崩溃 ----------


def test_acquire_converges_started_with_null_lease(
    db, project_schedule, failed_slot
):
    """Release A 遗留写入路径产生的 started + NULL 租约行（幂等键同格式）
    必须被 acquire 兜底收敛为 dispatch_outcome_unknown，槽位不得永久滞留
    （fix round 2 / P1）。"""
    planned = utc(2026, 8, 26, 0, 0)
    legacy = failed_slot(
        project_schedule, None, status="started", planned=planned
    )
    assert legacy.lease_expires_at is None
    result = acquire_execution(
        db,
        project_schedule,
        planned=planned,
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 1),
        lease_seconds=60,
    )
    assert result.acquired is False
    assert result.reason == "lease_expired"
    log = db.get(GeoScheduleExecutionLog, legacy.id)
    assert log.status == "failed"
    assert log.error_code == "dispatch_outcome_unknown"
    assert log.attempt_count == 1
    assert as_utc(log.finished_at) == utc(2026, 8, 26, 0, 1)


def test_recover_converges_started_with_null_lease(
    db, project_schedule, failed_slot
):
    """recover 同样兜底收敛 started + NULL 租约遗留行，不依赖 acquire 触发
    也能清理（fix round 2 / P1；理由见 fix report：无租约即无活跃执行）。"""
    planned = utc(2026, 8, 26, 0, 0)
    legacy = failed_slot(
        project_schedule, None, status="started", planned=planned
    )
    assert (
        recover_stale_schedule_executions(
            db, now=utc(2026, 8, 26, 0, 5), batch_size=10
        )
        == 1
    )
    log = db.get(GeoScheduleExecutionLog, legacy.id)
    assert log.status == "failed"
    assert log.error_code == "dispatch_outcome_unknown"
    assert log.attempt_count == 1


def test_recover_with_db_loaded_instance_skips_evaluate_crash(
    db, project_schedule
):
    """identity map 含 DB 读回实例（SQLite naive datetime）时，recover 的
    UPDATE 不得在 evaluate 同步策略中抛 naive/aware TypeError，且同 session
    后续读取能拿到收敛结果（fix round 2 / P2）。"""
    planned = utc(2026, 8, 26, 0, 0)
    log = GeoScheduleExecutionLog(
        schedule_id=project_schedule.id,
        planned_fire_time=planned,
        actual_fire_time=planned,
        finished_at=planned,
        status="started",
        attempt_count=1,
        idempotency_key=slot_key(project_schedule, planned),
        lease_expires_at=utc(2026, 8, 26, 0, 4),  # 已过期
    )
    db.add(log)
    db.commit()
    # 从 DB 重新加载使 lease_expires_at 变为 naive（SQLite 不保留 tzinfo）
    db.expire(log)
    assert log.status == "started"
    assert (
        recover_stale_schedule_executions(
            db, now=utc(2026, 8, 26, 0, 5), batch_size=10
        )
        == 1
    )
    assert log.status == "failed"
    assert log.error_code == "dispatch_outcome_unknown"


def test_acquire_writes_pending_business_evidence(db, project_schedule):
    """新执行日志写 business_status=pending；旧日志 NULL 语义由迁移保留。"""
    planned = utc(2026, 8, 26, 0, 0)
    result = acquire_execution(
        db,
        project_schedule,
        planned=planned,
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    assert log.business_status == "pending"
    assert log.business_finished_at is None


def test_record_business_outcome_is_independent_of_execution_status(
    db, project_schedule
):
    planned = utc(2026, 8, 26, 0, 0)
    result = acquire_execution(
        db,
        project_schedule,
        planned=planned,
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    assert record_business_outcome(
        db,
        result.execution_log_id,
        status="completed",
        now=utc(2026, 8, 26, 0, 5),
        expected_count=2,
        detail={"created": 1, "failed": 1},
    )
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    # 调度日志仍是 started；业务证据单独记录，不把 success 改称 completed。
    assert log.status == "started"
    assert log.business_status == "completed"
    assert log.business_finished_at is not None
    assert log.business_expected_count == 2
    assert log.business_detail == {"created": 1, "failed": 1}


def test_record_business_outcome_rejects_invalid_status(db, project_schedule):
    planned = utc(2026, 8, 26, 0, 0)
    result = acquire_execution(
        db,
        project_schedule,
        planned=planned,
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    with pytest.raises(ValueError):
        record_business_outcome(
            db, result.execution_log_id, status="success", now=utc(2026, 8, 26)
        )


def test_record_business_outcome_never_decreases_expected_count(
    db, project_schedule
):
    planned = utc(2026, 8, 26, 0, 0)
    result = acquire_execution(
        db,
        project_schedule,
        planned=planned,
        definition=monitor_definition(),
        now=utc(2026, 8, 26, 0, 0),
        lease_seconds=60,
    )
    record_business_outcome(
        db,
        result.execution_log_id,
        status="dispatched",
        now=utc(2026, 8, 26, 0, 1),
        expected_count=3,
    )
    # 幂等重试看到 0 个新建对象时，不得覆盖首次预期数。
    record_business_outcome(
        db,
        result.execution_log_id,
        status="dispatched",
        now=utc(2026, 8, 26, 0, 2),
        expected_count=0,
    )
    log = db.get(GeoScheduleExecutionLog, result.execution_log_id)
    assert log.business_expected_count == 3
