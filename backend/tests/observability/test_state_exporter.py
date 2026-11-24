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


def _core_results_snapshot() -> dict:
    return {
        "daily_runs": {
            "today": {
                "expected": 3,
                "created": 2,
                "scheduled_created": 2,
                "collection_completed": 1,
                "analysis_completed": 1,
                "completed": 1,
                "status_counts": {"completed": 1, "failed": 1},
                "collection_status_counts": {"completed": 1, "failed": 1},
                "analysis_status_counts": {"completed": 1, "skipped": 1},
                "not_completed": {
                    "not_yet_due": 1,
                    "in_progress": 0,
                    "timed_out": 0,
                    "missed": 0,
                    "terminal_non_completed": 1,
                    "analysis_non_completed": 0,
                    "unknown": 0,
                },
                "unknown": {},
                "evidence_complete": 1,
                "outcome": "anomaly",
                "window_start": 1000.0,
                "window_end": 2000.0,
            },
            "yesterday": {
                "expected": 0,
                "created": 0,
                "scheduled_created": 0,
                "collection_completed": 0,
                "analysis_completed": 0,
                "completed": 0,
                "status_counts": {},
                "collection_status_counts": {},
                "analysis_status_counts": {},
                "not_completed": {},
                "unknown": {},
                "evidence_complete": 1,
                "outcome": "empty",
                "window_start": 0.0,
                "window_end": 1000.0,
            },
        },
        "weekly_reports": {
            "this_week": {
                "schedule_expected": 0,
                "schedule_created": 0,
                "expected": 0,
                "created": 0,
                "completed": 0,
                "status_counts": {},
                "not_completed": {},
                "skipped": {},
                "unknown": {},
                "evidence_complete": 1,
                "outcome": "not_yet_due",
                "generation_start": 1000.0,
                "planned_generation": 1100.0,
                "generation_end": 2000.0,
                "content_start": 0.0,
                "content_end": 1000.0,
            },
            "last_week": {
                "schedule_expected": 1,
                "schedule_created": 1,
                "expected": 2,
                "created": 2,
                "completed": 1,
                "status_counts": {"completed": 1, "generating": 1},
                "not_completed": {"generating": 1},
                "skipped": {"no_data": 1},
                "unknown": {},
                "evidence_complete": 1,
                "outcome": "in_progress",
                "generation_start": 0.0,
                "generation_end": 1000.0,
                "content_start": -1000.0,
                "content_end": 0.0,
            },
        },
        "weekly_report_inventory": {
            "last_week": {
                "created": 8,
                "status_counts": {"pending": 0, "generating": 0, "completed": 8, "failed": 0},
                "version_rows": 10,
                "unlinked_latest": 8,
                "query_complete": 1,
                "content_start": 1000.0,
                "content_end": 2000.0,
            },
        },
        "schedule_tasks": {
            "tasks": [
                {
                    "task_type": "monitor_run",
                    "schedule_id": 7,
                    "schedule_name": "项目 A 每日采集",
                    "task_class": "business",
                    "expected": 2,
                    "latest_expected": 900.0,
                    "next_expected": 1800.0,
                    "state": "failed",
                    "unfinished": 1,
                    "unfinished_executions": {"failed": 2},
                    "skipped_executions": {},
                    "unknown": {},
                }
            ],
            "summary": {
                "unfinished_tasks": 1,
                "unfinished_executions": 2,
                "in_progress_executions": 0,
                "not_yet_due_tasks": 0,
                "skipped_executions": 0,
                "unknown_tasks": 0,
                "unknown_evidence_records": 0,
                "evidence_complete": 1,
            },
        },
    }


def _business_snapshot(failed: int = 1) -> dict:
    return {
        "collected_at": 1000.0,
        "core_results": _core_results_snapshot(),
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

    assert any(
        sample.labels == {"window": "today"} and sample.value == 3.0
        for sample in _samples(text, "geo_daily_run_expected")
    )
    assert any(
        sample.labels == {"window": "today", "outcome": "anomaly"}
        and sample.value == 1.0
        for sample in _samples(text, "geo_daily_run_outcome")
    )
    assert any(
        sample.labels == {"window": "today", "reason": "terminal_non_completed"}
        and sample.value == 1.0
        for sample in _samples(text, "geo_daily_run_not_completed")
    )
    assert any(
        sample.labels == {"generation_week": "last_week", "reason": "generating"}
        and sample.value == 1.0
        for sample in _samples(text, "geo_weekly_report_not_completed")
    )
    assert any(
        sample.labels == {
            "task_type": "monitor_run",
            "schedule_id": "7",
            "schedule_name": "项目 A 每日采集",
            "task_class": "business",
        }
        and sample.value == 1.0
        for sample in _samples(text, "geo_schedule_task_info")
    )
    assert any(
        sample.labels == {
            "task_type": "monitor_run",
            "schedule_id": "7",
            "reason": "failed",
        }
        and sample.value == 2.0
        for sample in _samples(text, "geo_schedule_task_unfinished_executions")
    )
    assert any(
        sample.value == 1.0
        for sample in _samples(text, "geo_schedule_unfinished_tasks")
    )


def test_unknown_task_gauge_counts_distinct_tasks_and_keeps_evidence_help():
    clock = [1000.0]

    def business():
        snapshot = _business_snapshot()
        snapshot["core_results"]["schedule_tasks"] = {
            "tasks": [
                {
                    "task_type": "monitor_run",
                    "schedule_id": 7,
                    "schedule_name": "任务 A",
                    "task_class": "business",
                    "expected": 1,
                    "latest_expected": 900.0,
                    "next_expected": 1800.0,
                    "state": "unknown",
                    "unfinished": 1,
                    "unfinished_executions": {},
                    "skipped_executions": {},
                    "unknown": {"historical_without_subject": 2},
                },
                {
                    "task_type": "monitor_run",
                    "schedule_id": 8,
                    "schedule_name": "任务 B",
                    "task_class": "business",
                    "expected": 1,
                    "latest_expected": 900.0,
                    "next_expected": 1800.0,
                    "state": "completed",
                    "unfinished": 0,
                    "unfinished_executions": {},
                    "skipped_executions": {},
                    "unknown": {"unknown_status": 1},
                },
            ],
            "summary": {
                "unfinished_tasks": 0,
                "unfinished_executions": 0,
                "in_progress_executions": 0,
                "not_yet_due_tasks": 0,
                "skipped_executions": 0,
                "unknown_tasks": 2,
                "unknown_evidence_records": 3,
                "evidence_complete": 0,
            },
        }
        return snapshot

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=clock)
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    unknown_task_samples = list(_samples(text, "geo_schedule_unknown_tasks"))
    assert [sample.value for sample in unknown_task_samples] == [2.0]

    evidence_samples = list(_samples(text, "geo_schedule_task_unknown"))
    assert sum(sample.value for sample in evidence_samples) == 3.0
    assert {
        (sample.labels["task_type"], sample.labels["schedule_id"])
        for sample in evidence_samples
        if sample.value > 0
    } == {("monitor_run", "7"), ("monitor_run", "8")}

    families = {
        family.name: family for family in text_string_to_metric_families(text)
    }
    assert "distinct" in families["geo_schedule_unknown_tasks"].documentation.lower()
    assert (
        "evidence record"
        in families["geo_schedule_task_unknown"].documentation.lower()
    )


def test_inventory_exports_facts_when_batch_evidence_missing_without_scrape_queries():
    calls = []

    def business():
        calls.append(1)
        snapshot = _business_snapshot()
        snapshot["core_results"]["weekly_reports"]["this_week"]["evidence_complete"] = 0
        return snapshot

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=[1000.0])
    exporter.refresh_once()
    for _ in range(2):
        text = generate_latest(exporter.registry).decode("utf-8")
        for suffix, value in [("created", 8), ("version_rows", 10), ("unlinked", 8),
                              ("query_complete", 1), ("period_start_timestamp_seconds", 1000),
                              ("period_end_timestamp_seconds", 2000)]:
            samples = list(_samples(text, f"geo_weekly_report_inventory_{suffix}"))
            assert [(s.labels, s.value) for s in samples] == [({"content_week": "last_week"}, value)]
        statuses = {s.labels["status"]: s.value for s in _samples(text, "geo_weekly_report_inventory_status")}
        assert statuses == dict(pending=0, generating=0, completed=8, failed=0)
        assert any(s.value == 0 for s in _samples(text, "geo_weekly_report_evidence_complete"))
        assert [(s.labels, s.value) for s in _samples(text, "geo_weekly_report_planned_generation_timestamp_seconds")] == [
            ({"generation_week": "this_week"}, 1100.0)]
    assert len(calls) == 1


def test_incomplete_inventory_emits_quality_only_and_missing_inventory_is_absent():
    def business():
        snapshot = _business_snapshot()
        snapshot["core_results"]["weekly_report_inventory"]["last_week"] = {
            "query_complete": 0, "created": None, "status_counts": {},
            "version_rows": None, "unlinked_latest": None,
        }
        return snapshot

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=[1000.0])
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")
    assert [s.value for s in _samples(text, "geo_weekly_report_inventory_query_complete")] == [0]
    for suffix in ("created", "status", "version_rows", "unlinked"):
        assert list(_samples(text, f"geo_weekly_report_inventory_{suffix}")) == []


def test_inventory_failed_refresh_preserves_facts_with_failure_and_staleness():
    clock = [1000.0]
    fail = [False]

    def business():
        if fail[0]:
            raise TimeoutError("query timeout")
        return _business_snapshot()

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=clock)
    exporter.refresh_once()
    fail[0] = True
    clock[0] += 200
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")
    assert [s.value for s in _samples(text, "geo_weekly_report_inventory_created")] == [8]
    assert [s.value for s in _samples(text, "geo_observability_db_collect_success")] == [0]
    assert [s.value for s in _samples(text, "geo_observability_snapshot_stale")] == [1]


def test_two_content_weeks_export_one_metadata_family_with_all_samples():
    def business():
        snapshot = _business_snapshot()
        core = snapshot["core_results"]
        core["weekly_report_inventory"]["week_before_last"] = {
            **core["weekly_report_inventory"]["last_week"],
            "version_rows": 12,
            "content_start": 0.0,
            "content_end": 1000.0,
        }
        core["weekly_reports"]["last_week"]["planned_generation"] = 100.0
        return snapshot

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=[1000.0])
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")
    # Exposition protocol requires one HELP/TYPE pair per family, regardless of
    # the number of content weeks, generation weeks, days or task labels.
    metadata_names = [line.split()[2] for line in text.splitlines() if line.startswith("# HELP ")]
    assert len(metadata_names) == len(set(metadata_names))
    for name in metadata_names:
        assert text.count(f"# TYPE {name} ") == 1
    assert [(s.labels, s.value) for s in _samples(text, "geo_weekly_report_inventory_version_rows")] == [
        ({"content_week": "last_week"}, 10.0),
        ({"content_week": "week_before_last"}, 12.0),
    ]
    assert [(s.labels, s.value) for s in _samples(text, "geo_weekly_report_planned_generation_timestamp_seconds")] == [
        ({"generation_week": "this_week"}, 1100.0),
        ({"generation_week": "last_week"}, 100.0),
    ]


@pytest.mark.parametrize("missing", ["schedule_expected", "schedule_created"])
def test_incomplete_schedule_source_omits_only_its_count(missing):
    def business():
        snapshot = _business_snapshot()
        snapshot["core_results"]["weekly_reports"]["this_week"][missing] = None
        return snapshot

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=[1000.0])
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")
    assert not any(s.labels == {"generation_week": "this_week"}
                   for s in _samples(text, f"geo_weekly_report_{missing}"))
    available = "schedule_created" if missing == "schedule_expected" else "schedule_expected"
    assert any(s.labels == {"generation_week": "this_week"}
               for s in _samples(text, f"geo_weekly_report_{available}"))
    assert [s.value for s in _samples(text, "geo_weekly_report_inventory_created")] == [8]


def test_first_db_failure_does_not_emit_core_result_zeros():
    clock = [1000.0]

    def business():
        raise RuntimeError("db down")

    exporter = _exporter(business=business, queue=_queue_snapshot, clock=clock)
    exporter.refresh_once()
    text = generate_latest(exporter.registry).decode("utf-8")

    assert any(
        sample.value == 0.0
        for sample in _samples(text, "geo_observability_db_collect_success")
    )
    assert list(_samples(text, "geo_daily_run_expected")) == []
    assert list(_samples(text, "geo_weekly_report_expected")) == []
    assert list(_samples(text, "geo_weekly_report_inventory_created")) == []
    assert list(_samples(text, "geo_schedule_unfinished_tasks")) == []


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
