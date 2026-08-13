"""骨架分析 skeleton_tasks 仓储：认领、分发台账、终态扫描。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as repo
from app.geo_generate.services.error_summary import build_error_summary

NOW = datetime(2026, 8, 13, 12, 0, 0)
WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)
LEASE = NOW + timedelta(seconds=1200)
RETRY = NOW + timedelta(seconds=60)
MAX_ATTEMPTS = 2


def _seed_run(db, **overrides) -> SkeletonAnalysisRun:
    run = skeleton_repo.create_run(
        db,
        project_id=overrides.pop("project_id", 1),
        tenant_id=overrides.pop("tenant_id", 9),
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params=overrides.pop("params", None),
    )
    for key, value in overrides.items():
        setattr(run, key, value)
    db.flush()
    db.commit()
    db.refresh(run)
    return run


def _classification_row(run: SkeletonAnalysisRun, domain: str, **overrides) -> dict:
    row = {
        "run_id": run.id,
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "input_snapshot": {"normalized_domain": domain, "urls": []},
        "status": "pending",
    }
    row.update(overrides)
    return row


def _combo_row(
    run: SkeletonAnalysisRun, domain: str, article_type_code: str, **overrides
) -> dict:
    row = {
        "run_id": run.id,
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "article_type_code": article_type_code,
        "article_type_name": article_type_code,
        "input_snapshot": {"normalized_domain": domain},
        "status": "pending",
    }
    row.update(overrides)
    return row


def test_create_classification_tasks_preserves_input_order(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "b.example"),
            _classification_row(run, "a.example"),
        ],
    )
    db.commit()
    assert [row.normalized_domain for row in created] == ["b.example", "a.example"]
    assert created[0].id < created[1].id
    assert all(row.kind == "classification" for row in created)
    assert all(row.tenant_id == 9 for row in created)
    assert all(row.status == "pending" for row in created)


def test_create_classification_tasks_unique_per_run_domain(db):
    run = _seed_run(db, status="running")
    repo.create_classification_tasks(db, [_classification_row(run, "example.com")])
    db.commit()
    with pytest.raises(IntegrityError):
        repo.create_classification_tasks(
            db, [_classification_row(run, "example.com")]
        )
        db.commit()


def test_create_classification_tasks_allows_same_domain_after_soft_delete(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db, [_classification_row(run, "example.com")]
    )
    db.commit()
    created[0].is_deleted = True
    db.commit()

    again = repo.create_classification_tasks(
        db, [_classification_row(run, "example.com")]
    )
    db.commit()
    assert len(again) == 1
    assert again[0].id != created[0].id
    assert again[0].is_deleted is False


def test_create_classification_tasks_same_domain_other_run_ok(db):
    run_a = _seed_run(db, status="running")
    run_b = _seed_run(db, project_id=2, tenant_id=8, status="running")
    first = repo.create_classification_tasks(
        db, [_classification_row(run_a, "example.com")]
    )
    second = repo.create_classification_tasks(
        db, [_classification_row(run_b, "example.com")]
    )
    db.commit()
    assert first[0].tenant_id == 9
    assert second[0].tenant_id == 8
    assert first[0].run_id != second[0].run_id


def test_get_by_id_returns_row_or_none(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db, [_classification_row(run, "example.com")]
    )
    db.commit()
    found = repo.get_by_id(db, created[0].id)
    assert found is not None
    assert found.id == created[0].id
    assert repo.get_by_id(db, 999999) is None


def test_claim_pending_task_increments_attempt_and_clears_dispatch_fields(db):
    run = _seed_run(db, status="running")
    old_error = build_error_summary(message="dispatch_failed", stage="dispatch")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                next_dispatch_at=NOW,
                error_summary=old_error,
                dispatch_attempt_count=1,
            )
        ],
    )
    db.commit()
    task_id = created[0].id

    claimed = repo.claim_pending_task(
        db,
        task_id,
        kind="classification",
        now=NOW,
        lease_expires_at=LEASE,
        max_attempts=MAX_ATTEMPTS,
    )
    db.commit()
    row = repo.get_by_id(db, task_id)
    db.refresh(row)

    assert claimed is not None
    assert claimed.task_id == task_id
    assert claimed.run_id == run.id
    assert claimed.kind == "classification"
    assert claimed.attempt_count == 1
    assert row.status == "running"
    assert row.attempt_count == 1
    assert row.lease_expires_at == LEASE
    assert row.next_dispatch_at is None
    assert row.error_summary is None
    assert row.started_at == NOW


def test_claim_pending_task_second_claim_returns_none(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db, [_classification_row(run, "example.com")]
    )
    db.commit()
    first = repo.claim_pending_task(
        db,
        created[0].id,
        kind="classification",
        now=NOW,
        lease_expires_at=LEASE,
        max_attempts=MAX_ATTEMPTS,
    )
    db.flush()
    second = repo.claim_pending_task(
        db,
        created[0].id,
        kind="classification",
        now=NOW,
        lease_expires_at=LEASE,
        max_attempts=MAX_ATTEMPTS,
    )
    assert first is not None
    assert first.attempt_count == 1
    assert second is None


def test_claim_pending_task_rejects_kind_mismatch_and_max_attempts(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [_classification_row(run, "example.com", attempt_count=2)],
    )
    db.commit()
    assert (
        repo.claim_pending_task(
            db,
            created[0].id,
            kind="combo",
            now=NOW,
            lease_expires_at=LEASE,
            max_attempts=MAX_ATTEMPTS,
        )
        is None
    )
    assert (
        repo.claim_pending_task(
            db,
            created[0].id,
            kind="classification",
            now=NOW,
            lease_expires_at=LEASE,
            max_attempts=MAX_ATTEMPTS,
        )
        is None
    )


def test_claim_pending_task_returns_fencing_attempt_count(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db, [_classification_row(run, "example.com")]
    )
    db.commit()
    claimed = repo.claim_pending_task(
        db,
        created[0].id,
        kind="classification",
        now=NOW,
        lease_expires_at=LEASE,
        max_attempts=MAX_ATTEMPTS,
    )
    assert claimed is not None
    assert claimed.attempt_count == 1


def test_insert_combo_tasks_unique_per_run_domain_type(db):
    run = _seed_run(db, status="running")
    first = repo.insert_combo_tasks(
        db, [_combo_row(run, "example.com", "how_to")]
    )
    db.commit()
    assert first[0].kind == "combo"
    assert first[0].article_type_code == "how_to"

    other_type = repo.insert_combo_tasks(
        db, [_combo_row(run, "example.com", "news")]
    )
    db.commit()
    assert other_type[0].article_type_code == "news"

    with pytest.raises(IntegrityError):
        repo.insert_combo_tasks(db, [_combo_row(run, "example.com", "how_to")])
        db.commit()


def test_record_dispatch_result_success_sets_dispatched_at_and_clears_error(db):
    run = _seed_run(db, status="running")
    old_error = build_error_summary(message="dispatch_failed", stage="dispatch")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                error_summary=old_error,
                next_dispatch_at=NOW,
            )
        ],
    )
    db.commit()
    ok = repo.record_dispatch_result(
        db,
        created[0].id,
        sent=True,
        at=NOW,
        next_dispatch_at=LEASE,
        error_summary=None,
    )
    db.commit()
    row = repo.get_by_id(db, created[0].id)
    db.refresh(row)
    assert ok is True
    assert row.dispatch_attempt_count == 1
    assert row.dispatched_at == NOW
    assert row.next_dispatch_at == LEASE
    assert row.error_summary is None


def test_record_dispatch_result_failure_keeps_dispatched_at(db):
    run = _seed_run(db, status="running")
    previous = NOW - timedelta(minutes=5)
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                dispatched_at=previous,
                dispatch_attempt_count=1,
            )
        ],
    )
    db.commit()
    summary = build_error_summary(message="broker_unavailable", stage="dispatch")
    ok = repo.record_dispatch_result(
        db,
        created[0].id,
        sent=False,
        at=NOW,
        next_dispatch_at=RETRY,
        error_summary=summary,
    )
    db.commit()
    row = repo.get_by_id(db, created[0].id)
    db.refresh(row)
    assert ok is True
    assert row.dispatch_attempt_count == 2
    assert row.dispatched_at == previous
    assert row.next_dispatch_at == RETRY
    assert row.error_summary == summary


def test_list_due_dispatch_orders_pending_due_and_skips_deleted(db):
    run = _seed_run(db, status="running")
    later = NOW
    earlier = NOW - timedelta(minutes=1)
    future = NOW + timedelta(hours=1)
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "later.example", next_dispatch_at=later),
            _classification_row(run, "earlier.example", next_dispatch_at=earlier),
            _classification_row(run, "future.example", next_dispatch_at=future),
            _classification_row(run, "deleted.example", next_dispatch_at=earlier),
        ],
    )
    created[3].is_deleted = True
    db.commit()

    due = repo.list_due_dispatch(db, now=NOW, limit=10)
    assert [row.normalized_domain for row in due] == [
        "earlier.example",
        "later.example",
    ]


def test_list_expired_running_orders_by_lease(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run, "fresh.example", status="running", lease_expires_at=LEASE
            ),
            _classification_row(
                run,
                "old.example",
                status="running",
                lease_expires_at=NOW - timedelta(minutes=2),
            ),
            _classification_row(
                run,
                "older.example",
                status="running",
                lease_expires_at=NOW - timedelta(minutes=5),
            ),
        ],
    )
    db.commit()
    expired = repo.list_expired_running(db, now=NOW, limit=10)
    assert [row.normalized_domain for row in expired] == [
        "older.example",
        "old.example",
    ]
    assert created[0].id not in {row.id for row in expired}


def test_reset_expired_to_pending_clears_lease_and_sets_next_dispatch(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                status="running",
                lease_expires_at=NOW - timedelta(seconds=1),
                dispatched_at=NOW - timedelta(minutes=10),
                attempt_count=1,
            )
        ],
    )
    db.commit()
    ok = repo.reset_expired_to_pending(db, created[0].id, now=NOW)
    db.commit()
    row = repo.get_by_id(db, created[0].id)
    db.refresh(row)
    assert ok is True
    assert row.status == "pending"
    assert row.lease_expires_at is None
    assert row.dispatched_at is None
    assert row.next_dispatch_at == NOW


def test_reset_expired_to_pending_rejects_non_running(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db, [_classification_row(run, "example.com")]
    )
    db.commit()
    assert repo.reset_expired_to_pending(db, created[0].id, now=NOW) is False


def test_reset_expired_to_pending_rejects_renewed_lease(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                status="running",
                lease_expires_at=NOW - timedelta(seconds=1),
                attempt_count=1,
            )
        ],
    )
    db.commit()
    renewed = NOW + timedelta(seconds=1200)
    created[0].lease_expires_at = renewed
    db.commit()

    ok = repo.reset_expired_to_pending(db, created[0].id, now=NOW)
    db.commit()
    row = repo.get_by_id(db, created[0].id)
    db.refresh(row)
    assert ok is False
    assert row.status == "running"
    assert row.lease_expires_at == renewed


def test_fail_expired_task_marks_failed(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                status="running",
                lease_expires_at=NOW - timedelta(seconds=1),
                attempt_count=2,
            )
        ],
    )
    db.commit()
    summary = build_error_summary(message="lease_exhausted", stage="pipeline")
    ok = repo.fail_expired_task(
        db, created[0].id, now=NOW, error_summary=summary
    )
    db.commit()
    row = repo.get_by_id(db, created[0].id)
    db.refresh(row)
    assert ok is True
    assert row.status == "failed"
    assert row.completed_at == NOW
    assert row.error_summary == summary


def test_fail_expired_task_rejects_renewed_lease(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(
                run,
                "example.com",
                status="running",
                lease_expires_at=NOW - timedelta(seconds=1),
                attempt_count=2,
            )
        ],
    )
    db.commit()
    renewed = NOW + timedelta(seconds=1200)
    created[0].lease_expires_at = renewed
    db.commit()

    summary = build_error_summary(message="lease_exhausted", stage="pipeline")
    ok = repo.fail_expired_task(
        db, created[0].id, now=NOW, error_summary=summary
    )
    db.commit()
    row = repo.get_by_id(db, created[0].id)
    db.refresh(row)
    assert ok is False
    assert row.status == "running"
    assert row.lease_expires_at == renewed
    assert row.completed_at is None


def test_has_non_terminal_classification(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "open.example", status="pending"),
            _classification_row(run, "done.example", status="succeeded"),
        ],
    )
    db.commit()
    assert repo.has_non_terminal_classification(db, run_id=run.id) is True

    created[0].status = "failed"
    db.commit()
    assert repo.has_non_terminal_classification(db, run_id=run.id) is False


def test_has_non_terminal_classification_ignores_deleted_and_combo(db):
    run = _seed_run(db, status="running")
    created = repo.create_classification_tasks(
        db, [_classification_row(run, "gone.example", status="pending")]
    )
    repo.insert_combo_tasks(
        db, [_combo_row(run, "gone.example", "how_to", status="pending")]
    )
    created[0].is_deleted = True
    db.commit()
    assert repo.has_non_terminal_classification(db, run_id=run.id) is False


def test_aggregate_terminal_counts(db):
    run = _seed_run(db, status="running")
    repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "ok.example", status="succeeded"),
            _classification_row(run, "bad.example", status="failed"),
            _classification_row(run, "open.example", status="pending"),
        ],
    )
    repo.insert_combo_tasks(
        db,
        [
            _combo_row(run, "ok.example", "how_to", status="succeeded"),
            _combo_row(run, "ok.example", "news", status="succeeded"),
            _combo_row(run, "bad.example", "how_to", status="failed"),
            _combo_row(run, "open.example", "how_to", status="running"),
        ],
    )
    db.commit()
    assert repo.aggregate_terminal_counts(db, run_id=run.id) == (1, 1, 2, 1)
