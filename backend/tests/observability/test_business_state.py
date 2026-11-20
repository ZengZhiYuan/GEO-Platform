"""业务状态快照：真实零值、停滞口径、终态/软删除排除、查询有界。"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import event

from app.core.timezone import now_utc
from app.geo_monitoring.models import (
    MonitorRun,
    ProviderBatch,
    TrackedWork,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.reports.storage import GeoReport
from app.observability.business_state import collect_business_snapshot


def _run(db, *, now, **overrides) -> MonitorRun:
    values = {
        "run_no": f"RUN-{uuid4().hex[:12]}",
        "project_id": 1,
        "prompt_set_id": 1,
        "prompt_set_version": "v1",
        "platform_codes": [],
        "status": "pending",
        "collection_status": "pending",
        "analysis_status": "skipped",
        "report_status": "skipped",
        "created_at": now,
        "updated_at": now,
    }
    values.update(overrides)
    run = MonitorRun(**values)
    db.add(run)
    db.commit()
    return run


def _report(db, *, now, run_id, status, created_at=None, updated_at=None, **overrides):
    values = {
        "project_id": 1,
        "run_id": run_id,
        "report_type": "single_run",
        "template_code": "structured",
        "generation_no": 1,
        "status": status,
        "format": "md",
        "file_name": f"report-{uuid4().hex[:8]}.md",
        "created_at": created_at or now,
        "updated_at": updated_at or created_at or now,
    }
    values.update(overrides)
    report = GeoReport(**values)
    db.add(report)
    db.commit()
    return report


def _batch(db, *, now, run_id, status, created_at=None, submitted_at=None, **overrides):
    values = {
        "run_id": run_id,
        "provider_name": "molizhishu",
        "batch_no": 1,
        "status": status,
        "total_items": 1,
        "created_at": created_at or now,
        "updated_at": created_at or now,
        "submitted_at": submitted_at,
    }
    values.update(overrides)
    batch = ProviderBatch(**values)
    db.add(batch)
    db.commit()
    return batch


def test_empty_database_returns_true_zero(session_factory):
    now = now_utc()
    snapshot = collect_business_snapshot(session_factory, now=now)

    assert snapshot["status_counts"]["run_status"]["pending"] == 0
    assert snapshot["status_counts"]["report_status"]["pending"] == 0
    assert snapshot["oldest_pending"]["run_collection_pending"] == 0.0
    assert snapshot["oldest_running"]["run_collection_running"] == 0.0
    assert snapshot["stalled"]["run_collection_pending"] == 0
    assert snapshot["last_success"]["run_collection"] is None


def test_run_stages_exclude_terminal_and_soft_deleted(session_factory):
    now = now_utc()
    with session_factory() as db:
        _run(
            db,
            now=now - timedelta(minutes=20),
            status="pending",
            collection_status="pending",
        )
        _run(
            db,
            now=now - timedelta(hours=3),
            status="collecting",
            collection_status="running",
            started_at=now - timedelta(hours=2, minutes=10),
        )
        _run(
            db,
            now=now - timedelta(hours=2),
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            completed_at=now - timedelta(minutes=20),
        )
        _run(
            db,
            now=now - timedelta(hours=1),
            status="cancelled",
            collection_status="cancelled",
            completed_at=now - timedelta(minutes=30),
        )
        _run(
            db,
            now=now - timedelta(hours=1),
            status="pending",
            collection_status="pending",
            is_deleted=True,
            deleted_at=now - timedelta(minutes=5),
        )

    snapshot = collect_business_snapshot(session_factory, now=now)

    assert snapshot["status_counts"]["run_status"]["pending"] == 1
    assert snapshot["status_counts"]["run_status"]["collecting"] == 1
    assert snapshot["status_counts"]["run_status"]["cancelled"] == 1
    assert snapshot["oldest_pending"]["run_collection_pending"] >= 1100
    assert snapshot["stalled"]["run_collection_pending"] == 1
    assert snapshot["oldest_running"]["run_collection_running"] >= 7700
    assert snapshot["stalled"]["run_collection_running"] == 1
    assert snapshot["oldest_pending"]["run_analysis_pending"] >= 1100
    assert snapshot["stalled"]["run_analysis_pending"] == 1


def test_old_analysis_pending_is_not_lost_by_lookback(session_factory):
    now = now_utc()
    with session_factory() as db:
        _run(
            db,
            now=now - timedelta(days=60),
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            completed_at=now - timedelta(days=40),
        )

    snapshot = collect_business_snapshot(session_factory, now=now)

    assert snapshot["status_counts"]["run_analysis_status"]["pending"] == 1
    assert snapshot["oldest_pending"]["run_analysis_pending"] >= 40 * 86400
    assert snapshot["stalled"]["run_analysis_pending"] == 1


def test_report_provider_projection_and_work_tracking(session_factory):
    now = now_utc()
    with session_factory() as db:
        run = _run(db, now=now - timedelta(hours=4))
        _report(
            db,
            now=now,
            run_id=run.id,
            status="pending",
            created_at=now - timedelta(minutes=20),
        )
        _report(
            db,
            now=now,
            run_id=run.id,
            status="generating",
            created_at=now - timedelta(hours=1),
            updated_at=now - timedelta(minutes=40),
        )
        _report(
            db,
            now=now,
            run_id=run.id,
            status="completed",
            created_at=now - timedelta(hours=1),
            completed_at=now - timedelta(minutes=5),
        )
        _batch(
            db,
            now=now,
            run_id=run.id,
            status="processing",
            created_at=now - timedelta(hours=3),
            submitted_at=now - timedelta(hours=2, minutes=30),
            batch_no=1,
        )
        _batch(
            db,
            now=now,
            run_id=run.id,
            status="completed",
            created_at=now - timedelta(hours=2),
            completed_at=now - timedelta(minutes=10),
            batch_no=2,
        )
        db.add(
            WorkCitationProjectionState(
                project_id=1,
                run_id=run.id,
                status="pending",
                projection_version=1,
                project_timezone_snapshot="UTC",
                created_at=now - timedelta(minutes=40),
                updated_at=now - timedelta(minutes=40),
            )
        )
        db.add(
            WorkCitationWorkProjectionState(
                project_id=1,
                work_id=1,
                operation="rebuild",
                request_reason="manual",
                priority=1,
                status="pending",
                requested_generation=1,
                completed_generation=0,
                window_start_at=now - timedelta(days=2),
                requested_at=now - timedelta(minutes=40),
                projection_version=1,
                created_at=now - timedelta(minutes=40),
                updated_at=now - timedelta(minutes=40),
            )
        )
        db.add(
            WorkCitationProjectProjectionState(
                project_id=0,
                source_generation=0,
                run_barrier_active=False,
                reconcile_watermark_at=now - timedelta(minutes=20),
                created_at=now - timedelta(hours=1),
                updated_at=now - timedelta(minutes=20),
            )
        )
        db.add(
            TrackedWork(
                project_id=1,
                title="due work",
                source_url="https://example.com/due",
                normalized_url="https://example.com/due",
                url_match_version=1,
                url_match_hash="a" * 64,
                normalized_domain="example.com",
                source_type="other",
                link_status="checking",
                next_check_at=now - timedelta(hours=2),
                created_at=now - timedelta(hours=3),
                updated_at=now - timedelta(hours=2),
            )
        )
        db.add(
            TrackedWork(
                project_id=1,
                title="future work",
                source_url="https://example.com/future",
                normalized_url="https://example.com/future",
                url_match_version=1,
                url_match_hash="b" * 64,
                normalized_domain="example.com",
                source_type="other",
                link_status="normal",
                next_check_at=now + timedelta(hours=2),
                created_at=now - timedelta(hours=3),
                updated_at=now - timedelta(hours=2),
            )
        )
        db.commit()

    snapshot = collect_business_snapshot(session_factory, now=now)

    assert snapshot["status_counts"]["report_status"]["pending"] == 1
    assert snapshot["status_counts"]["report_status"]["generating"] == 1
    assert snapshot["status_counts"]["provider_batch_status"]["processing"] == 1
    assert snapshot["oldest_pending"]["report_pending"] >= 1100
    assert snapshot["oldest_running"]["report_generating"] >= 2300
    assert snapshot["stalled"]["report_generating"] == 1
    assert snapshot["provider_batch_oldest"]["processing"] >= 8900
    assert snapshot["stalled"]["provider_batch"] == 1
    assert snapshot["last_success"]["provider_batch"] is not None
    assert snapshot["oldest_pending"]["projection_run_pending"] >= 2300
    assert snapshot["stalled"]["projection_run_pending"] == 1
    assert snapshot["oldest_pending"]["projection_work_pending"] >= 2300
    assert snapshot["stalled"]["projection_work_pending"] == 1
    assert snapshot["projection_maintenance_has_cursor"] == 1
    assert snapshot["projection_maintenance_cursor_lag"] >= 1100
    assert snapshot["work_tracking_due"] == 1
    assert snapshot["work_tracking_oldest_due_age"] >= 7100


def test_repeated_snapshots_do_not_double_count(session_factory):
    now = now_utc()
    with session_factory() as db:
        _run(db, now=now - timedelta(minutes=20), status="pending")
        _run(
            db,
            now=now - timedelta(hours=2),
            status="collecting",
            collection_status="running",
            started_at=now - timedelta(hours=1),
        )

    first = collect_business_snapshot(session_factory, now=now)
    second = collect_business_snapshot(session_factory, now=now)

    assert first["status_counts"] == second["status_counts"]
    assert first["stalled"] == second["stalled"]
    assert first["oldest_pending"] == second["oldest_pending"]


def test_queries_are_bounded_and_skip_large_json_columns(session_factory):
    now = now_utc()
    with session_factory() as db:
        _run(db, now=now)
    engine = session_factory.kw["bind"]
    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        collect_business_snapshot(session_factory, now=now)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    selects = [sql for sql in statements if sql.lstrip().upper().startswith("SELECT")]
    # 核心结果监控在既有业务快照上增加固定数量的聚合 SELECT；仍是常数级，
    # 不做逐 Run/N+1 查询。
    assert len(selects) <= 30
    joined = "\n".join(selects).lower()
    for forbidden in ("result_json", "raw_status_json", "raw_result_json"):
        assert forbidden not in joined
