"""评价词引用溯源历史回填脚本契约（默认 dry-run、断点续跑与跳过原因）。"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    BrandSentimentPhrase,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.analysis_guard import AnalysisExecutionFenced
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)
from tests.geo_monitoring.observation_factories import init_segment_ids

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import backfill_sentiment_sources as backfill  # noqa: E402

_DAY = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _segment_ids(session_factory):
    init_segment_ids(session_factory)
    yield
    shutdown_id_generator()


def _seed_project(session_factory, *, tenant_id: int | None = 100) -> dict:
    with session_factory() as db:
        project = MonitorProject(
            project_name=f"backfill-{next_segment_id()}",
            status="active",
            tenant_id=tenant_id,
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="回填问题集",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.commit()
        return {"project_id": project.id, "prompt_set_id": prompt_set.id}


def _seed_run(
    session_factory,
    context: dict,
    *,
    token: str = "tok-1",
    status: str = "completed",
    analysis_status: str = "completed",
    is_deleted: bool = False,
    provider_index: int | None = 3,
    citation_no_source: str | None = "provider_index",
    evidence: str = "很好[citation:3]",
    answer: str | None = None,
    observations: int = 1,
) -> dict:
    with session_factory() as db:
        project = db.get(MonitorProject, context["project_id"])
        prompt_set = db.get(PromptSet, context["prompt_set_id"])
        run = MonitorRun(
            run_no=f"RUN-BACKFILL-{next_segment_id()}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status=status,
            collection_status="completed",
            analysis_status=analysis_status,
            report_status="skipped",
            collection_source="molizhishu",
            platform_codes=["qwen"],
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=_DAY,
            finished_at=_DAY,
            is_deleted=is_deleted,
            result_json={"analysis_runtime": {"execution_token": token}},
        )
        db.add(run)
        db.flush()
        scope = RunBrandScope(
            id=next_segment_id(),
            run_id=run.id,
            brand_identity_id=next_segment_id(),
            configured_brand_id_snapshot=next_segment_id(),
            brand_key_snapshot="目标品牌",
            display_name_snapshot="目标品牌",
            brand_role="target",
            is_configured=True,
            is_active=True,
            activation_generation_snapshot=1,
        )
        db.add(scope)
        db.flush()
        key = build_citation_url_match_key("https://example.com/source")
        brand_ids: list[int] = []
        for index in range(observations):
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"bf-{run.id}-{index}",
                prompt_text="目标品牌怎么样？",
                contains_brand=True,
                enabled=True,
            )
            db.add(prompt)
            db.flush()
            observation = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=answer if answer is not None else f"目标品牌{evidence}",
                normalized_text=answer if answer is not None else f"目标品牌{evidence}",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=_DAY,
            )
            db.add(observation)
            db.flush()
            brand = ObservationBrand(
                id=next_segment_id(),
                observation_id=observation.id,
                run_brand_scope_id=scope.id,
                is_mentioned=True,
                mention_count=1,
            )
            db.add(brand)
            db.flush()
            brand_ids.append(brand.id)
            citation = ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=3,
                provider_index=provider_index,
                citation_no_source=citation_no_source,
                title="来源",
                url="https://example.com/source",
                normalized_url=key.normalized_url,
                normalized_domain="example.com",
                url_match_version=key.version,
                url_match_hash=key.sha256,
                is_citation=True,
            )
            db.add(citation)
            db.flush()
            db.add(
                BrandSentimentPhrase(
                    id=next_segment_id(),
                    observation_brand_id=brand.id,
                    sentiment="positive",
                    raw_phrase="很好",
                    normalized_phrase="很好",
                    evidence_text=evidence,
                    extraction_model_provider="molizhishu",
                    extraction_version=2,
                )
            )
        db.commit()
        return {"run_id": run.id, "brand_ids": brand_ids}


def _run(session_factory, context, **kwargs):
    return backfill.run_backfill(
        project_id=context["project_id"],
        session_factory=session_factory,
        **kwargs,
    )


@pytest.mark.parametrize("tenant_id", [100, None])
def test_dry_run_reports_without_writing(session_factory, tenant_id):
    context = _seed_project(session_factory, tenant_id=tenant_id)
    _seed_run(session_factory, context)

    report = _run(session_factory, context)
    assert report["status"] == "completed"
    assert report["links_written"] == 0
    assert report["links_would_write"] == 1
    assert report["matched_phrase_count"] == 1
    assert report["status_counts"] == {"resolved": 1}

    with session_factory() as db:
        phrase = db.execute(select(BrandSentimentPhrase)).scalar_one()
        assert phrase.citation_resolution_json is None
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


@pytest.mark.parametrize("tenant_id", [100, None])
def test_apply_is_idempotent_and_rerunnable(session_factory, tenant_id):
    context = _seed_project(session_factory, tenant_id=tenant_id)
    _seed_run(session_factory, context)

    first = _run(session_factory, context, apply=True)
    assert first["links_written"] == 1

    with session_factory() as db:
        phrase = db.execute(select(BrandSentimentPhrase)).scalar_one()
        assert phrase.citation_resolution_json["status"] == "resolved"
        link = db.execute(select(BrandSentimentPhraseCitation)).scalar_one()
        assert link.tenant_id == tenant_id

    second = _run(session_factory, context, apply=True)
    assert second["links_written"] == 1
    with session_factory() as db:
        assert (
            len(db.execute(select(BrandSentimentPhraseCitation)).scalars().all())
            == 1
        )


def test_backfill_writes_adjacent_answer_citation_for_plain_evidence(session_factory):
    context = _seed_project(session_factory, tenant_id=None)
    evidence = "服务很好"
    answer = f"目标品牌{evidence}。[citation:3]"
    seeded = _seed_run(session_factory, context, evidence=evidence, answer=answer)

    preview = _run(session_factory, context, run_id=seeded["run_id"])
    assert preview["links_would_write"] == 1
    assert preview["links_written"] == 0
    report = _run(session_factory, context, run_id=seeded["run_id"], apply=True)
    assert report["links_written"] == 1

    with session_factory() as db:
        link = db.execute(select(BrandSentimentPhraseCitation)).scalar_one()
        assert link.marker_no == 3
        occurrence = link.marker_occurrences_json[0]
        assert occurrence["field"] == "answer_text"
        assert answer[occurrence["start"] : occurrence["end"]] == "[citation:3]"
        phrase = db.get(BrandSentimentPhrase, link.phrase_id)
        assert phrase.evidence_text == evidence
        assert phrase.citation_resolution_json["status"] == "resolved"


def test_analysis_running_run_is_skipped(session_factory):
    context = _seed_project(session_factory)
    _seed_run(
        session_factory,
        context,
        status="analyzing",
        analysis_status="running",
    )

    report = _run(session_factory, context, apply=True)
    assert report["runs_skipped"] == 1
    assert report["skipped_items"][0]["reason"] == "analysis_running"
    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_deleted_run_is_skipped(session_factory):
    context = _seed_project(session_factory)
    _seed_run(session_factory, context, is_deleted=True)

    report = _run(session_factory, context, apply=True)
    assert report["runs_skipped"] == 1
    assert report["skipped_items"][0]["reason"] == "run_deleted"
    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_unknown_legacy_numbering_is_not_promoted(session_factory):
    context = _seed_project(session_factory)
    _seed_run(
        session_factory,
        context,
        provider_index=None,
        citation_no_source=None,
    )

    dry = _run(session_factory, context)
    assert dry["status_counts"] == {"unresolved": 1}
    assert dry["reason_counts"]["numbering_unverified"] == 1
    assert dry["matched_phrase_count"] == 0

    applied = _run(session_factory, context, apply=True)
    assert applied["links_written"] == 0
    with session_factory() as db:
        phrase = db.execute(select(BrandSentimentPhrase)).scalar_one()
        assert phrase.citation_resolution_json["status"] == "unresolved"
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_cross_project_run_id_is_not_processed(session_factory):
    first = _seed_project(session_factory)
    second = _seed_project(session_factory)
    second_run = _seed_run(session_factory, second)

    report = _run(
        session_factory, first, run_id=second_run["run_id"], apply=True
    )
    assert report["status"] == "skipped"
    assert report["reason"] == "run_not_in_project"
    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_after_id_cursor_skips_completed_runs(session_factory):
    context = _seed_project(session_factory)
    first = _seed_run(session_factory, context)
    second = _seed_run(session_factory, context)

    report = _run(session_factory, context, after_id=first["run_id"])
    assert report["runs_scanned"] == 1
    assert report["runs_processed"] == 1
    assert report["next_cursor"] == second["run_id"]
    assert report["status_counts"] == {"resolved": 1}


def test_batch_size_processes_multiple_brands(session_factory):
    context = _seed_project(session_factory)
    _seed_run(session_factory, context, observations=2)

    report = _run(session_factory, context, batch_size=1, apply=True)
    assert report["phrases_processed"] == 2
    assert report["links_written"] == 2
    with session_factory() as db:
        assert (
            len(db.execute(select(BrandSentimentPhraseCitation)).scalars().all())
            == 2
        )


def test_execution_fenced_marks_retryable_and_rolls_back(
    session_factory, monkeypatch
):
    context = _seed_project(session_factory)
    _seed_run(session_factory, context)

    def _fenced(*args, **kwargs):
        raise AnalysisExecutionFenced("superseded")

    monkeypatch.setattr(backfill, "rebuild_brand_phrase_sources", _fenced)
    report = _run(session_factory, context, apply=True)
    assert report["retryable"] is True
    assert report["stop_reason"] == "execution_fenced"
    assert report["runs_processed"] == 0
    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


@pytest.mark.parametrize("batch_size", [0, 1001])
def test_batch_size_bounds(session_factory, batch_size):
    context = _seed_project(session_factory)
    with pytest.raises(ValueError):
        _run(session_factory, context, batch_size=batch_size)
