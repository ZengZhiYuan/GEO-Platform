import pytest
from sqlalchemy import event

from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.worker.actors.work_tracking import track_run_citations
from tests.geo_monitoring.agents.test_graph import _seed_run
from tests.geo_monitoring.observation_factories import init_segment_ids


@pytest.fixture
def tracking_ready_run_id(session_factory):
    init_segment_ids(session_factory)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        run.analysis_status = "completed"
        run.fact_integrity_status = "passed"
        run.citation_tracking_status = "pending"
        db.commit()
        return run.id


def _zero_snapshot(*_args, **_kwargs):
    return {
        "tracked_work_count": 0,
        "cited_work_count": 0,
        "citation_count": 0,
        "citing_prompt_count": 0,
    }


def test_track_run_citations_completes_zero_snapshot(
    tracking_ready_run_id, session_factory, monkeypatch
):
    """Break caught: a valid zero-match execution is misclassified as skipped."""
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        _zero_snapshot,
    )

    track_run_citations.fn(tracking_ready_run_id)

    with session_factory() as db:
        run = db.get(MonitorRun, tracking_ready_run_id)
        tracking = run.result_json["citation_tracking"]
        assert run.citation_tracking_status == "completed"
        assert tracking["citation_count"] == 0
        assert tracking["inventory_evaluated_at"] == (
            run.citation_tracking_started_at.isoformat()
        )


def test_duplicate_tracking_message_executes_once(
    tracking_ready_run_id, session_factory, monkeypatch
):
    """Break caught: duplicate broker messages recompute a completed Run."""
    calls: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        lambda _db, *, project_id, run_id, tenant_id, inventory_evaluated_at: (
            calls.append(run_id) or _zero_snapshot()
        ),
    )

    track_run_citations.fn(tracking_ready_run_id)
    track_run_citations.fn(tracking_ready_run_id)

    assert calls == [tracking_ready_run_id]


def test_tracking_actor_claims_only_its_current_dispatch_owner(
    tracking_ready_run_id, session_factory, monkeypatch
):
    """Break caught: a stale broker message claims a newer pending dispatch."""
    calls: list[int] = []
    with session_factory() as db:
        run = db.get(MonitorRun, tracking_ready_run_id)
        run.result_json = {
            "citation_tracking": {
                "dispatch_token": "current-owner",
                "dispatch_state": "queued",
            }
        }
        db.commit()
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        lambda _db, *, run_id, **_kwargs: (
            calls.append(run_id) or _zero_snapshot()
        ),
    )

    track_run_citations.fn(tracking_ready_run_id)
    track_run_citations.fn(tracking_ready_run_id, "stale-owner")
    with session_factory() as db:
        still_pending = db.get(MonitorRun, tracking_ready_run_id)
        assert still_pending.citation_tracking_status == "pending"
        assert still_pending.result_json["citation_tracking"]["dispatch_state"] == (
            "queued"
        )

    track_run_citations.fn(tracking_ready_run_id, "current-owner")

    assert calls == [tracking_ready_run_id]
    with session_factory() as db:
        completed = db.get(MonitorRun, tracking_ready_run_id)
        tracking = completed.result_json["citation_tracking"]
        assert completed.citation_tracking_status == "completed"
        assert tracking["dispatch_token"] is None
        assert tracking["dispatch_state"] is None
        assert tracking["dispatch_history"][-1]["outcome"] == "completed"


def test_tracking_actor_claim_is_visible_before_snapshot_transaction(
    tracking_ready_run_id, session_factory, monkeypatch
):
    """Break caught: running/attempt audit is invisible while aggregate is paused."""
    commits: list[tuple[str, int]] = []

    def record_commit(session) -> None:
        run = next(
            item
            for item in session.identity_map.values()
            if isinstance(item, MonitorRun) and item.id == tracking_ready_run_id
        )
        attempt_count = int(
            (run.result_json or {}).get("citation_tracking", {}).get(
                "attempt_count", 0
            )
        )
        commits.append((run.citation_tracking_status, attempt_count))

    def compute_inside_transaction(db, **_kwargs):
        assert db.in_transaction()
        assert commits == [("running", 1)]
        return _zero_snapshot()

    event.listen(session_factory.class_, "after_commit", record_commit)
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        compute_inside_transaction,
    )
    try:
        track_run_citations.fn(tracking_ready_run_id)
    finally:
        event.remove(session_factory.class_, "after_commit", record_commit)

    assert commits == [("running", 1), ("completed", 1)]


def test_tracking_actor_passes_locked_source_run_tenant_without_request_auth(
    tracking_ready_run_id, session_factory, monkeypatch
):
    """Break caught: worker request context widens or replaces source Run tenant."""
    observed_tenants: list[int | None] = []
    with session_factory() as db:
        run = db.get(MonitorRun, tracking_ready_run_id)
        project = db.get(MonitorProject, run.project_id)
        run.tenant_id = 33
        project.tenant_id = 44
        db.commit()

    def capture_tenant(_db, *, tenant_id, **_kwargs):
        observed_tenants.append(tenant_id)
        return _zero_snapshot()

    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        capture_tenant,
    )

    track_run_citations.fn(tracking_ready_run_id)

    assert observed_tenants == [33]


def test_tracking_actor_records_sanitized_failure(
    tracking_ready_run_id, session_factory, monkeypatch, caplog
):
    """Break caught: matching errors leak credentials or leave Run running."""
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("Authorization: Bearer secret-token")
        ),
    )

    with pytest.raises(RuntimeError) as raised:
        track_run_citations.fn(tracking_ready_run_id)

    assert "secret-token" not in str(raised.value)
    assert "[REDACTED]" in str(raised.value)
    assert "secret-token" not in caplog.text
    with session_factory() as db:
        run = db.get(MonitorRun, tracking_ready_run_id)
        error = run.result_json["citation_tracking"]["last_error"]
        assert run.citation_tracking_status == "failed"
        assert "secret-token" not in error
        assert "[REDACTED]" in error


def test_tracking_actor_failure_and_retry_preserve_started_at_and_attempts(
    tracking_ready_run_id, session_factory, monkeypatch
):
    """Break caught: Phase B rollback loses attempt audit or retry increment."""
    from app.geo_monitoring.services.run_citation_tracking import (
        reset_failed_tracking_for_retry,
    )

    monkeypatch.setattr(
        "app.worker.actors.work_tracking.SessionLocal",
        session_factory,
    )
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("aggregate failed")
        ),
    )

    for expected_attempt in (1, 2):
        with pytest.raises(RuntimeError, match="aggregate failed"):
            track_run_citations.fn(tracking_ready_run_id)
        with session_factory() as db:
            run = db.get(MonitorRun, tracking_ready_run_id)
            tracking = run.result_json["citation_tracking"]
            assert run.citation_tracking_status == "failed"
            assert run.citation_tracking_started_at is not None
            assert run.citation_tracking_finished_at is not None
            assert tracking["attempt_count"] == expected_attempt
            assert tracking["last_error"] == "aggregate failed"
            if expected_attempt == 1:
                reset_failed_tracking_for_retry(db, run)
                db.commit()
