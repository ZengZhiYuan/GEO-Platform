"""父 run 原子计数 / CAS 原语：preparation 认领、manifest、增量与 finalize。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.repositories import skeleton as repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary

NOW = datetime(2026, 8, 13, 12, 0, 0)
WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)
LATER = NOW + timedelta(hours=1)


def _seed_run(db, **overrides) -> SkeletonAnalysisRun:
    params = overrides.pop("params", {"prompt_version": 1})
    run = repo.create_run(
        db,
        project_id=overrides.pop("project_id", 1),
        tenant_id=overrides.pop("tenant_id", 9),
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=overrides.pop("top_n", 30),
        params=params,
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
        "input_snapshot": {"normalized_domain": domain},
        "status": "pending",
    }
    row.update(overrides)
    return row


def test_claim_pending_run_for_preparation_keeps_pending(db):
    run = _seed_run(db)
    claimed = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=NOW
    )
    db.commit()
    db.refresh(run)

    assert claimed is not None
    assert claimed.id == run.id
    assert claimed.status == "pending"
    assert claimed.started_at == NOW
    assert run.status == "pending"
    assert run.started_at == NOW


def test_claim_pending_run_for_preparation_requires_null_started_at(db):
    run = _seed_run(db, started_at=NOW)
    assert (
        repo.claim_pending_run_for_preparation(db, run_id=run.id, started_at=LATER)
        is None
    )
    db.refresh(run)
    assert run.started_at == NOW
    assert run.status == "pending"


def test_claim_pending_run_for_preparation_misses_non_pending(db):
    run = _seed_run(db, status="running")
    assert (
        repo.claim_pending_run_for_preparation(db, run_id=run.id, started_at=NOW)
        is None
    )


def test_claim_pending_run_for_preparation_only_once(db):
    run = _seed_run(db)
    first = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=NOW
    )
    db.flush()
    second = repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=LATER
    )
    assert first is not None
    assert first.status == "pending"
    assert second is None


def test_commit_preparation_manifest_zero_source_writes_succeeded(db):
    run = _seed_run(db, started_at=NOW)
    frozen = {"classify_model": "m1", "agent_model": "m2"}
    updated = repo.commit_preparation_manifest(
        db,
        run,
        source_count=0,
        url_total=0,
        params=frozen,
        status="succeeded",
    )
    db.commit()
    db.refresh(run)

    assert updated.status == "succeeded"
    assert run.status == "succeeded"
    assert run.source_count == 0
    assert run.url_total == 0
    assert run.params == frozen


def test_commit_preparation_manifest_nonzero_writes_running(db):
    run = _seed_run(db, started_at=NOW)
    frozen = {"classify_model": "m1"}
    updated = repo.commit_preparation_manifest(
        db,
        run,
        source_count=2,
        url_total=5,
        params=frozen,
        status="running",
    )
    db.commit()
    db.refresh(run)

    assert updated.status == "running"
    assert run.status == "running"
    assert run.source_count == 2
    assert run.url_total == 5
    assert run.params == frozen


def test_atomic_increment_after_classification_rejects_non_running(db):
    run = _seed_run(db, status="pending", url_total=10)
    ok = repo.atomic_increment_after_classification(
        db,
        run_id=run.id,
        classified_delta=1,
        failed_delta=0,
        combo_delta=2,
    )
    db.refresh(run)
    assert ok is False
    assert run.url_classified == 0
    assert run.combo_total == 0


def test_atomic_increment_after_classification_accumulates(db):
    run = _seed_run(db, status="running", url_total=10)
    first = repo.atomic_increment_after_classification(
        db,
        run_id=run.id,
        classified_delta=2,
        failed_delta=0,
        combo_delta=3,
    )
    second = repo.atomic_increment_after_classification(
        db,
        run_id=run.id,
        classified_delta=1,
        failed_delta=1,
        combo_delta=2,
    )
    db.refresh(run)
    assert first is True
    assert second is True
    assert run.url_classified == 3
    assert run.url_classification_failed == 1
    assert run.combo_total == 5


def test_atomic_increment_after_combo_rejects_non_running(db):
    run = _seed_run(db, status="succeeded", combo_total=2)
    ok = repo.atomic_increment_after_combo(
        db, run_id=run.id, succeeded_delta=1
    )
    db.refresh(run)
    assert ok is False
    assert run.combo_succeeded == 0


def test_atomic_increment_after_combo_accumulates_serial_calls(db):
    run = _seed_run(db, status="running", combo_total=3)
    first = repo.atomic_increment_after_combo(
        db, run_id=run.id, succeeded_delta=1
    )
    second = repo.atomic_increment_after_combo(
        db, run_id=run.id, failed_delta=1
    )
    db.refresh(run)
    assert first is True
    assert second is True
    assert run.combo_succeeded == 1
    assert run.combo_skipped == 0
    assert run.combo_failed == 1


def test_try_finalize_run_all_success(db):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_classified=2,
        combo_total=2,
        combo_succeeded=2,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "a.example", status="succeeded"),
            _classification_row(run, "b.example", status="succeeded"),
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "succeeded"
    assert run.status == "succeeded"
    assert run.completed_at == NOW
    assert run.error_summary is None


def test_try_finalize_run_partial_success(db):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_classified=2,
        combo_total=2,
        combo_succeeded=1,
        combo_failed=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "partial_success"
    assert run.status == "partial_success"
    assert run.completed_at == NOW
    assert run.error_summary == build_error_summary(
        message="partial_success", stage="pipeline"
    )


def test_try_finalize_run_all_classification_failed_zero_combo(db):
    run = _seed_run(
        db,
        status="running",
        url_total=3,
        url_classification_failed=3,
        combo_total=0,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "a.example", status="failed"),
            _classification_row(run, "b.example", status="failed"),
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert terminal == "failed"
    assert run.status == "failed"
    assert run.completed_at == NOW
    assert run.error_summary == build_error_summary(
        message="no_combo_succeeded", stage="pipeline"
    )


def test_try_finalize_run_skips_when_classification_not_terminal(db):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_classified=1,
        combo_total=1,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_row(run, "done.example", status="succeeded"),
            _classification_row(run, "open.example", status="pending"),
        ],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.refresh(run)
    assert terminal is None
    assert run.status == "running"
    assert run.completed_at is None


def test_try_finalize_run_skips_when_combo_not_done(db):
    run = _seed_run(
        db,
        status="running",
        combo_total=2,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_row(run, "a.example", status="succeeded")],
    )
    terminal = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.refresh(run)
    assert terminal is None
    assert run.status == "running"


def test_try_finalize_run_already_terminal_does_not_rewrite(db):
    run = _seed_run(
        db,
        status="running",
        combo_total=1,
        combo_succeeded=1,
    )
    tasks_repo.create_classification_tasks(
        db,
        [_classification_row(run, "a.example", status="succeeded")],
    )
    first = repo.try_finalize_run(db, run_id=run.id, now=NOW)
    db.commit()
    db.refresh(run)
    assert first == "succeeded"
    assert run.completed_at == NOW

    second = repo.try_finalize_run(db, run_id=run.id, now=LATER)
    db.commit()
    db.refresh(run)
    assert second is None
    assert run.status == "succeeded"
    assert run.completed_at == NOW
