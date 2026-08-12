"""分析触发 API 测试。"""

from __future__ import annotations

import pytest

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import MonitorRun
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run


def _patch_llm(monkeypatch) -> FakeLLMClient:
    return patch_fake_llm_for_analyze(monkeypatch)


def test_trigger_analysis_rejects_when_already_running(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "running"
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
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]

    first = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert first.status_code == 200
    first_data = first.json()["data"]
    assert first.json()["code"] == 0
    assert first_data["queued"] is True
    assert first_data["analysis_status"] == "pending"
    assert first_data["run_analysis_status"] == "completed"

    second = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert second.status_code == 200
    second_data = second.json()["data"]
    assert second.json()["code"] == 0
    assert second_data["queued"] is True
    assert second_data["run_analysis_status"] == "completed"


def test_trigger_analysis_rejects_when_collection_not_terminal(
    client, session_factory, monkeypatch
):
    _patch_llm(monkeypatch)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "collecting"
        run.collection_status = "running"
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
