"""骨架分析 send-then-confirm 分发：按 kind 路由、独立确认、单条失败隔离。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.skeleton.dispatch import dispatch_task_ids

NOW = datetime(2026, 8, 13, 12, 0, 0)
WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)
CLASSIFY_LEASE = timedelta(seconds=1200)
COMBO_LEASE = timedelta(seconds=2700)
RETRY = timedelta(seconds=60)


def _freeze_now(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.dispatch.now_store",
        lambda: NOW,
    )


def _seed_run(db) -> SkeletonAnalysisRun:
    run = skeleton_repo.create_run(
        db,
        project_id=1,
        tenant_id=9,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params=None,
    )
    run.status = "running"
    db.commit()
    db.refresh(run)
    return run


def _seed_pending_classification_task(
    db, *, domain: str = "classify.example", **overrides
) -> SkeletonTask:
    run = db.get(SkeletonAnalysisRun, overrides.pop("run_id", None)) if "run_id" in overrides else None
    if run is None:
        run = _seed_run(db)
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
    created = tasks_repo.create_classification_tasks(db, [row])
    db.commit()
    db.refresh(created[0])
    return created[0]


def _seed_pending_combo_task(
    db, *, domain: str = "combo.example", article_type_code: str = "how_to", **overrides
) -> SkeletonTask:
    run = _seed_run(db)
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
    created = tasks_repo.insert_combo_tasks(db, [row])
    db.commit()
    db.refresh(created[0])
    return created[0]


def test_dispatch_routes_by_kind_and_uses_matching_lease(
    db, session_factory, monkeypatch
):
    _freeze_now(monkeypatch)
    classification_task = _seed_pending_classification_task(db)
    combo_task = _seed_pending_combo_task(db)
    sent_classification: list[int] = []
    sent_combo: list[int] = []

    result = dispatch_task_ids(
        session_factory,
        [classification_task.id, combo_task.id],
        send_classification=sent_classification.append,
        send_combo=sent_combo.append,
    )

    assert result.sent == 2
    assert sent_classification == [classification_task.id]
    assert sent_combo == [combo_task.id]
    db.expire_all()
    refreshed_classification = db.get(SkeletonTask, classification_task.id)
    refreshed_combo = db.get(SkeletonTask, combo_task.id)
    assert refreshed_classification.next_dispatch_at > refreshed_combo.dispatched_at
    assert refreshed_classification.dispatched_at == NOW
    assert refreshed_combo.dispatched_at == NOW
    assert refreshed_classification.next_dispatch_at == NOW + CLASSIFY_LEASE
    assert refreshed_combo.next_dispatch_at == NOW + COMBO_LEASE
    assert refreshed_classification.dispatch_attempt_count == 1
    assert refreshed_combo.dispatch_attempt_count == 1


def test_dispatch_confirms_after_send_and_clears_old_error(
    db, session_factory, monkeypatch
):
    _freeze_now(monkeypatch)
    old_error = build_error_summary(message="dispatch_failed", stage="dispatch")
    task = _seed_pending_classification_task(
        db, error_summary=old_error, next_dispatch_at=NOW
    )
    seen_at_send: list[datetime | None] = []

    def send(task_id: int) -> None:
        db.expire_all()
        row = db.get(SkeletonTask, task_id)
        seen_at_send.append(row.dispatched_at)

    result = dispatch_task_ids(
        session_factory,
        [task.id],
        send_classification=send,
        send_combo=lambda _tid: None,
    )

    assert result.sent == 1
    assert seen_at_send == [None]
    db.expire_all()
    row = db.get(SkeletonTask, task.id)
    assert row.dispatched_at == NOW
    assert row.dispatch_attempt_count == 1
    assert row.next_dispatch_at == NOW + CLASSIFY_LEASE
    assert row.error_summary is None


def test_dispatch_failure_keeps_dispatched_at_and_retries_in_60s(
    db, session_factory, monkeypatch
):
    _freeze_now(monkeypatch)
    previous = NOW - timedelta(minutes=5)
    task = _seed_pending_classification_task(
        db, dispatched_at=previous, dispatch_attempt_count=1
    )

    def send(_task_id: int) -> None:
        raise RuntimeError("secret https://example.com/leak?token=abc")

    result = dispatch_task_ids(
        session_factory,
        [task.id],
        send_classification=send,
        send_combo=lambda _tid: None,
    )

    assert result.sent == 0
    assert result.failed == 1
    db.expire_all()
    row = db.get(SkeletonTask, task.id)
    assert row.dispatched_at == previous
    assert row.dispatch_attempt_count == 2
    assert row.next_dispatch_at == NOW + RETRY
    assert row.error_summary is not None
    assert row.error_summary["stage"] == "dispatch"
    assert row.error_summary["message"] == "dispatch_failed"
    assert row.error_summary["exc_type"] == "RuntimeError"
    assert "token=abc" not in str(row.error_summary)


def test_first_dispatch_failure_leaves_dispatched_at_null(
    db, session_factory, monkeypatch
):
    _freeze_now(monkeypatch)
    task = _seed_pending_combo_task(db)

    def send(_task_id: int) -> None:
        raise RuntimeError("broker down")

    result = dispatch_task_ids(
        session_factory,
        [task.id],
        send_classification=lambda _tid: None,
        send_combo=send,
    )

    assert result.failed == 1
    db.expire_all()
    row = db.get(SkeletonTask, task.id)
    assert row.dispatched_at is None
    assert row.dispatch_attempt_count == 1
    assert row.next_dispatch_at == NOW + RETRY


def test_one_send_failure_does_not_block_remaining_tasks(
    db, session_factory, monkeypatch
):
    _freeze_now(monkeypatch)
    first = _seed_pending_classification_task(db, domain="a.example")
    second = _seed_pending_classification_task(
        db, domain="b.example", run_id=first.run_id
    )
    third = _seed_pending_classification_task(
        db, domain="c.example", run_id=first.run_id
    )
    sent: list[int] = []

    def send(task_id: int) -> None:
        if task_id == second.id:
            raise RuntimeError("broker down")
        sent.append(task_id)

    result = dispatch_task_ids(
        session_factory,
        [first.id, second.id, third.id],
        send_classification=send,
        send_combo=lambda _tid: None,
    )

    assert result.sent == 2
    assert result.failed == 1
    assert sent == [first.id, third.id]
    db.expire_all()
    assert db.get(SkeletonTask, first.id).dispatched_at == NOW
    assert db.get(SkeletonTask, second.id).dispatched_at is None
    assert db.get(SkeletonTask, third.id).dispatched_at == NOW


def test_invalid_task_ids_do_not_enter_service_layer(db, session_factory, monkeypatch):
    _freeze_now(monkeypatch)
    valid = _seed_pending_classification_task(db)
    sent: list[int] = []

    result = dispatch_task_ids(
        session_factory,
        [0, -1, "12", True, 1.5, None, valid.id],
        send_classification=sent.append,
        send_combo=sent.append,
    )

    assert sent == [valid.id]
    assert result.sent == 1
    assert result.skipped == 6


def test_missing_task_is_skipped_without_send(db, session_factory, monkeypatch):
    _freeze_now(monkeypatch)
    sent: list[int] = []

    result = dispatch_task_ids(
        session_factory,
        [999_999],
        send_classification=sent.append,
        send_combo=sent.append,
    )

    assert sent == []
    assert result.sent == 0
    assert result.skipped == 1


def test_dispatch_uses_settings_lease_overrides(db, session_factory, monkeypatch):
    _freeze_now(monkeypatch)
    task = _seed_pending_classification_task(db)
    settings = SimpleNamespace(GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS=100)

    dispatch_task_ids(
        session_factory,
        [task.id],
        send_classification=lambda _tid: None,
        send_combo=lambda _tid: None,
        settings=settings,
    )

    db.expire_all()
    row = db.get(SkeletonTask, task.id)
    assert row.next_dispatch_at == NOW + timedelta(seconds=100)
