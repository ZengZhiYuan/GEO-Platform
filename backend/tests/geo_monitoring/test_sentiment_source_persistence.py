"""评价词引用关联发布、双向失效与重算保护（SQLite 契约）。"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    BrandSentimentPhrase,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.repositories.brand_facts import BrandFactInput
from app.geo_monitoring.services import sentiment_sources
from app.geo_monitoring.services.analysis_guard import AnalysisExecutionFenced
from app.geo_monitoring.services.brand_sentiment import (
    CURRENT_SENTIMENT_ANALYSIS_VERSION,
    persist_observation_brand_sentiment_failure,
    persist_observation_brand_sentiment_success,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.fact_normalization import (
    ClassifiedCitation,
    normalize_observation_citations,
)
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)
from tests.geo_monitoring.observation_factories import init_segment_ids

_DAY = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _segment_ids(session_factory):
    init_segment_ids(session_factory)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    shutdown_id_generator()


@pytest.fixture
def source_enabled(monkeypatch):
    monkeypatch.setenv("SENTIMENT_SOURCE_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _citation_row(*, citation_id: int, citation_no: int, url: str, provider_index=None, source="provider_index", is_citation=True):
    key = build_citation_url_match_key(url)
    return ObservationCitation(
        id=citation_id,
        observation_id=0,  # 由调用方覆盖
        citation_no=citation_no,
        provider_index=citation_no if provider_index is None else provider_index,
        citation_no_source=source,
        title=f"来源{citation_no}",
        url=url,
        domain="example.com",
        normalized_url=key.normalized_url,
        normalized_domain="example.com",
        url_match_version=key.version,
        url_match_hash=key.sha256,
        source_type="news_media",
        classifier_version=1,
        is_citation=is_citation,
    )


def _seed_source_context(
    session_factory,
    *,
    token: str = "tok-1",
    tenant_id: int | None = 100,
    answer_text: str = "目标品牌很好[citation:3]",
    citations: list[dict] | None = None,
    with_phrase: bool = False,
    phrase_evidence: str = "很好[citation:3]",
    with_link: bool = False,
) -> dict:
    with session_factory() as db:
        project = MonitorProject(
            project_name=f"source-{next_segment_id()}",
            status="active",
            tenant_id=tenant_id,
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品品牌",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="来源问题集",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="s1",
            prompt_text="目标品牌怎么样？",
            contains_brand=True,
            enabled=True,
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="molizhishu_qianwen_web",
                platform_name="模力指数",
                adapter_type="molizhishu",
                enabled=True,
            )
        )
        db.flush()

        run = MonitorRun(
            run_no=f"RUN-SOURCE-{next_segment_id()}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="molizhishu",
            platform_codes=["molizhishu_qianwen_web"],
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=_DAY,
            finished_at=_DAY,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
            result_json={"analysis_runtime": {"execution_token": token}},
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(scope for scope in scopes if scope.brand_role == "target")

        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_qianwen_web",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=answer_text,
            normalized_text=answer_text,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=_DAY,
        )
        db.add(observation)
        db.flush()
        observation_brand = ObservationBrand(
            id=next_segment_id(),
            observation_id=observation.id,
            run_brand_scope_id=target_scope.id,
            is_mentioned=True,
            mention_count=1,
            sentiment_label=None,
            analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
        )
        db.add(observation_brand)
        db.flush()
        db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=observation.id,
                observation_brand_id=observation_brand.id,
                analyzer_code="sentiment",
                status="success",
                analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
            )
        )

        citation_specs = citations or [
            {"citation_no": 3, "url": "https://example.com/a", "source": "provider_index"}
        ]
        citation_ids: list[int] = []
        for spec in citation_specs:
            row = _citation_row(
                citation_id=next_segment_id(),
                citation_no=spec["citation_no"],
                url=spec["url"],
                provider_index=spec.get("provider_index"),
                source=spec.get("source", "provider_index"),
                is_citation=spec.get("is_citation", True),
            )
            row.observation_id = observation.id
            db.add(row)
            citation_ids.append(row.id)

        phrase_id = None
        if with_phrase:
            phrase = BrandSentimentPhrase(
                id=next_segment_id(),
                observation_brand_id=observation_brand.id,
                sentiment="positive",
                raw_phrase="很好",
                normalized_phrase="很好",
                evidence_text=phrase_evidence,
                confidence=Decimal("0.9000"),
                extraction_model_provider="molizhishu",
                extraction_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
            )
            db.add(phrase)
            db.flush()
            phrase_id = phrase.id
            if with_link:
                db.add(
                    BrandSentimentPhraseCitation(
                        id=next_segment_id(),
                        tenant_id=tenant_id or 1,
                        project_id=project.id,
                        phrase_id=phrase.id,
                        citation_id=citation_ids[0],
                        observation_id=observation.id,
                        match_method="evidence_marker",
                        marker_no=3,
                        marker_kind="citation",
                        evidence_hash="e" * 64,
                        answer_text_hash="a" * 64,
                        marker_occurrences_json=[
                            {"field": "evidence_text", "start": 0, "end": 12}
                        ],
                        resolver_version="evidence_marker_v1",
                        generation=1,
                        created_at=_DAY,
                    )
                )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "target_brand_id": target.id,
            "target_scope_id": target_scope.id,
            "observation_id": observation.id,
            "observation_brand_id": observation_brand.id,
            "citation_ids": citation_ids,
            "phrase_id": phrase_id,
        }


def _phrase_payload() -> dict:
    return {
        "sentiment": "positive",
        "raw_phrase": "很好",
        "normalized_phrase": "很好",
        "evidence_text": "很好[citation:3]",
        "confidence": Decimal("0.9000"),
    }


def _persist_success(db, seeded, *, token="tok-1", payloads=None):
    brand = db.get(ObservationBrand, seeded["observation_brand_id"])
    existing_state = db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_id == seeded["observation_id"],
            ObservationAnalysisState.analyzer_code == "sentiment",
            ObservationAnalysisState.observation_brand_id
            == seeded["observation_brand_id"],
        )
    ).scalar_one_or_none()
    return persist_observation_brand_sentiment_success(
        db,
        observation_id=seeded["observation_id"],
        observation_brand=brand,
        phrase_payloads=payloads if payloads is not None else [_phrase_payload()],
        model_provider="molizhishu",
        model_name=None,
        analysis_state=existing_state,
        execution_token=token,
    )


def test_success_persist_builds_confirmed_link_and_resolution(
    source_enabled, session_factory
):
    seeded = _seed_source_context(session_factory)
    with session_factory() as db:
        label = _persist_success(db, seeded)
        db.commit()
        assert label == "positive"

    with session_factory() as db:
        phrase = db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.observation_brand_id
                == seeded["observation_brand_id"]
            )
        ).scalar_one()
        metadata = phrase.citation_resolution_json
        assert metadata["status"] == "resolved", metadata
        assert metadata["matched_numbers"] == [3]
        assert metadata["generation"] == 1
        assert "https://" not in str(metadata)

        link = db.execute(
            select(BrandSentimentPhraseCitation).where(
                BrandSentimentPhraseCitation.phrase_id == phrase.id
            )
        ).scalar_one()
        assert link.citation_id == seeded["citation_ids"][0]
        assert link.tenant_id == 100
        assert link.project_id == seeded["project_id"]
        assert link.observation_id == seeded["observation_id"]
        assert link.match_method == "evidence_marker"
        assert link.marker_no == 3
        assert link.marker_kind == "citation"
        assert link.generation == 1
        assert link.marker_occurrences_json[0]["start"] == 2
        assert (
            "很好[citation:3]"[
                link.marker_occurrences_json[0]["start"] : link.marker_occurrences_json[0]["end"]
            ]
            == "[citation:3]"
        )


def test_empty_phrases_success_clears_old_links(source_enabled, session_factory):
    seeded = _seed_source_context(
        session_factory, with_phrase=True, with_link=True
    )
    with session_factory() as db:
        _persist_success(db, seeded, payloads=[])
        db.commit()

    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_failure_path_clears_phrases_and_links(source_enabled, session_factory):
    seeded = _seed_source_context(
        session_factory, with_phrase=True, with_link=True
    )
    with session_factory() as db:
        brand = db.get(ObservationBrand, seeded["observation_brand_id"])
        existing_state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id
                == seeded["observation_id"],
                ObservationAnalysisState.analyzer_code == "sentiment",
                ObservationAnalysisState.observation_brand_id
                == seeded["observation_brand_id"],
            )
        ).scalar_one_or_none()
        persist_observation_brand_sentiment_failure(
            db,
            observation_id=seeded["observation_id"],
            observation_brand=brand,
            error_code="provider_unavailable",
            error_message="unavailable",
            analysis_state=existing_state,
        )
        db.commit()

    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []
        brand = db.get(ObservationBrand, seeded["observation_brand_id"])
        assert brand.sentiment_label is None


def test_citation_replacement_invalidates_links_and_resolution(
    source_enabled, session_factory
):
    seeded = _seed_source_context(session_factory)
    with session_factory() as db:
        _persist_success(db, seeded)
        db.commit()

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        new_key = build_citation_url_match_key("https://example.com/new")
        normalize_observation_citations(
            db,
            observation,
            [
                ClassifiedCitation(
                    citation_no=3,
                    provider_index=3,
                    citation_no_source="provider_index",
                    title="新引用",
                    url="https://example.com/new",
                    normalized_url=new_key.normalized_url,
                    normalized_domain="example.com",
                    source_type="news_media",
                    is_citation=True,
                )
            ],
            classifier_version=1,
        )
        db.commit()

    with session_factory() as db:
        phrase = db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.observation_brand_id
                == seeded["observation_brand_id"]
            )
        ).scalar_one()
        # 评价词事实保留，但解析元数据失效，等待下一次保存路径重建。
        assert phrase.citation_resolution_json is None
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []
        brand = db.get(ObservationBrand, seeded["observation_brand_id"])
        assert brand.sentiment_label == "positive"


def test_brand_fact_replacement_clears_phrases_and_links(
    source_enabled, session_factory
):
    seeded = _seed_source_context(session_factory)
    with session_factory() as db:
        _persist_success(db, seeded)
        db.commit()

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        old_brand_ids = {
            row.id
            for row in db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == observation.id
                )
            ).scalars()
        }
        brand_facts_repo.replace_brand_facts(
            db,
            observation,
            [
                BrandFactInput(
                    run_brand_scope_id=seeded["target_scope_id"],
                    is_mentioned=True,
                    mention_count=2,
                )
            ],
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.commit()

    with session_factory() as db:
        current_brand_ids = {
            row.id
            for row in db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == seeded["observation_id"]
                )
            ).scalars()
        }
        assert current_brand_ids
        assert current_brand_ids.isdisjoint(old_brand_ids)
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_resolution_internal_error_is_isolated_as_failed(
    source_enabled, session_factory, monkeypatch
):
    def _boom(**kwargs):
        raise RuntimeError("resolver exploded with https://secret.example.com")

    monkeypatch.setattr(sentiment_sources, "resolve_evidence_markers", _boom)
    seeded = _seed_source_context(session_factory)
    with session_factory() as db:
        label = _persist_success(db, seeded)
        db.commit()
        assert label == "positive"

    with session_factory() as db:
        phrase = db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.observation_brand_id
                == seeded["observation_brand_id"]
            )
        ).scalar_one()
        assert phrase.citation_resolution_json["status"] == "failed"
        assert phrase.citation_resolution_json["issues"][0]["reason"] == "resolver_error"
        assert phrase.citation_resolution_json["error_class"] == "RuntimeError"
        assert "secret" not in str(phrase.citation_resolution_json)
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []
        brand = db.get(ObservationBrand, seeded["observation_brand_id"])
        assert brand.sentiment_label == "positive"


def test_fenced_resolution_cannot_write_failure_metadata(
    source_enabled, session_factory, monkeypatch
):
    def _fenced(**kwargs):
        raise AnalysisExecutionFenced("superseded")

    monkeypatch.setattr(sentiment_sources, "resolve_evidence_markers", _fenced)
    seeded = _seed_source_context(session_factory)
    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            _persist_success(db, seeded)
        db.rollback()

    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_old_execution_token_cannot_publish(source_enabled, session_factory):
    seeded = _seed_source_context(session_factory, token="tok-new")
    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            _persist_success(db, seeded, token="tok-old")
        db.rollback()

    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_missing_project_tenant_skips_with_reason(source_enabled, session_factory):
    seeded = _seed_source_context(session_factory, tenant_id=None)
    with session_factory() as db:
        _persist_success(db, seeded)
        db.commit()

    with session_factory() as db:
        phrase = db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.observation_brand_id
                == seeded["observation_brand_id"]
            )
        ).scalar_one()
        assert phrase.citation_resolution_json["status"] == "unresolved"
        assert (
            phrase.citation_resolution_json["issues"][0]["reason"]
            == "tenant_scope_missing"
        )
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []


def test_flag_off_does_not_resolve_or_write_links(session_factory):
    seeded = _seed_source_context(session_factory)
    with session_factory() as db:
        _persist_success(db, seeded)
        db.commit()

    with session_factory() as db:
        phrase = db.execute(
            select(BrandSentimentPhrase).where(
                BrandSentimentPhrase.observation_brand_id
                == seeded["observation_brand_id"]
            )
        ).scalar_one()
        assert phrase.citation_resolution_json is None
        assert db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []
