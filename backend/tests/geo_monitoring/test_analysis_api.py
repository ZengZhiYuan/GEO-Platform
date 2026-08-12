"""分析触发 API 测试。"""

from __future__ import annotations

import pytest

from app.core.timezone import now_store

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import MonitorRun
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run


def _patch_llm(monkeypatch) -> FakeLLMClient:
    return patch_fake_llm_for_analyze(monkeypatch)


def _seed_finalize_dispatch_failure(client, session_factory, monkeypatch) -> int:
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "skipped"
        db.commit()
        run_id = run.id

    def fail_finalize_send(_run_id: int) -> None:
        raise RuntimeError("finalize broker unavailable")

    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send", fail_finalize_send
    )
    response = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")
    assert response.status_code == 503
    return run_id


def test_trigger_analysis_rejects_when_already_running(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "running"
        run.workflow_finalized_at = now_store()
        db.commit()
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40911
    assert "分析" in body["message"]


def test_trigger_analysis_allows_rerun_after_completed(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda current_run_id: dispatched.append(current_run_id),
    )
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "completed"
        run.workflow_finalized_at = now_store()
        run.citation_tracking_status = "completed"
        db.commit()
        run_id = seeded["run_id"]

    first = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert first.status_code == 200
    first_data = first.json()["data"]
    assert first.json()["code"] == 0
    assert first_data["queued"] is True
    assert first_data["analysis_status"] == "pending"
    assert first_data["run_analysis_status"] == "pending"
    assert dispatched == [run_id]

    second = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert second.status_code == 200
    assert second.json()["data"]["queued"] is False
    assert dispatched == [run_id]


def test_trigger_analysis_rejects_when_collection_not_terminal(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "collecting"
        run.collection_status = "running"
        run.workflow_finalized_at = now_store()
        db.commit()
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40910


@pytest.mark.parametrize(
    ("runtime_status", "expected_code"),
    [
        ("queued", 40914),
        ("running", 40914),
        ("completed", 0),
        ("failed", 0),
    ],
)
def test_trigger_analysis_rejects_active_collection_backfill(
    client, session_factory, monkeypatch, runtime_status, expected_code
):
    """补录 queued/running 时手工分析互斥 40914；终态补录放行。"""
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.result_json = {
            **(run.result_json or {}),
            "collection_backfill_runtime": {
                "job_id": "job-active",
                "status": runtime_status,
            },
        }
        run.workflow_finalized_at = now_store()
        run.analysis_status = "completed"
        db.commit()
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    if expected_code == 40914:
        assert response.status_code == 409
        body = response.json()
        assert body["code"] == 40914
        assert "补录" in body["message"]
    else:
        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        assert body["data"]["queued"] is True


def test_trigger_analysis_rejects_nonterminal_collection_on_terminal_run(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.collection_status = "running"
        run.workflow_finalized_at = now_store()
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40910


def test_trigger_analysis_returns_persisted_status_when_not_queued(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",), with_valid_answers=False)
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "skipped"
        run.workflow_finalized_at = now_store()
        run.citation_tracking_status = "skipped"
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 200
    assert response.json()["data"]["queued"] is False
    assert response.json()["data"]["analysis_status"] == "skipped"
    assert response.json()["data"]["run_analysis_status"] == "skipped"


def test_trigger_analysis_rejects_unfinalized_run(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40910


def test_trigger_analysis_rejects_collection_only_run(
    client, session_factory, monkeypatch
):
    """Collection-only Run has no analysis branch, even after collection finalization."""
    _patch_llm(monkeypatch)
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda current_run_id: dispatched.append(current_run_id),
    )
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_mode = "collection_only"
        run.workflow_finalized_at = now_store()
        run.analysis_status = "skipped"
        run.fact_integrity_status = None
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    assert "采集专用" in response.json()["message"]
    assert dispatched == []


def test_trigger_analysis_rejects_cancelled_run(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "cancelled"
        run.collection_status = "cancelled"
        run.workflow_finalized_at = now_store()
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40910


def test_trigger_analysis_preserves_terminal_tracking_before_dispatch(
    client, session_factory, monkeypatch
):
    """Reanalysis must not alter independent citation tracking state or audit."""
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda run_id: dispatched.append(run_id),
    )
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "completed"
        run.workflow_finalized_at = now_store()
        run.citation_tracking_status = "completed"
        run.citation_tracking_started_at = now_store()
        run.citation_tracking_finished_at = now_store()
        run.result_json = {
            "citation_tracking": {
                "attempt_count": 4,
                "citation_count": 7,
                "skip_reason": "fact_integrity_revoked",
                "invalidated_at": now_store().isoformat(),
                "last_error": "old failure",
                "dispatch_token": "old-owner",
                "dispatch_state": "queued",
                "dispatch_history": [{"token": "older", "outcome": "completed"}],
            }
        }
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 200
    assert response.json()["data"]["queued"] is True
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        tracking = run.result_json["citation_tracking"]
        assert run.analysis_status == "pending"
        assert run.citation_tracking_status == "completed"
        assert run.citation_tracking_started_at is not None
        assert run.citation_tracking_finished_at is not None
        assert tracking["attempt_count"] == 4
        assert tracking["citation_count"] == 7
        assert tracking["dispatch_history"] == [
            {"token": "older", "outcome": "completed"}
        ]
        assert tracking["skip_reason"] == "fact_integrity_revoked"
        assert tracking["invalidated_at"]
        assert tracking["last_error"] == "old failure"
        assert tracking["dispatch_token"] == "old-owner"
        assert tracking["dispatch_state"] == "queued"
    assert dispatched == [run_id]


def test_manual_analysis_recovers_finalize_dispatch_failure(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    run_id = _seed_finalize_dispatch_failure(client, session_factory, monkeypatch)
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda current_run_id: dispatched.append(current_run_id),
    )

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 200
    assert response.json()["data"]["queued"] is True
    assert dispatched == [run_id]
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        runtime = (run.result_json or {}).get("analysis_runtime") or {}
        assert run.analysis_status == "pending"
        assert run.citation_tracking_status == "pending"
        assert "analysis_dispatch_error" not in runtime
        assert "workflow_finalize_dispatch_token" not in runtime
        assert "workflow_finalize_dispatch_failure" not in runtime
        assert run.result_json["analysis_reactivation_history"][-1][
            "reactivation_reason"
        ] == "workflow_finalize_dispatch_failure"

    duplicate = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert duplicate.status_code == 200
    assert duplicate.json()["data"]["queued"] is False
    assert dispatched == [run_id]


def test_manual_analysis_finalize_recovery_remains_retryable_after_broker_failure(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    run_id = _seed_finalize_dispatch_failure(client, session_factory, monkeypatch)

    def fail_manual_send(_run_id: int) -> None:
        raise RuntimeError("manual broker unavailable")

    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send", fail_manual_send
    )
    with pytest.raises(RuntimeError, match="manual broker unavailable"):
        client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        assert run.analysis_status == "failed"
        assert run.citation_tracking_status == "pending"

    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda current_run_id: dispatched.append(current_run_id),
    )
    retried = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert retried.status_code == 200
    assert retried.json()["data"]["queued"] is True
    assert dispatched == [run_id]


def test_trigger_analysis_rejects_other_active_project_run(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "completed"
        run.workflow_finalized_at = now_store()
        run.citation_tracking_status = "completed"
        blocker = MonitorRun(
            run_no="ANALYSIS-REACTIVATION-BLOCKER",
            project_id=run.project_id,
            prompt_set_id=run.prompt_set_id,
            prompt_set_version=run.prompt_set_version,
            status="collecting",
            collection_status="running",
            analysis_status="skipped",
            citation_tracking_status="pending",
            platform_codes=["qwen"],
            collection_source="official",
            expected_query_count=1,
            total_tasks=1,
        )
        db.add(blocker)
        db.commit()
        run_id = run.id

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 409
    assert response.json()["code"] == 40910
    with session_factory() as db:
        assert db.get(MonitorRun, run_id).analysis_status == "completed"


@pytest.mark.parametrize("tracking_status", ["pending", "running"])
def test_trigger_analysis_ignores_current_tracking_in_progress(
    client, session_factory, monkeypatch, tracking_status
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "completed"
        run.workflow_finalized_at = now_store()
        run.citation_tracking_status = tracking_status
        db.commit()
        run_id = run.id

    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda current_run_id: dispatched.append(current_run_id),
    )
    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 200
    assert response.json()["data"]["queued"] is True
    assert dispatched == [run_id]
    with session_factory() as db:
        assert db.get(MonitorRun, run_id).citation_tracking_status == tracking_status


def test_trigger_analysis_allows_skipped_analysis_with_plain_pending_tracking(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "skipped"
        run.workflow_finalized_at = now_store()
        run.citation_tracking_status = "pending"
        db.commit()
        run_id = run.id

    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        lambda current_run_id: dispatched.append(current_run_id),
    )
    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 200
    assert response.json()["data"]["queued"] is True
    assert dispatched == [run_id]


def test_get_run_analysis_observation_metrics_and_insight(client, session_factory):
    """Task 13: run analysis KPIs from Metric Engine; insights from PlatformInsight only."""
    from datetime import datetime
    from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
    from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, MonitorRun, Prompt, PromptSet
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
        ObservationAnalysisState,
        ObservationBrand,
        PlatformInsight,
    )
    from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)
    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(project_name="analysis-t13", status="active")
        db.add(project)
        db.flush()
        target = Brand(project_id=project.id, brand_name="杭州宋城", brand_type="target", status="active")
        db.add(target)
        db.flush()
        prompt_set = PromptSet(project_id=project.id, set_name="a", version_no="v1", status="active", prompt_count=1)
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q", contains_brand=False, enabled=True, sort_order=0)
        db.add(prompt)
        db.flush()
        db.add(AIPlatform(platform_code="qwen", platform_name="通义", adapter_type="openai_compatible", enabled=True))
        db.flush()
        run = MonitorRun(
            run_no="A13-1", project_id=project.id, prompt_set_id=prompt_set.id,
            prompt_set_version="v1", brand_scope_version="bs-v1", collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION, metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION, fact_integrity_status="passed",
            platform_codes=["qwen"], status="completed", collection_status="completed",
            analysis_status="completed", completed_at=datetime(2026, 7, 10, 10, 0, 0),
            finished_at=datetime(2026, 7, 10, 10, 0, 0), total_tasks=1, expected_query_count=1,
            succeeded_tasks=1, valid_answer_count=1,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        obs = Observation(
            id=next_segment_id(), project_id=project.id, run_id=run.id, prompt_id=prompt.id,
            platform_code="qwen", status="success", is_valid=True, contains_brand=False,
            raw_text="宋城", normalized_text="宋城", normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=datetime(2026, 7, 10, 10, 0, 0),
        )
        db.add(obs)
        db.flush()
        db.add(ObservationAnalysisState(
            id=next_segment_id(), observation_id=obs.id, observation_brand_id=None,
            analyzer_code="brand", status="success", analysis_version=CURRENT_NORMALIZATION_VERSION,
        ))
        db.add(ObservationBrand(
            id=next_segment_id(), observation_id=obs.id, run_brand_scope_id=target_scope.id,
            is_mentioned=True, mention_count=1, first_position=0, rank_no=1,
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        ))
        db.add(PlatformInsight(
            id=next_segment_id(), run_id=run.id, platform_code="qwen",
            insight_code="platform_summary", analysis_version=1, status="success",
            content_json={"risk": "low", "insights": {"summary": "insight-only"}},
        ))
        db.commit()
        run_id = run.id

    data = client.get(f"/api/geo-monitoring/runs/{run_id}/analysis").json()["data"]
    platform = data["platforms"][0]
    assert isinstance(platform["brand_mention_rate"], str)
    assert platform["improvement_json"] == {"summary": "insight-only"}
    assert (platform.get("summary_json") or {}).get("risk") == "low"
    shutdown_id_generator()
