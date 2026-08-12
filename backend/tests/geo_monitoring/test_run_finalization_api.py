"""项目流程收尾屏障与分析推进 API 测试。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import MonitorProject, MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from tests.geo_monitoring.agents.test_graph import _seed_run
from tests.geo_monitoring.observation_factories import init_segment_ids


def _seed_finalizable_run(session_factory, *, valid_answers: bool = True) -> int:
    init_segment_ids(session_factory)
    with session_factory() as db:
        seeded = _seed_run(
            db,
            platforms=("qwen",),
            with_valid_answers=valid_answers,
        )
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "skipped"
        db.commit()
        return run.id


@pytest.mark.parametrize("status", ["pending", "running"])
def test_finalize_rejects_active_observation_with_blocker_counts(
    client, session_factory, status
):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        observation = db.scalar(select(Observation).where(Observation.run_id == run_id))
        observation.status = status
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    assert response.json()["data"] == {
        "observation_count": 1,
        "attempt_count": 0,
        "provider_batch_count": 0,
    }
    with session_factory() as db:
        assert db.get(MonitorRun, run_id).workflow_finalized_at is None


@pytest.mark.parametrize(
    "status",
    ["pending", "running", "submitted", "assigned", "processing", None, "unknown"],
)
def test_finalize_rejects_active_collection_attempt(
    client, session_factory, status
):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        observation_id = db.scalar(
            select(Observation.id).where(Observation.run_id == run_id)
        )
        db.add(
            CollectionAttempt(
                id=next_segment_id(),
                observation_id=observation_id,
                attempt_no=1,
                provider_status=status,
            )
        )
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    assert response.json()["data"]["attempt_count"] == 1


@pytest.mark.parametrize(
    "status",
    ["success", "failed", "cancelled", "completed", "error", "stopped"],
)
def test_finalize_accepts_terminal_collection_attempt(
    client, session_factory, status
):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        observation_id = db.scalar(
            select(Observation.id).where(Observation.run_id == run_id)
        )
        db.add(
            CollectionAttempt(
                id=next_segment_id(),
                observation_id=observation_id,
                attempt_no=1,
                provider_status=status,
            )
        )
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["workflow_finalized"] is True


@pytest.mark.parametrize("status", ["pending", "submitted", "processing"])
def test_finalize_rejects_nonterminal_provider_batch(
    client, session_factory, status
):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        db.add(
            ProviderBatch(
                run_id=run_id,
                provider_name="molizhishu",
                batch_no=1,
                status=status,
            )
        )
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    assert response.json()["data"]["provider_batch_count"] == 1


def test_finalize_rejects_nonterminal_collection_status(client, session_factory):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.collection_status = "running"
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    assert response.json()["data"] == {
        "observation_count": 0,
        "attempt_count": 0,
        "provider_batch_count": 0,
    }


def test_finalize_is_idempotent_and_dispatches_analysis_once(
    client, session_factory, monkeypatch
):
    run_id = _seed_finalizable_run(session_factory)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda current_run_id: sent.append(current_run_id),
    )

    first = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")
    second = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["workflow_finalized_at"] == (
        second.json()["data"]["workflow_finalized_at"]
    )
    assert first.json()["data"]["analysis_queued"] is True
    assert second.json()["data"]["analysis_queued"] is False
    assert sent == [run_id]


def test_collection_terminal_does_not_dispatch_analysis_for_full_run(
    session_factory, monkeypatch
):
    """Break caught: monitoring owns a project-level full-flow call site."""
    run_id = _seed_finalizable_run(session_factory)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda current_run_id: sent.append(current_run_id),
    )

    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.workflow_mode == "full"
        from app.geo_monitoring.services.runs import on_observation_terminal

        on_observation_terminal(db, run_id)

    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.workflow_finalized_at is None
        assert run.analysis_status == "skipped"


def test_collection_terminal_does_not_dispatch_tracking_for_collection_only_run(
    session_factory, monkeypatch
):
    """Break caught: monitoring decides where the project calls tracking."""
    run_id = _seed_finalizable_run(session_factory)
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.track_run_citations.send",
        lambda current_run_id, token: sent.append((current_run_id, token)),
    )

    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.workflow_mode = "collection_only"
        run.fact_integrity_status = None
        db.commit()

        from app.geo_monitoring.services.runs import on_observation_terminal

        on_observation_terminal(db, run_id)

    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.workflow_finalized_at is None
        assert run.analysis_status == "skipped"
        assert run.citation_tracking_status == "pending"


def test_finalize_with_no_valid_answers_does_not_change_tracking(
    client, session_factory, monkeypatch
):
    run_id = _seed_finalizable_run(session_factory, valid_answers=False)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda current_run_id: sent.append(current_run_id),
    )

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["analysis_queued"] is False
    assert data["analysis_status"] == "skipped"
    assert data["citation_tracking_status"] == "pending"
    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.citation_tracking_status == "pending"


def test_finalize_dispatch_failure_preserves_barrier_and_is_retryable(
    client, session_factory, monkeypatch
):
    run_id = _seed_finalizable_run(session_factory)

    def fail_send(_run_id: int) -> None:
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr("app.worker.actors.analysis.analyze_run.send", fail_send)
    failed = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert failed.status_code == 503
    assert failed.json()["code"] == 50303
    with session_factory() as db:
        from app.geo_monitoring.services.analysis import AgentExecution

        run = db.get(MonitorRun, run_id)
        finalized_at = run.workflow_finalized_at
        assert finalized_at is not None
        assert run.analysis_status == "skipped"
        assert run.citation_tracking_status == "pending"
        assert run.citation_tracking_finished_at is None
        runtime = (run.result_json or {}).get("analysis_runtime") or {}
        assert "broker unavailable" in runtime.get("analysis_dispatch_error", "")
        assert "workflow_finalize_dispatch_token" not in runtime
        assert run.error_message is None
        assert "analysis_error" not in (run.result_json or {})
        orchestrator = db.scalar(
            select(AgentExecution).where(
                AgentExecution.run_id == run_id,
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        )
        assert orchestrator is None
        assert (
            ((run.result_json or {}).get("citation_tracking") or {}).get(
                "skip_reason"
            )
            is None
        )

    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda current_run_id: sent.append(current_run_id),
    )
    recovered = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert recovered.status_code == 200
    assert recovered.json()["data"]["workflow_finalized_at"] == finalized_at.isoformat()
    assert sent == [run_id]


def test_finalize_dispatch_failure_does_not_overwrite_existing_orchestrator(
    client, session_factory, monkeypatch
):
    from app.geo_monitoring.services.analysis import AgentExecution, SCHEMA_VERSION

    run_id = _seed_finalizable_run(session_factory)
    started_at = datetime(2026, 8, 1, 9, 0, 0)
    finished_at = datetime(2026, 8, 1, 9, 5, 0)
    with session_factory() as db:
        execution = AgentExecution(
            run_id=run_id,
            platform_code=None,
            agent_code="analysis_orchestrator",
            status="success",
            schema_version=SCHEMA_VERSION,
            started_at=started_at,
            finished_at=finished_at,
            error_message="historic lifecycle note",
        )
        db.add(execution)
        db.commit()
        execution_id = execution.id

    def fail_send(_run_id: int) -> None:
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr("app.worker.actors.analysis.analyze_run.send", fail_send)

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 503
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        execution = db.get(AgentExecution, execution_id)
        assert run.analysis_status == "skipped"
        assert (
            execution.status,
            execution.started_at,
            execution.finished_at,
            execution.error_message,
        ) == (
            "success",
            started_at,
            finished_at,
            "historic lifecycle note",
        )


def test_finalize_does_not_restore_analysis_that_worker_already_claimed_and_failed(
    client, session_factory, monkeypatch
):
    from app.geo_monitoring.services.analysis import (
        begin_run_analysis,
        record_run_analysis_error,
    )
    from app.geo_monitoring.services.run_citation_tracking import mark_tracking_skipped

    run_id = _seed_finalizable_run(session_factory)

    def claim_fail_then_raise(current_run_id: int) -> None:
        with session_factory() as worker_db:
            claimed = begin_run_analysis(worker_db, current_run_id)
            assert claimed is not None
            record_run_analysis_error(
                worker_db,
                claimed,
                "worker execution failed",
                commit=False,
            )
            mark_tracking_skipped(worker_db, claimed, "analysis_failed")
            worker_db.commit()
        raise RuntimeError("broker acknowledgement lost")

    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send", claim_fail_then_raise
    )

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 503
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.workflow_finalized_at is not None
        assert run.analysis_status == "failed"
        assert run.citation_tracking_status == "skipped"
        assert run.error_message == "worker execution failed"
        assert "workflow_finalize_dispatch_token" not in (
            (run.result_json or {}).get("analysis_runtime") or {}
        )


@pytest.mark.parametrize("case", ["missing", "soft_deleted", "missing_project"])
def test_finalize_hides_invisible_runs(client, session_factory, case):
    run_id = 999_999
    if case != "missing":
        run_id = _seed_finalizable_run(session_factory)
        with session_factory() as db:
            run = db.get(MonitorRun, run_id)
            if case == "soft_deleted":
                run.is_deleted = True
            else:
                run.project_id = 999_999
            db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 200
    assert response.json()["code"] == 40400


def test_finalize_hides_cross_tenant_run(auth_enabled_client, session_factory):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        project = db.get(MonitorProject, run.project_id)
        project.tenant_id = 100
        db.commit()

    response = auth_enabled_client.post(
        f"/api/geo-monitoring/runs/{run_id}/finalize",
        headers={"Authorization": "Bearer tenant-b-token"},
    )

    assert response.status_code == 200
    assert response.json()["code"] == 40400


def test_finalize_rejects_visible_cancelled_run(client, session_factory):
    run_id = _seed_finalizable_run(session_factory)
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.status = "cancelled"
        run.collection_status = "cancelled"
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 409
    assert response.json()["code"] == 40910


def test_finalize_rechecks_cancelled_status_after_aggregation(
    client, session_factory, monkeypatch
):
    run_id = _seed_finalizable_run(session_factory)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda current_run_id: sent.append(current_run_id),
    )
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.status = "collecting"
        run.collection_status = "running"
        observation = db.scalar(
            select(Observation).where(Observation.run_id == run_id)
        )
        observation.status = "cancelled"
        observation.is_valid = False
        db.commit()

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.workflow_finalized_at is None
