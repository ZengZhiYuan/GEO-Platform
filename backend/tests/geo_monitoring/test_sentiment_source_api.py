"""评价词来源读取 API 契约：范围复用、去重统计、覆盖率与开关。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event as sa_event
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
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.brand_sentiment import (
    CURRENT_SENTIMENT_ANALYSIS_VERSION,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)
from tests.geo_monitoring.observation_factories import init_segment_ids

_DAY = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
_PREFIX = "/api/geo-monitoring/brand-sentiment/phrases"
# 无 run_id/时间边界时接口使用 latest snapshot（仅最新 Run）；跨 Run 聚合
# 用例显式给出覆盖两者的时间范围，复用既有 ObservationScope 语义。
_RANGE = {
    "start_at": "2026-10-01T00:00:00Z",
    "end_at": "2026-10-03T00:00:00Z",
}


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


def _resolution_metadata(status: str) -> dict:
    matched = status in {"resolved", "partial"}
    return {
        "status": status,
        "resolver_version": "evidence_marker_v1",
        "generation": 1,
        "evidence_hash": "e" * 64,
        "answer_text_hash": "a" * 64,
        "citation_set_hash": "c" * 64,
        "matched_count": 1 if matched else 0,
        "matched_numbers": [3] if matched else [],
        "issues": (
            []
            if status == "resolved"
            else [
                {
                    "marker_no": None,
                    "marker_kind": "citation",
                    "reason": status,
                }
            ]
        ),
    }


def _seed_project(session_factory, *, tenant_id: int | None = 100) -> dict:
    with session_factory() as db:
        project = MonitorProject(
            project_name=f"source-api-{next_segment_id()}",
            status="active",
            timezone="UTC",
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
            set_name="来源接口问题集",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        for code, name in (("qwen", "通义"), ("doubao", "豆包")):
            existing = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=code,
                        platform_name=name,
                        adapter_type="mock",
                        enabled=True,
                    )
                )
        db.commit()
        return {
            "project_id": project.id,
            "target_brand_id": target.id,
            "prompt_set_id": prompt_set.id,
        }


def _seed_case(
    session_factory,
    context: dict,
    *,
    platform_code: str = "qwen",
    phrase: str = "很好",
    sentiment: str = "positive",
    evidence: str = "很好[citation:3]",
    answer_text: str | None = None,
    url: str = "https://example.com/a",
    citation_no: int = 3,
    collected_at: datetime = _DAY,
    prompt_type: str | None = None,
    resolution_status: str | None = "resolved",
    with_link: bool = True,
    extra_phrases: tuple[dict, ...] = (),
) -> dict:
    answer = answer_text or f"目标品牌{evidence}"
    with session_factory() as db:
        project = db.get(MonitorProject, context["project_id"])
        prompt_set = db.get(PromptSet, context["prompt_set_id"])
        run = MonitorRun(
            run_no=f"RUN-API-{next_segment_id()}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="molizhishu",
            platform_codes=[platform_code],
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=collected_at,
            finished_at=collected_at,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"api-{next_segment_id()}",
            prompt_text="目标品牌怎么样？",
            prompt_type=prompt_type,
            contains_brand=True,
            enabled=True,
        )
        db.add(prompt)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(
            scope for scope in scopes if scope.brand_role == "target"
        )
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=answer,
            normalized_text=answer,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=collected_at,
        )
        db.add(observation)
        db.flush()
        observation_brand = ObservationBrand(
            id=next_segment_id(),
            observation_id=observation.id,
            run_brand_scope_id=target_scope.id,
            is_mentioned=True,
            mention_count=1,
            sentiment_label=sentiment,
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
        key = build_citation_url_match_key(url)
        citation = ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=citation_no,
            provider_index=citation_no,
            citation_no_source="provider_index",
            title="来源标题",
            url=url,
            domain="example.com",
            normalized_url=key.normalized_url,
            normalized_domain="example.com",
            url_match_version=key.version,
            url_match_hash=key.sha256,
            is_citation=True,
        )
        db.add(citation)
        db.flush()

        phrase_specs = (
            {
                "sentiment": sentiment,
                "phrase": phrase,
                "evidence": evidence,
                "resolution_status": resolution_status,
                "with_link": with_link,
            },
            *extra_phrases,
        )
        phrase_ids: list[int] = []
        for spec in phrase_specs:
            status = spec.get("resolution_status")
            phrase_row = BrandSentimentPhrase(
                id=next_segment_id(),
                observation_brand_id=observation_brand.id,
                sentiment=spec["sentiment"],
                raw_phrase=spec["phrase"],
                normalized_phrase=spec["phrase"],
                evidence_text=spec["evidence"],
                citation_resolution_json=(
                    _resolution_metadata(status) if status else None
                ),
                extraction_model_provider="molizhishu",
                extraction_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
            )
            db.add(phrase_row)
            db.flush()
            phrase_ids.append(phrase_row.id)
            if spec.get("with_link"):
                db.add(
                    BrandSentimentPhraseCitation(
                        id=next_segment_id(),
                        tenant_id=project.tenant_id,
                        project_id=project.id,
                        phrase_id=phrase_row.id,
                        citation_id=citation.id,
                        observation_id=observation.id,
                        match_method="evidence_marker",
                        marker_no=3,
                        marker_kind="citation",
                        evidence_hash="e" * 64,
                        answer_text_hash="a" * 64,
                        marker_occurrences_json=[
                            {"field": "evidence_text", "start": 2, "end": 14}
                        ],
                        resolver_version="evidence_marker_v1",
                        generation=1,
                        created_at=collected_at,
                    )
                )
        db.commit()
        return {
            "run_id": run.id,
            "observation_id": observation.id,
            "observation_brand_id": observation_brand.id,
            "citation_id": citation.id,
            "phrase_ids": phrase_ids,
        }


def _phrase_values(phrase: str | list[str]) -> list[str]:
    return [phrase] if isinstance(phrase, str) else list(phrase)


def _sources(
    client, project_id: int, phrase: str | list[str] = "很好", **params
):
    query = {
        "project_id": project_id,
        "normalized_phrase": _phrase_values(phrase),
        **params,
    }
    return client.get(f"{_PREFIX}/sources", params=query)


def _summary(
    client, project_id: int, phrase: str | list[str] = "很好", **params
):
    query = {
        "project_id": project_id,
        "normalized_phrase": _phrase_values(phrase),
        **params,
    }
    return client.get(f"{_PREFIX}/sources/summary", params=query)


def _answers(
    client, project_id: int, phrase: str | list[str] = "很好", **params
):
    query = {
        "project_id": project_id,
        "normalized_phrase": _phrase_values(phrase),
        **params,
    }
    return client.get(f"{_PREFIX}/answers", params=query)


def test_sources_share_existing_sentiment_scope(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        platform_code="qwen",
        sentiment="positive",
        url="https://example.com/a",
    )
    _seed_case(
        session_factory,
        context,
        platform_code="doubao",
        sentiment="negative",
        url="https://example.com/b",
    )

    positive = _sources(
        client, context["project_id"], sentiment="positive", **_RANGE
    )
    assert positive.json()["code"] == 0
    positive_items = positive.json()["data"]["items"]
    assert [item["normalized_url"] for item in positive_items] == [
        "https://example.com/a"
    ]

    everything = _sources(client, context["project_id"], **_RANGE)
    assert {
        item["normalized_url"] for item in everything.json()["data"]["items"]
    } == {"https://example.com/a", "https://example.com/b"}

    qwen_only = _sources(
        client, context["project_id"], platform_codes="qwen", **_RANGE
    )
    assert {
        item["normalized_url"] for item in qwen_only.json()["data"]["items"]
    } == {"https://example.com/a"}

    # 兼容前缀行为一致
    legacy = client.get(
        "/api/v1/geo-monitoring/brand-sentiment/phrases/sources",
        params={
            "project_id": context["project_id"],
            "normalized_phrase": ["很好"],
            "sentiment": "positive",
            **_RANGE,
        },
    )
    assert legacy.json()["code"] == 0
    assert legacy.json()["data"]["items"] == positive_items


def test_same_url_in_two_answers_counts_one_source(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        platform_code="qwen",
        url="https://example.com/shared",
        collected_at=_DAY,
    )
    _seed_case(
        session_factory,
        context,
        platform_code="doubao",
        url="https://example.com/shared",
        collected_at=_DAY + timedelta(hours=1),
    )

    data = _sources(client, context["project_id"], **_RANGE).json()["data"]
    assert data["total"] == 1
    item = data["items"][0]
    assert item["answer_count"] == 2
    assert item["phrase_count"] == 2
    assert item["normalized_url"] == "https://example.com/shared"

    summary = _summary(client, context["project_id"], **_RANGE).json()["data"]
    assert summary["phrase_count"] == 2
    assert summary["source_phrase_count"] == 2
    assert summary["source_article_count"] == 1
    assert summary["answer_count"] == 2
    assert summary["coverage_rate"] == "1.000000"


def test_same_url_two_phrases_counts_phrase_per_phrase(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        phrase="很好",
        evidence="很好[citation:3]",
        extra_phrases=(
            {
                "sentiment": "positive",
                "phrase": "推荐",
                "evidence": "推荐[citation:3]",
                "resolution_status": "resolved",
                "with_link": True,
            },
        ),
    )

    data = _sources(client, context["project_id"], phrase="很好").json()["data"]
    assert data["items"][0]["phrase_count"] == 1
    assert data["items"][0]["answer_count"] == 1

    other = _sources(client, context["project_id"], phrase="推荐").json()["data"]
    assert other["items"][0]["phrase_count"] == 1
    assert other["items"][0]["answer_count"] == 1


def test_multiple_phrases_query_combines_answers(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        phrase="很好",
        extra_phrases=(
            {
                "sentiment": "positive",
                "phrase": "推荐",
                "evidence": "推荐[citation:3]",
                "resolution_status": "resolved",
                "with_link": True,
            },
        ),
    )

    data = _answers(
        client, context["project_id"], phrase=["很好", "推荐"]
    ).json()["data"]
    assert data["total"] == 2
    assert {
        item["normalized_phrase"] for item in data["items"]
    } == {"很好", "推荐"}

    single = _answers(client, context["project_id"], phrase="很好").json()["data"]
    assert single["total"] == 1
    assert single["items"][0]["normalized_phrase"] == "很好"


def test_multiple_phrases_query_aggregates_sources_and_summary(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        phrase="很好",
        extra_phrases=(
            {
                "sentiment": "positive",
                "phrase": "推荐",
                "evidence": "推荐[citation:3]",
                "resolution_status": "resolved",
                "with_link": True,
            },
        ),
    )

    sources = _sources(
        client, context["project_id"], phrase=["很好", "推荐"]
    ).json()["data"]
    assert sources["total"] == 1
    assert sources["items"][0]["phrase_count"] == 2
    assert sources["items"][0]["answer_count"] == 1

    summary = _summary(
        client, context["project_id"], phrase=["很好", "推荐"]
    ).json()["data"]
    assert summary["phrase_count"] == 2
    assert summary["source_phrase_count"] == 2
    assert summary["source_article_count"] == 1
    assert summary["answer_count"] == 1
    assert summary["coverage_rate"] == "1.000000"


def test_multiple_phrase_parameter_is_required(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)

    for suffix in ("answers", "sources", "sources/summary"):
        response = client.get(
            f"{_PREFIX}/{suffix}",
            params={"project_id": context["project_id"]},
        )
        assert response.json()["code"] == 422, suffix


def test_empty_source_scope_has_null_coverage(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(session_factory, context)

    summary = _summary(client, context["project_id"], phrase="不存在").json()["data"]
    assert summary["phrase_count"] == 0
    assert summary["source_article_count"] == 0
    assert summary["answer_count"] == 0
    assert summary["coverage_rate"] is None

    sources = _sources(client, context["project_id"], phrase="不存在").json()["data"]
    assert sources["items"] == []
    assert sources["total"] == 0


def test_flag_off_returns_404_and_keeps_drilldown_compatible(
    client, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(session_factory, context)

    assert _sources(client, context["project_id"]).json()["code"] == 40400
    assert _summary(client, context["project_id"]).json()["code"] == 40400

    answers = _answers(client, context["project_id"])
    assert answers.json()["code"] == 0
    item = answers.json()["data"]["items"][0]
    assert "phrase_id" not in item
    assert "citation_resolution" not in item
    assert "source_citations" not in item
    assert "confidence" in item
    assert item["evidence_text"] == "很好[citation:3]"


def test_drilldown_includes_resolution_and_source_citations(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(session_factory, context)

    data = _answers(client, context["project_id"]).json()["data"]
    assert data["total"] == 1
    item = data["items"][0]
    assert item["phrase_id"]
    assert item["citation_resolution"]["status"] == "resolved"
    assert item["source_citations"] == [
        {
            "citation_id": item["source_citations"][0]["citation_id"],
            "citation_no": 3,
            "title": "来源标题",
            "url": "https://example.com/a",
            "domain": "example.com",
            "match_method": "evidence_marker",
        }
    ]
    # 旧字段保持兼容
    for key in ("run_id", "answer_id", "answer_text", "evidence_text", "sentiment"):
        assert key in item


@pytest.mark.parametrize("tenant_id", [100, None])
def test_source_scope_does_not_leak_across_projects(
    client, source_enabled, session_factory, tenant_id
):
    first = _seed_project(session_factory, tenant_id=tenant_id)
    second = _seed_project(session_factory, tenant_id=tenant_id)
    _seed_case(session_factory, first, url="https://example.com/first")
    _seed_case(session_factory, second, url="https://example.com/second")

    first_items = _sources(client, first["project_id"]).json()["data"]["items"]
    assert [item["normalized_url"] for item in first_items] == [
        "https://example.com/first"
    ]
    second_items = _sources(client, second["project_id"]).json()["data"]["items"]
    assert [item["normalized_url"] for item in second_items] == [
        "https://example.com/second"
    ]
    summary = _summary(client, first["project_id"]).json()["data"]
    assert summary["source_article_count"] == 1
    assert summary["coverage_rate"] == "1.000000"


@pytest.mark.parametrize("tenant_id", [100, None])
@pytest.mark.parametrize("suffix", ["sources", "sources/summary"])
def test_tenant_mismatch_hides_source_endpoints(
    auth_enabled_client, source_enabled, session_factory, tenant_id, suffix
):
    context = _seed_project(session_factory, tenant_id=tenant_id)

    response = auth_enabled_client.get(
        f"{_PREFIX}/{suffix}",
        params={
            "project_id": context["project_id"],
            "normalized_phrase": ["很好"],
        },
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert response.json()["code"] == 40400


def test_get_does_not_write(client, source_enabled, session_factory):
    context = _seed_project(session_factory)
    _seed_case(session_factory, context)

    with session_factory() as db:
        before_links = len(
            db.execute(select(BrandSentimentPhraseCitation)).scalars().all()
        )
        before_metadata = [
            row.citation_resolution_json
            for row in db.execute(select(BrandSentimentPhrase)).scalars()
        ]
        before_citations = len(
            db.execute(select(ObservationCitation)).scalars().all()
        )

    _sources(client, context["project_id"])
    _summary(client, context["project_id"])
    _answers(client, context["project_id"])

    with session_factory() as db:
        assert (
            len(db.execute(select(BrandSentimentPhraseCitation)).scalars().all())
            == before_links
        )
        assert [
            row.citation_resolution_json
            for row in db.execute(select(BrandSentimentPhrase)).scalars()
        ] == before_metadata
        assert (
            len(db.execute(select(ObservationCitation)).scalars().all())
            == before_citations
        )


def test_summary_mixed_statuses_and_coverage(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        phrase="很好",
        sentiment="positive",
        resolution_status="resolved",
        with_link=True,
        extra_phrases=(
            {
                "sentiment": "negative",
                "phrase": "很好",
                "evidence": "很好[citation:3]",
                "resolution_status": "failed",
                "with_link": False,
            },
            {
                "sentiment": "neutral",
                "phrase": "很好",
                "evidence": "很好[citation:3]",
                "resolution_status": None,
                "with_link": False,
            },
        ),
    )

    summary = _summary(client, context["project_id"]).json()["data"]
    assert summary["phrase_count"] == 3
    assert summary["resolved_phrase_count"] == 1
    assert summary["failed_phrase_count"] == 1
    assert summary["not_processed_phrase_count"] == 1
    assert summary["source_phrase_count"] == 1
    assert summary["source_article_count"] == 1
    assert summary["answer_count"] == 1
    assert summary["coverage_rate"] == "0.333333"


def test_sources_order_by_answer_count_then_url(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_case(
        session_factory,
        context,
        platform_code="qwen",
        url="https://example.com/zzz",
    )
    _seed_case(
        session_factory,
        context,
        platform_code="doubao",
        url="https://example.com/zzz",
    )
    _seed_case(
        session_factory,
        context,
        platform_code="qwen",
        url="https://example.com/aaa",
    )

    items = _sources(client, context["project_id"], **_RANGE).json()["data"][
        "items"
    ]
    assert [item["normalized_url"] for item in items] == [
        "https://example.com/zzz",
        "https://example.com/aaa",
    ]
    assert [item["answer_count"] for item in items] == [2, 1]


def test_source_citation_query_count_does_not_grow_with_page_size(
    client, source_enabled, session_factory
):
    context = _seed_project(session_factory)
    _seed_many_observations(session_factory, context, count=100)

    def _count(fn) -> int:
        with session_factory() as db:
            engine = db.get_bind()
        counter = {"count": 0}

        def _before(*args, **kwargs):
            statement = str(args[2]).lstrip().lower()
            if statement.startswith(("select", "with")):
                counter["count"] += 1

        sa_event.listen(engine, "before_cursor_execute", _before)
        try:
            fn()
        finally:
            sa_event.remove(engine, "before_cursor_execute", _before)
        return counter["count"]

    small = _count(
        lambda: _answers(client, context["project_id"], page_size=20)
    )
    large = _count(
        lambda: _answers(client, context["project_id"], page_size=100)
    )
    assert large <= small + 1


def _seed_many_observations(session_factory, context: dict, *, count: int) -> None:
    """一个 Run 内 count 条 Observation，供分页 SELECT 上界测试。"""
    with session_factory() as db:
        project = db.get(MonitorProject, context["project_id"])
        prompt_set = db.get(PromptSet, context["prompt_set_id"])
        run = MonitorRun(
            run_no=f"RUN-API-BULK-{next_segment_id()}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="molizhishu",
            platform_codes=["qwen"],
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=_DAY,
            finished_at=_DAY,
            total_tasks=count,
            expected_query_count=count,
            succeeded_tasks=count,
            valid_answer_count=count,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(
            scope for scope in scopes if scope.brand_role == "target"
        )
        key = build_citation_url_match_key("https://example.com/bulk")
        for index in range(count):
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"bulk-{run.id}-{index}",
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
                raw_text="目标品牌很好[citation:3]",
                normalized_text="目标品牌很好[citation:3]",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=_DAY,
            )
            db.add(observation)
            db.flush()
            brand = ObservationBrand(
                id=next_segment_id(),
                observation_id=observation.id,
                run_brand_scope_id=target_scope.id,
                is_mentioned=True,
                mention_count=1,
            )
            db.add(brand)
            db.flush()
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    observation_brand_id=brand.id,
                    analyzer_code="sentiment",
                    status="success",
                    analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
                )
            )
            citation = ObservationCitation(
                id=next_segment_id(),
                observation_id=observation.id,
                citation_no=3,
                provider_index=3,
                citation_no_source="provider_index",
                title="批量来源",
                url="https://example.com/bulk",
                normalized_url=key.normalized_url,
                normalized_domain="example.com",
                url_match_version=key.version,
                url_match_hash=key.sha256,
                is_citation=True,
            )
            db.add(citation)
            db.flush()
            phrase = BrandSentimentPhrase(
                id=next_segment_id(),
                observation_brand_id=brand.id,
                sentiment="positive",
                raw_phrase="很好",
                normalized_phrase="很好",
                evidence_text="很好[citation:3]",
                citation_resolution_json=_resolution_metadata("resolved"),
                extraction_model_provider="molizhishu",
                extraction_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
            )
            db.add(phrase)
            db.flush()
            db.add(
                BrandSentimentPhraseCitation(
                    id=next_segment_id(),
                    tenant_id=project.tenant_id or 1,
                    project_id=project.id,
                    phrase_id=phrase.id,
                    citation_id=citation.id,
                    observation_id=observation.id,
                    match_method="evidence_marker",
                    marker_no=3,
                    marker_kind="citation",
                    evidence_hash="e" * 64,
                    answer_text_hash="a" * 64,
                    marker_occurrences_json=[
                        {"field": "evidence_text", "start": 2, "end": 14}
                    ],
                    resolver_version="evidence_marker_v1",
                    generation=1,
                    created_at=_DAY,
                )
            )
        db.commit()
