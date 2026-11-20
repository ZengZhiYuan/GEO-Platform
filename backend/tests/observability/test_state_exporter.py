"""state exporter：成功/失败/过期快照、series 清理与失败不写业务。"""

from __future__ import annotations

import pytest
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families

from app.observability.queue_state import QueueSnapshot
from app.observability.state_exporter import StateExporter


class _Settings:
    STATE_EXPORTER_REFRESH_SECONDS = 30
    STATE_EXPORTER_STALE_AFTER_SECONDS = 90
    STATE_EXPORTER_QUERY_TIMEOUT_SECONDS = 10
    REDIS_URL = "redis://test.invalid:6379/0"
    DRAMATIQ_BROKER = "redis"
    OBSERVABILITY_DRAMATIQ_NAMESPACE = "dramatiq"
    OBSERVABILITY_BUSINESS_LOOKBACK_DAYS = 30
    OBSERVABILITY_STALL_RUN_PENDING_SECONDS = 600
    OBSERVABILITY_STALL_COLLECTION_RUNNING_SECONDS = 7200
    OBSERVABILITY_STALL_ANALYSIS_PENDING_SECONDS = 600
    OBSERVABILITY_STALL_ANALYSIS_RUNNING_SECONDS = 7200
    OBSERVABILITY_STALL_REPORT_PENDING_SECONDS = 600
    OBSERVABILITY_STALL_REPORT_GENERATING_SECONDS = 1800
    OBSERVABILITY_STALL_PROVIDER_BATCH_SECONDS = 7200
    OBSERVABILITY_STALL_PROJECTION_PENDING_SECONDS = 1800
    OBSERVABILITY_STALL_WORK_TRACKING_DUE_SECONDS = 3600

    def observability_queue_names(self):
        return ("collection", "analysis")


def _business_snapshot(failed: int = 1) -> dict:
    return {
        "collected_at": 1000.0,
        "status_counts": {
            "run_status": {"pending": 2, "failed": failed},
            "report_status": {"pending": 1},
        },
        "oldest_pending": {"run_collection_pending": 120.0},
        "oldest_running": {"run_collection_running": 0.0},
        "stalled": {"run_collection_pending": 1},
        "last_success": {"run_collection": 900.0, "report": None},
        "provider_batch_oldest": {
            "pending": 30.0,
            "submitted": 0.0,
            "processing": 0.0,
        },
        "work_tracking_due": 2,
        "work_tracking_oldest_due_age": 60.0,
        "active_slots": {"run": 1, "work": 2},
        "expired_leases": {"run": 0, "work": 1},
        "projection_maintenance_cursor_lag": 30.0,
        "projection_maintenance_has_cursor": 1,
    }


def _queue_snapshot() -> QueueSnapshot:
    return QueueSnapshot(
        available=True,
        queues={
            "collection": {"ready": 3, "delayed": 1, "dead": 0},
            "analysis": {"ready": 0, "delayed": 0, "dead": 2},
        },
    )


def _samples(text: str, name: str):
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name:
                yield sample


def _exporter(*, business, queue, clock):
    return StateExporter(
        lambda: None,
        settings=_Settings(),
        business_collector=lambda *args, **kwargs: business(),
        queue_collector=lambda *args, **kwargs: queue(),
        clock=lambda: clock[0],
        monotonic=lambda: clock[0],
    )


def test_successful_refresh_exports_queue_business_and_health():
    clock = [1000.0]
    exporter = _exporter(
        business=_business_snapshot,
        queue=_queue_snapshot,
        clock=clock,
    )
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    assert any(
        sample.value == 3.0
        for sample in _samples(text, "geo_queue_ready_messages")
    )
    assert any(
        sample.labels == {"stage": "run_status", "status": "failed"}
        and sample.value == 1.0
        for sample in _samples(text, "geo_business_task_status")
    )
    assert any(
        sample.labels == {"stage": "run_collection"}
        and sample.value == 900.0
        for sample in _samples(text, "geo_business_last_success_timestamp_seconds")
    )
    assert any(
        sample.labels == {"stage": "report"} and sample.value == 0.0
        for sample in _samples(text, "geo_business_has_success")
    )
    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_observability_db_collect_success")
    )
    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_observability_redis_collect_success")
    )
    assert any(
        sample.value == 0.0
        for sample in _samples(text, "geo_observability_snapshot_stale")
    )
    assert not any(
        sample.name.endswith("_bucket")
        for family in text_string_to_metric_families(text)
        for sample in family.samples
        if sample.name.startswith("geo_business_")
    )


def test_db_failure_keeps_old_snapshot_and_marks_stale():
    clock = [1000.0]
    fail = [False]

    def business():
        if fail[0]:
            raise RuntimeError("db down")
        return _business_snapshot()

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=clock)
    exporter.refresh_once()
    fail[0] = True
    clock[0] = 1200.0
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    assert any(
        sample.value == 0.0
        for sample in _samples(text, "geo_observability_db_collect_success")
    )
    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_observability_snapshot_stale")
    )
    assert any(
        sample.labels == {"stage": "run_status", "status": "pending"}
        and sample.value == 2.0
        for sample in _samples(text, "geo_business_task_status")
    )


def test_redis_failure_omits_queue_series_and_reports_success_zero():
    clock = [1000.0]
    fail = [False]

    def queue():
        if fail[0]:
            raise RuntimeError("redis down")
        return _queue_snapshot()

    exporter = _exporter(
        business=_business_snapshot,
        queue=queue,
        clock=clock,
    )
    exporter.refresh_once()
    fail[0] = True
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    assert not list(_samples(text, "geo_queue_ready_messages"))
    assert any(
        sample.value == 0.0
        for sample in _samples(text, "geo_queue_collect_success")
    )
    assert any(
        sample.value == 0.0
        for sample in _samples(text, "geo_observability_redis_collect_success")
    )
    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_observability_snapshot_stale")
    )


def test_disappeared_status_count_becomes_zero_not_stale():
    clock = [1000.0]
    failed = [1]

    def business():
        return _business_snapshot(failed=failed[0])

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=clock)
    exporter.refresh_once()
    failed[0] = 0
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    values = [
        sample.value
        for sample in _samples(text, "geo_business_task_status")
        if sample.labels == {"stage": "run_status", "status": "failed"}
    ]
    assert values == [0.0]


def test_first_failure_emits_no_business_series_and_does_not_raise():
    clock = [1000.0]

    def broken(*args, **kwargs):
        raise RuntimeError("collection failed")

    exporter = _exporter(business=broken, queue=broken, clock=clock)
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    assert not list(_samples(text, "geo_business_task_status"))
    assert not list(_samples(text, "geo_queue_ready_messages"))
    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_observability_snapshot_stale")
    )


def test_state_exporter_wires_real_db_snapshot(session_factory):
    exporter = StateExporter(
        session_factory,
        settings=_Settings(),
        queue_collector=lambda *args, **kwargs: _queue_snapshot(),
    )
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_observability_db_collect_success")
    )
    assert any(
        sample.labels == {"stage": "run_status", "status": "pending"}
        and sample.value == 0.0
        for sample in _samples(text, "geo_business_task_status")
    )
    assert any(
        sample.value == 0.0
        for sample in _samples(text, "geo_observability_snapshot_stale")
    )


def test_state_exporter_rejects_shared_multiprocess_dir(monkeypatch):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "/tmp/shared")
    with pytest.raises(RuntimeError, match="PROMETHEUS_MULTIPROC_DIR"):
        StateExporter(lambda: None, settings=_Settings())


def test_two_exporters_do_not_share_registry():
    clock = [1000.0]
    first = _exporter(business=_business_snapshot, queue=_queue_snapshot, clock=clock)
    second = _exporter(business=_business_snapshot, queue=_queue_snapshot, clock=clock)
    first.refresh_once()
    second.refresh_once()

    first_text = generate_latest(first.registry).decode("utf-8")
    second_text = generate_latest(second.registry).decode("utf-8")
    assert "geo_business_task_status" in first_text
    assert "geo_business_task_status" in second_text
    assert list(_samples(first_text, "geo_observability_refresh_total"))
    assert list(_samples(second_text, "geo_observability_refresh_total"))
