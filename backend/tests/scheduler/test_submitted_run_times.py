"""真实计划时刻交接（Task 4）测试。

覆盖：SUBMITTED 与回调的 rendezvous、MISSED 精确删除、MAX_INSTANCES 只记指标、
EXECUTED/ERROR 幂等清理、misfire_deadline+100ms 过期条目先清、2 秒超时 fail
closed、TTL 清理，以及监听器异常不抛回 Scheduler 线程。
"""

import logging
from datetime import datetime, timedelta, timezone
from threading import Thread
from types import SimpleNamespace

import pytest

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobExecutionEvent,
    JobSubmissionEvent,
)

from app.scheduler.observability import InvalidTelemetryLabels, ScheduleTelemetry
from app.scheduler.submitted_run_times import (
    GEO_SCHEDULE_JOB_ID_PREFIX,
    SubmittedRunTimeRegistry,
    install_scheduled_run_time_listeners,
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


def registry_with_slots(job_id: str, times, grace_seconds: int = 3600) -> SubmittedRunTimeRegistry:
    """按给定计划时刻批量记为未认领，deadline = 时刻 + grace。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    for moment in times:
        registry.record_submitted(job_id, moment, moment + timedelta(seconds=grace_seconds))
    return registry


class MetricSpy:
    """记录 increment/observe 的指标桩（鸭子类型 ScheduleTelemetry）。"""

    def __init__(self) -> None:
        self._counters: dict[str, int] = {}
        self._observed: list[tuple] = []

    def increment(
        self, name: str, amount: int = 1, *, log_fields=None, **labels
    ) -> None:
        key = name
        if labels:
            key += "|" + ";".join(f"{k}={v}" for k, v in sorted(labels.items()))
        self._counters[key] = self._counters.get(key, 0) + amount

    def observe(self, name: str, value: float, **labels) -> None:
        self._observed.append((name, value, labels))

    def _count(self, name: str) -> int:
        return self._counters.get(name, 0)

    @property
    def max_instances_total(self) -> int:
        return self._count("schedule_max_instances_total")

    @property
    def misfire_total(self) -> int:
        return self._count("schedule_misfire_total")


@pytest.fixture
def metric_spy() -> MetricSpy:
    return MetricSpy()


class FakeScheduler:
    """只提供 get_job/add_listener 的桩，供监听器工厂使用。"""

    def __init__(self, job=None) -> None:
        self._job = job
        self.listener = None

    def get_job(self, job_id: str):
        return self._job

    def add_listener(self, callback, mask) -> None:
        self.listener = callback


def build_listener(registry=None, metrics=None):
    """构造已安装的监听器，并附加 registry 引用供断言使用。"""
    registry = registry or SubmittedRunTimeRegistry(poll_seconds=30)
    metrics = metrics or MetricSpy()
    listener = install_scheduled_run_time_listeners(
        FakeScheduler(job=SimpleNamespace(misfire_grace_time=3600)),
        registry,
        metrics,
    )
    listener.registry = registry  # type: ignore[attr-defined]
    listener.metrics = metrics  # type: ignore[attr-defined]
    return listener


def submitted_event(job_id: str, run_time: datetime) -> JobSubmissionEvent:
    return JobSubmissionEvent(EVENT_JOB_SUBMITTED, job_id, "default", [run_time])


def max_instances_event(job_id: str, run_time: datetime) -> JobSubmissionEvent:
    return JobSubmissionEvent(EVENT_JOB_MAX_INSTANCES, job_id, "default", [run_time])


def executed_event(job_id: str, run_time: datetime, code=EVENT_JOB_EXECUTED) -> JobExecutionEvent:
    return JobExecutionEvent(code, job_id, "default", run_time)


def test_callback_waits_for_submitted_event_and_claims_original_time():
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    result: list[datetime | None] = []
    thread = Thread(
        target=lambda: result.append(
            registry.claim_latest_valid(
                "geo_schedule:7",
                callback_started_at=utc(2026, 8, 26, 0, 1),
                wait_seconds=2.0,
            )
        )
    )
    thread.start()
    registry.record_submitted(
        "geo_schedule:7", utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 1, 0)
    )
    thread.join(timeout=2.5)
    assert result == [utc(2026, 8, 26, 0, 0)]


def test_missed_removes_exact_submitted_slot():
    registry = registry_with_slots(
        "geo_schedule:7",
        [utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 0, 1)],
    )
    registry.discard_missed("geo_schedule:7", utc(2026, 8, 26, 0, 0))
    assert (
        registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 1), wait_seconds=0
        )
        == utc(2026, 8, 26, 0, 1)
    )


def test_claim_returns_latest_submitted_slot():
    registry = registry_with_slots(
        "geo_schedule:7",
        [utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 0, 2), utc(2026, 8, 26, 0, 1)],
    )
    assert (
        registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 2), wait_seconds=0
        )
        == utc(2026, 8, 26, 0, 2)
    )


def test_claim_removes_slots_expired_before_callback_started():
    """deadline+100ms 早于 callback_started_at 的条目先清，然后 fail closed。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        "geo_schedule:7", utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 0, 1)
    )
    assert (
        registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 2), wait_seconds=0
        )
        is None
    )
    assert registry.size == 0


def test_claim_times_out_with_none():
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    assert (
        registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 1), wait_seconds=0.25
        )
        is None
    )


def test_submitted_slot_survives_one_interval_late_callback_within_grace():
    """回调晚一个 Interval 周期但仍在 grace 内，仍认领原计划时刻。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        "geo_schedule:7", utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 1, 0)
    )
    assert (
        registry.claim_latest_valid(
            "geo_schedule:7",
            callback_started_at=utc(2026, 8, 26, 0, 30),
            wait_seconds=0,
        )
        == utc(2026, 8, 26, 0, 0)
    )


def test_purge_expired_removes_ttl_expired_slots():
    """TTL = misfire_deadline + max(2*poll_seconds, 60)。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    registry.record_submitted(
        "geo_schedule:7", utc(2026, 8, 26, 0, 0), utc(2026, 8, 26, 1, 0)
    )
    # deadline 01:00 + 60s = 01:01 之前不清除
    assert registry.purge_expired(now=utc(2026, 8, 26, 1, 0, 30)) == 0
    assert registry.purge_expired(now=utc(2026, 8, 26, 1, 1, 1)) == 1
    assert registry.size == 0


def test_max_instances_does_not_add_registry_or_execution_log(metric_spy):
    listener = build_listener(registry=SubmittedRunTimeRegistry(30), metrics=metric_spy)
    listener(max_instances_event("geo_schedule:9", utc(2026, 8, 26, 0, 0)))
    assert metric_spy.max_instances_total == 1
    assert listener.registry.size == 0


def test_max_instances_logs_schedule_id_and_planned_time(caplog):
    """容量拒绝可归因：日志包含脱敏 schedule_id 与计划时刻（UTC ISO-8601）。"""
    telemetry = ScheduleTelemetry()
    listener = build_listener(
        registry=SubmittedRunTimeRegistry(30), metrics=telemetry
    )
    with caplog.at_level(logging.INFO, logger="app.scheduler.observability"):
        listener(max_instances_event("geo_schedule:9", utc(2026, 8, 26, 0, 0)))
    assert '"schedule_id":"9"' in caplog.text
    assert '"scheduled_run_time":"2026-08-26T00:00:00+00:00"' in caplog.text
    assert telemetry.snapshot()["counters"]["schedule_max_instances_total"] == 1


def test_telemetry_snapshot_uses_stable_non_sensitive_labels():
    import json

    telemetry = ScheduleTelemetry()
    telemetry.increment("schedule_max_instances_total", task_type="monitor_run")
    telemetry.observe("schedule_dispatch_delay_seconds", 1.25, task_type="monitor_run")
    snapshot = telemetry.snapshot()
    assert snapshot["counters"]["schedule_max_instances_total|task_type=monitor_run"] == 1
    assert "token" not in json.dumps(snapshot).lower()


def test_listener_ignores_non_geo_schedule_jobs(metric_spy):
    listener = build_listener(metrics=metric_spy)
    listener(submitted_event("other:job", utc(2026, 8, 26, 0, 0)))
    listener(max_instances_event("other:job", utc(2026, 8, 26, 0, 0)))
    listener(executed_event("other:job", utc(2026, 8, 26, 0, 0)))
    assert listener.registry.size == 0
    assert metric_spy.max_instances_total == 0
    assert metric_spy.misfire_total == 0


def test_submitted_listener_records_slot_with_job_grace():
    """SUBMITTED 的 deadline 由 Job.misfire_grace_time 推导。"""
    listener = build_listener()
    listener(submitted_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    # grace=3600 → deadline 01:00；回调 00:30 仍可认领原时刻
    assert (
        listener.registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 30), wait_seconds=0
        )
        == utc(2026, 8, 26, 0, 0)
    )


def test_submitted_listener_falls_back_to_default_grace_when_job_missing():
    """Job 查不到时按 APScheduler 默认 grace=1 保守推导 deadline。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    metrics = MetricSpy()
    listener = install_scheduled_run_time_listeners(
        FakeScheduler(job=None), registry, metrics
    )
    listener(submitted_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    # grace=1 → deadline 00:00:01；回调晚 2 秒已过期 → fail closed
    assert (
        registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 2), wait_seconds=0
        )
        is None
    )


def test_missed_event_removes_slot_and_increments_misfire(metric_spy):
    listener = build_listener(metrics=metric_spy)
    listener(submitted_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    listener(executed_event("geo_schedule:7", utc(2026, 8, 26, 0, 0), code=EVENT_JOB_MISSED))
    assert (
        listener.registry.claim_latest_valid(
            "geo_schedule:7", utc(2026, 8, 26, 0, 1), wait_seconds=0
        )
        is None
    )
    assert listener.registry.size == 0
    assert metric_spy.misfire_total == 1


def test_executed_and_error_cleanup_are_idempotent(metric_spy):
    listener = build_listener(metrics=metric_spy)
    listener(submitted_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    listener(executed_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    assert listener.registry.size == 0
    # 再次清理（ERROR 或重复事件）不抛异常、不改状态
    listener(executed_event("geo_schedule:7", utc(2026, 8, 26, 0, 0), code=EVENT_JOB_ERROR))
    assert listener.registry.size == 0


def test_listener_exception_is_swallowed_not_raised():
    """监听器异常只记脱敏日志，不抛回 Scheduler 线程。"""
    registry = SubmittedRunTimeRegistry(poll_seconds=30)
    metrics = MetricSpy()

    class BrokenRegistry:
        def record_submitted(self, *_args, **_kwargs):
            raise RuntimeError("boom with secret-token-value")

    listener = install_scheduled_run_time_listeners(
        FakeScheduler(job=SimpleNamespace(misfire_grace_time=3600)),
        BrokenRegistry(),  # type: ignore[arg-type]
        metrics,
    )
    listener(submitted_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    listener(max_instances_event("geo_schedule:9", utc(2026, 8, 26, 0, 0)))
    listener(executed_event("geo_schedule:7", utc(2026, 8, 26, 0, 0)))
    # SUBMITTED 失败不抛回，也不影响其它事件类型（MAX_INSTANCES 仍记指标）
    assert metrics.max_instances_total == 1


def test_job_id_prefix_constant():
    assert GEO_SCHEDULE_JOB_ID_PREFIX == "geo_schedule:"


@pytest.mark.parametrize("reserved", ["event", "kind", "name", "labels", "value"])
def test_log_fields_reject_reserved_structured_keys(reserved):
    """保留键名会遮蔽 _emit_log 的结构化字段，log_fields 必须拒绝。"""
    telemetry = ScheduleTelemetry()
    with pytest.raises(InvalidTelemetryLabels):
        telemetry.increment("schedule_x_total", log_fields={reserved: "shadowed"})


def test_log_fields_allow_non_reserved_keys():
    telemetry = ScheduleTelemetry()
    telemetry.increment(
        "schedule_x_total",
        log_fields={"schedule_id": "7", "scheduled_run_time": "2026-08-26T00:00:00+00:00"},
    )
    assert telemetry.snapshot()["counters"]["schedule_x_total"] == 1
