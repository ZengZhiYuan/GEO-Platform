"""Task 6：通用 Executor 与稳定结果词汇表测试。

覆盖设计 §10 统一执行流程与 §10.1/§10.2 词汇表：
计划时刻 fail closed（无日志/无 Handler）、配置代际 fail closed（skipped +
Handler 不重放——handler_spy 计数为真实证据）、禁用/软删 skipped、
非法 Trigger/注册/payload failed(invalid_schedule_config)、
项目 scope 不存在 failed(scope_not_found)、Broker 明确拒绝/结果未知分类、
Handler 异常隔离、终态写与 last_run_at 同事务、execution_lease_lost、
终态指标与固定字段结构化日志、ScheduleExecutionResult 构造后校验，
以及注入观测层的稳定词汇表校验。
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select, update

from app.core.timezone import as_utc
from app.geo_monitoring.models import MonitorProject
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler import executor as executor_module
from app.scheduler.dispatch import (
    BrokerDispatchOutcomeUnknown,
    BrokerDispatchRejected,
)
from app.scheduler.executor import execute_schedule
from app.scheduler.execution_store import backfill_subject
from app.scheduler.observability import (
    InvalidTelemetryLabels,
    ScheduleTelemetry,
)
from app.scheduler.submitted_run_times import SubmittedRunTimeRegistry
from app.scheduler.task_registry import (
    ERROR_CODES,
    SKIP_REASONS,
    EmptyPayload,
    InvalidScheduleExecutionResult,
    ScheduleExecutionResult,
    TaskDefinition,
    TaskRegistry,
    validate_telemetry_label,
)
from app.scheduler.trigger import ScheduleConfigView, compute_config_fingerprint

# 稳定的冻结时刻：所有测试的 callback_started_at / 终态时刻一致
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


def job_id_for(schedule_id: int) -> str:
    return f"geo_schedule:{schedule_id}"


class HandlerSpy:
    """记录调用次数并返回固定结果的 Handler 桩（重放验证证据）。"""

    def __init__(self, result=None, exc=None):
        self.calls = 0
        self.result = (
            result if result is not None else ScheduleExecutionResult(status="success")
        )
        self.exc = exc

    def __call__(self, context, *, session_factory=None):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return self.result


def handler_raising(exc: Exception) -> HandlerSpy:
    return HandlerSpy(exc=exc)


def registry_with(handler) -> TaskRegistry:
    registry = TaskRegistry()
    registry.register(
        TaskDefinition(
            task_type="monitor_run",
            allowed_scopes={"project"},
            allowed_trigger_types={"cron"},
            payload_model=EmptyPayload,
            execute=handler,
            retry_failed_slot=False,
            failed_slot_retry_window_seconds=None,
            retryable_error_codes=set(),
        )
    )
    return registry


def make_schedule(
    db,
    *,
    task_type: str = "monitor_run",
    scope_id: int | None = None,
    enabled: bool = True,
    is_deleted: bool = False,
    timezone: str | None = "Asia/Shanghai",
    cron_expr: str | None = "0 9 * * *",
    task_payload: dict | None = None,
    name: str = "daily",
) -> GeoSchedule:
    schedule = GeoSchedule(
        name=name,
        code=None,
        task_class="business",
        task_type=task_type,
        scope_type="project",
        scope_id=scope_id,
        managed_by="project",
        trigger_type="cron",
        cron_expr=cron_expr,
        interval_seconds=None,
        timezone=timezone,
        anchor_at=None,
        task_payload=task_payload or {},
        enabled=enabled,
    )
    if is_deleted:
        schedule.is_deleted = True
    db.add(schedule)
    db.commit()
    return schedule


@pytest.fixture
def freeze_now(monkeypatch):
    monkeypatch.setattr(executor_module, "now_utc", lambda: NOW)


@pytest.fixture
def seeded_project(db) -> MonitorProject:
    project = MonitorProject(project_name="测试监测项目", status="active")
    db.add(project)
    db.commit()
    return project


@pytest.fixture
def schedule(db, seeded_project) -> GeoSchedule:
    return make_schedule(db, scope_id=seeded_project.id)


@pytest.fixture
def handler_spy() -> HandlerSpy:
    return HandlerSpy()


def load_only_execution_log(session_factory) -> GeoScheduleExecutionLog:
    with session_factory() as db:
        logs = db.scalars(select(GeoScheduleExecutionLog)).all()
        assert len(logs) == 1, f"expected exactly one execution log, got {len(logs)}"
        return logs[0]


def count_execution_logs(session_factory) -> int:
    with session_factory() as db:
        return len(db.scalars(select(GeoScheduleExecutionLog)).all())


class MetricProbe:
    """按 snapshot key 读取 counter 的指标探针。"""

    def __init__(self, telemetry: ScheduleTelemetry):
        self._telemetry = telemetry

    def counter(self, name: str, **labels) -> int:
        key = name
        if labels:
            key += "|" + ";".join(f"{k}={v}" for k, v in sorted(labels.items()))
        return self._telemetry.snapshot()["counters"].get(key, 0)

    def summary_count(self, name: str, **labels) -> int:
        key = name
        if labels:
            key += "|" + ";".join(f"{k}={v}" for k, v in sorted(labels.items()))
        summary = self._telemetry.snapshot()["summaries"].get(key)
        return int(summary["count"]) if summary else 0


def fire_once(
    schedule,
    handler,
    *,
    session_factory,
    telemetry=None,
    fingerprint=None,
    planned=None,
    task_registry=None,
) -> datetime:
    if fingerprint is None:
        fingerprint = compute_config_fingerprint(ScheduleConfigView.from_model(schedule))
    if planned is None:
        planned = NOW - timedelta(seconds=30)
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        job_id_for(schedule.id), planned, planned + timedelta(hours=1)
    )
    execute_schedule(
        schedule.id,
        fingerprint,
        session_factory=session_factory,
        submitted_run_times=registry,
        task_registry=task_registry or registry_with(handler),
        lease_seconds=60,
        telemetry=telemetry or ScheduleTelemetry(),
    )
    return planned


def _execute(
    schedule,
    fingerprint,
    *,
    session_factory,
    submitted_run_times,
    task_registry,
    telemetry,
) -> None:
    execute_schedule(
        schedule.id,
        fingerprint,
        session_factory=session_factory,
        submitted_run_times=submitted_run_times,
        task_registry=task_registry,
        lease_seconds=60,
        telemetry=telemetry,
    )


def _caplog_payloads(caplog, event: str) -> list[dict]:
    payloads = []
    for record in caplog.records:
        text = record.getMessage()
        marker = f"{event} "
        if text.startswith(marker):
            payloads.append(json.loads(text[len(marker):]))
    return payloads


# ---------- 计划时刻交接与 fail closed ----------


def test_missing_submitted_time_fails_closed_without_log_or_handler(
    session_factory, handler_spy, schedule, freeze_now
):
    telemetry = ScheduleTelemetry()
    _execute(
        schedule,
        compute_config_fingerprint(ScheduleConfigView.from_model(schedule)),
        session_factory=session_factory,
        submitted_run_times=SubmittedRunTimeRegistry(poll_seconds=30),
        task_registry=registry_with(handler_spy),
        telemetry=telemetry,
    )
    assert count_execution_logs(session_factory) == 0
    assert handler_spy.calls == 0
    assert MetricProbe(telemetry).counter("scheduled_run_time_unavailable") == 1


def test_hard_deleted_schedule_records_process_error_without_log_or_handler(
    session_factory, db, handler_spy, schedule, freeze_now
):
    db.execute(delete(GeoSchedule).where(GeoSchedule.id == schedule.id))
    db.commit()
    _execute(
        schedule,
        "any-fingerprint",
        session_factory=session_factory,
        submitted_run_times=SubmittedRunTimeRegistry(poll_seconds=30),
        task_registry=registry_with(handler_spy),
        telemetry=ScheduleTelemetry(),
    )
    assert count_execution_logs(session_factory) == 0
    assert handler_spy.calls == 0


# ---------- 配置代际与预校验 ----------


def test_config_changed_before_fire_is_skipped_without_handler(
    session_factory, handler_spy, schedule, freeze_now
):
    telemetry = ScheduleTelemetry()
    _execute(
        schedule,
        "stale-fingerprint",
        session_factory=session_factory,
        submitted_run_times=_registry_with_slot(schedule, NOW - timedelta(seconds=30)),
        task_registry=registry_with(handler_spy),
        telemetry=telemetry,
    )
    log = load_only_execution_log(session_factory)
    assert (log.status, log.skip_reason, handler_spy.calls) == (
        "skipped",
        "config_changed_before_fire",
        0,
    )
    assert MetricProbe(telemetry).counter(
        "schedule_execution_total",
        task_type="monitor_run",
        status="skipped",
        skip_reason="config_changed_before_fire",
        error_code="",
    ) == 1


def _registry_with_slot(schedule, planned):
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        job_id_for(schedule.id), planned, planned + timedelta(hours=1)
    )
    return registry


def test_disabled_schedule_is_skipped_without_handler(
    session_factory, db, handler_spy, seeded_project, freeze_now
):
    schedule = make_schedule(db, scope_id=seeded_project.id, enabled=False)
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.skip_reason, handler_spy.calls) == (
        "skipped",
        "schedule_disabled_before_fire",
        0,
    )


def test_soft_deleted_schedule_is_skipped_without_handler(
    session_factory, db, handler_spy, seeded_project, freeze_now
):
    schedule = make_schedule(db, scope_id=seeded_project.id, is_deleted=True)
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.skip_reason, handler_spy.calls) == (
        "skipped",
        "schedule_disabled_before_fire",
        0,
    )


def test_invalid_trigger_writes_failed_invalid_schedule_config(
    session_factory, db, handler_spy, seeded_project, freeze_now
):
    # cron 行缺少 timezone → build_schedule_trigger 抛 InvalidScheduleConfig
    schedule = make_schedule(db, scope_id=seeded_project.id, timezone=None)
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code, handler_spy.calls) == (
        "failed",
        "invalid_schedule_config",
        0,
    )


def test_unknown_task_type_writes_failed_invalid_schedule_config(
    session_factory, db, handler_spy, seeded_project, freeze_now
):
    schedule = make_schedule(db, scope_id=seeded_project.id, task_type="os.system")
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code, handler_spy.calls) == (
        "failed",
        "invalid_schedule_config",
        0,
    )
    assert log.error_message  # 脱敏限长后的说明


def test_invalid_payload_writes_failed_invalid_schedule_config(
    session_factory, db, handler_spy, seeded_project, freeze_now
):
    schedule = make_schedule(
        db, scope_id=seeded_project.id, task_payload={"extra": 1}
    )
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code, handler_spy.calls) == (
        "failed",
        "invalid_schedule_config",
        0,
    )


def test_missing_project_scope_writes_failed_scope_not_found(
    session_factory, db, handler_spy, freeze_now
):
    schedule = make_schedule(db, scope_id=999999)
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code, handler_spy.calls) == (
        "failed",
        "scope_not_found",
        0,
    )


def test_schedule_deleted_between_acquire_and_run_converges_unknown(
    session_factory, db, handler_spy, schedule, monkeypatch, freeze_now
):
    """acquire 之后调度行被并发硬删除（FK 生产不可达）：收敛为 unknown 且不重放。"""
    real_acquire = executor_module.acquire_execution

    def acquiring_after_delete(*args, **kwargs):
        result = real_acquire(*args, **kwargs)
        with session_factory() as inner:
            inner.execute(
                delete(GeoSchedule).where(GeoSchedule.id == schedule.id)
            )
            inner.commit()
        return result

    monkeypatch.setattr(executor_module, "acquire_execution", acquiring_after_delete)
    fire_once(schedule, handler_spy, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code, handler_spy.calls) == (
        "failed",
        "dispatch_outcome_unknown",
        0,
    )


# ---------- Handler 结果与 Broker 错误分类 ----------


def test_success_result_writes_terminal_log_and_last_run_at(
    session_factory, handler_spy, schedule, freeze_now
):
    handler_spy.result = ScheduleExecutionResult(
        status="success",
        details={"dispatched": True, "queue": "collection"},
    )
    telemetry = ScheduleTelemetry()
    planned = fire_once(
        schedule, handler_spy, session_factory=session_factory, telemetry=telemetry
    )
    log = load_only_execution_log(session_factory)
    assert log.status == "success"
    assert log.skip_reason is None
    assert log.error_code is None
    assert log.details_json == {"dispatched": True, "queue": "collection"}
    assert as_utc(log.planned_fire_time) == planned
    assert log.attempt_count == 1
    with session_factory() as db:
        row = db.get(GeoSchedule, schedule.id)
        assert as_utc(row.last_run_at) == NOW
        assert row.next_run_at is None  # Executor 永不写 next_run_at
    probe = MetricProbe(telemetry)
    assert probe.counter(
        "schedule_execution_total",
        task_type="monitor_run",
        status="success",
        skip_reason="",
        error_code="",
    ) == 1
    assert probe.summary_count("schedule_dispatch_delay_seconds") == 1


def test_skipped_result_writes_skip_reason_and_metric(
    session_factory, handler_spy, schedule, freeze_now
):
    handler_spy.result = ScheduleExecutionResult(
        status="skipped", skip_reason="no_candidates"
    )
    telemetry = ScheduleTelemetry()
    fire_once(schedule, handler_spy, session_factory=session_factory, telemetry=telemetry)
    log = load_only_execution_log(session_factory)
    assert (log.status, log.skip_reason) == ("skipped", "no_candidates")
    assert MetricProbe(telemetry).counter(
        "schedule_execution_total",
        task_type="monitor_run",
        status="skipped",
        skip_reason="no_candidates",
        error_code="",
    ) == 1


def test_running_run_skip_writes_blocking_subject_without_clobbering_actor(
    session_factory, schedule, freeze_now
):
    def handler(context, *, session_factory=None):
        with session_factory() as db:
            # 模拟 Actor 先回填 subject_*（两种提交顺序均不相互覆盖）
            backfill_subject(
                db, context.execution_log_id,
                subject_type="monitor_run", subject_id="7",
            )
            db.commit()
        return ScheduleExecutionResult(
            status="skipped",
            skip_reason="running_run_exists",
            blocking_subject_type="monitor_run",
            blocking_subject_id="42",
        )

    fire_once(schedule, handler, session_factory=session_factory)
    log = load_only_execution_log(session_factory)
    assert (
        log.status,
        log.skip_reason,
        log.subject_type,
        log.subject_id,
        log.blocking_subject_type,
        log.blocking_subject_id,
    ) == ("skipped", "running_run_exists", "monitor_run", "7", "monitor_run", "42")


def test_broker_rejected_is_broker_dispatch_failed(
    session_factory, schedule, freeze_now
):
    fire_once(
        schedule,
        handler_raising(BrokerDispatchRejected("actor missing")),
        session_factory=session_factory,
    )
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code) == ("failed", "broker_dispatch_failed")


def test_broker_timeout_is_unknown_and_not_retryable(
    session_factory, schedule, freeze_now
):
    fire_once(
        schedule,
        handler_raising(BrokerDispatchOutcomeUnknown("timeout")),
        session_factory=session_factory,
    )
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code) == ("failed", "dispatch_outcome_unknown")


def test_handler_pre_dispatch_exception_is_isolated(
    session_factory, schedule, freeze_now
):
    # 单 Handler 异常只影响当前任务：异常被隔离为终态失败，不向上抛出
    fire_once(
        schedule,
        handler_raising(ValueError("boom")),
        session_factory=session_factory,
    )
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code) == (
        "failed",
        "handler_pre_dispatch_failed",
    )


def test_invalid_result_shape_is_handler_pre_dispatch_failed(
    session_factory, schedule, freeze_now
):
    fire_once(
        schedule,
        HandlerSpy(result="garbage"),
        session_factory=session_factory,
    )
    log = load_only_execution_log(session_factory)
    assert (log.status, log.error_code) == (
        "failed",
        "handler_pre_dispatch_failed",
    )


# ---------- 幂等去重与租约 ----------


def test_same_slot_dedup_does_not_call_handler_again(
    session_factory, handler_spy, schedule, freeze_now
):
    telemetry = ScheduleTelemetry()
    planned = fire_once(
        schedule, handler_spy, session_factory=session_factory, telemetry=telemetry
    )
    assert handler_spy.calls == 1
    # 同一计划时刻再次到达：registry 重新记录，acquire 命中唯一键去重
    fire_once(
        schedule,
        handler_spy,
        session_factory=session_factory,
        telemetry=telemetry,
        planned=planned,
    )
    assert handler_spy.calls == 1
    assert count_execution_logs(session_factory) == 1
    probe = MetricProbe(telemetry)
    assert probe.counter(
        "schedule_execution_total",
        task_type="monitor_run",
        status="success",
        skip_reason="",
        error_code="",
    ) == 1


def test_lease_lost_records_metric_and_keeps_terminal_state(
    session_factory, schedule, caplog, freeze_now
):
    def stealing_handler(context, *, session_factory=None):
        # 并发方/恢复器在 Handler 期间已收敛该日志 → 迟到终态写未命中
        with session_factory() as db:
            db.execute(
                update(GeoScheduleExecutionLog)
                .where(GeoScheduleExecutionLog.id == context.execution_log_id)
                .values(status="failed", error_code="dispatch_outcome_unknown")
            )
            db.commit()
        return ScheduleExecutionResult(status="success")

    telemetry = ScheduleTelemetry()
    with caplog.at_level(logging.ERROR, logger="app.scheduler.executor"):
        fire_once(
            schedule,
            stealing_handler,
            session_factory=session_factory,
            telemetry=telemetry,
        )
    log = load_only_execution_log(session_factory)
    # 既有终态不被迟到回调改写（尤其不得把 unknown 改成 success）
    assert (log.status, log.error_code) == ("failed", "dispatch_outcome_unknown")
    probe = MetricProbe(telemetry)
    assert probe.counter(
        "execution_lease_lost_total", task_type="monitor_run"
    ) == 1
    assert probe.counter(
        "schedule_execution_total",
        task_type="monitor_run",
        status="success",
        skip_reason="",
        error_code="",
    ) == 0
    with session_factory() as db:
        row = db.get(GeoSchedule, schedule.id)
        assert row.last_run_at is None  # 未命中不写 last_run_at
    process_errors = _caplog_payloads(caplog, "schedule_process_error")
    assert any(payload["error_code"] == "execution_lease_lost" for payload in process_errors)


# ---------- ScheduleExecutionResult 构造后校验 ----------


def test_result_validation_rejects_invalid_combinations():
    with pytest.raises(InvalidScheduleExecutionResult):
        ScheduleExecutionResult(status="skipped", skip_reason=None)
    with pytest.raises(InvalidScheduleExecutionResult):
        ScheduleExecutionResult(status="skipped", skip_reason="bogus_reason")
    with pytest.raises(InvalidScheduleExecutionResult):
        ScheduleExecutionResult(status="success", skip_reason="no_candidates")
    with pytest.raises(InvalidScheduleExecutionResult):
        ScheduleExecutionResult(
            status="skipped",
            skip_reason="no_candidates",
            blocking_subject_type="monitor_run",
            blocking_subject_id="1",
        )
    result = ScheduleExecutionResult(
        status="skipped",
        skip_reason="running_run_exists",
        blocking_subject_type="monitor_run",
        blocking_subject_id="1",
    )
    assert result.skip_reason == "running_run_exists"


# ---------- 稳定词汇表与观测层校验 ----------


def test_vocabulary_matches_design_sections():
    assert SKIP_REASONS == frozenset({
        "running_run_exists", "project_paused", "project_inactive",
        "feature_disabled", "no_candidates", "config_changed_before_fire",
        "schedule_disabled_before_fire",
    })
    assert ERROR_CODES == frozenset({
        "invalid_schedule_config", "scope_not_found",
        "handler_pre_dispatch_failed", "broker_dispatch_failed",
        "dispatch_outcome_unknown", "execution_lease_lost",
        "scheduled_run_time_unavailable", "schedule_not_found_before_fire",
    })


def test_executor_reexports_stable_vocabulary():
    # 计划 Interfaces 措辞 "executor Produces SKIP_REASONS/ERROR_CODES"：
    # executor 再导出词汇表（fix round 1 / Important-2），与 task_registry
    # 单一事实来源是同一对象，可被 Task 8-12 直接导入。
    from app.scheduler.executor import ERROR_CODES, SKIP_REASONS
    from app.scheduler.task_registry import (
        ERROR_CODES as REGISTRY_ERROR_CODES,
        SKIP_REASONS as REGISTRY_SKIP_REASONS,
    )

    assert SKIP_REASONS is REGISTRY_SKIP_REASONS
    assert ERROR_CODES is REGISTRY_ERROR_CODES
    assert SKIP_REASONS == frozenset({
        "running_run_exists", "project_paused", "project_inactive",
        "feature_disabled", "no_candidates", "config_changed_before_fire",
        "schedule_disabled_before_fire",
    })
    assert ERROR_CODES == frozenset({
        "invalid_schedule_config", "scope_not_found",
        "handler_pre_dispatch_failed", "broker_dispatch_failed",
        "dispatch_outcome_unknown", "execution_lease_lost",
        "scheduled_run_time_unavailable", "schedule_not_found_before_fire",
    })


def test_injected_label_validator_rejects_unknown_vocabulary():
    telemetry = ScheduleTelemetry(label_value_validator=validate_telemetry_label)
    with pytest.raises(InvalidTelemetryLabels):
        telemetry.increment(
            "schedule_execution_total",
            task_type="monitor_run",
            status="success",
            skip_reason="bogus",
        )
    with pytest.raises(InvalidTelemetryLabels):
        telemetry.increment(
            "schedule_execution_total",
            task_type="monitor_run",
            status="weird",
            skip_reason="",
        )
    telemetry.increment(
        "schedule_execution_total",
        task_type="monitor_run",
        status="success",
        skip_reason="",
        error_code="",
    )
    assert telemetry.snapshot()["counters"][
        "schedule_execution_total|error_code=;skip_reason=;status=success;"
        "task_type=monitor_run"
    ] == 1


# ---------- 结构化日志固定字段 ----------


def test_structured_execution_log_uses_fixed_fields(
    session_factory, handler_spy, schedule, caplog, freeze_now
):
    with caplog.at_level(logging.INFO, logger="app.scheduler.executor"):
        fire_once(schedule, handler_spy, session_factory=session_factory)
    payloads = _caplog_payloads(caplog, "schedule_execution")
    assert len(payloads) == 1
    payload = payloads[0]
    assert payload["event"] == "schedule_execution"
    for key in (
        "schedule_id", "schedule_code", "task_class", "task_type",
        "trigger_type", "planned_fire_time", "execution_log_id",
        "attempt_count", "status", "skip_reason", "error_code",
    ):
        assert key in payload
    assert payload["status"] == "success"
    assert payload["skip_reason"] is None
    assert payload["error_code"] is None
    assert payload["schedule_id"] == schedule.id
    # 固定字段之外不得附加 payload 或异常栈
    assert "task_payload" not in payload
    assert "Traceback" not in caplog.text


def test_process_error_log_is_sanitized(
    session_factory, schedule, caplog, freeze_now
):
    with caplog.at_level(logging.ERROR, logger="app.scheduler.executor"):
        fire_once(
            schedule,
            handler_raising(ValueError("boom with secrets")),
            session_factory=session_factory,
        )
    payloads = _caplog_payloads(caplog, "schedule_process_error")
    assert len(payloads) == 1
    payload = payloads[0]
    assert payload["error_code"] == "handler_pre_dispatch_failed"
    # 固定字段：缺失写 null；不附加异常栈
    assert payload["schedule_code"] is None
    assert "Traceback" not in caplog.text
