"""Domain source_type classifier service tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    InsightSummaryOutput,
    RecommendationIntent,
    RecommendationIntentOutput,
    RiskAssessmentOutput,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerCitation,
    Brand,
    DomainSourceType,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.analysis import AgentExecution, SourceStat, run_analysis
from app.geo_monitoring.agents.schemas import (
    DomainSourceTypeLLMItem,
    DomainSourceTypeLLMOutput,
)
from app.geo_monitoring.services.domain_source_types import (
    CLASSIFIER_VERSION,
    classify_run_source_types,
)


@dataclass
class _CitationSpec:
    domain: str | None
    url: str | None
    title: str = "引用标题"
    site_name: str | None = "示例站点"
    source_type: str | None = None
    deleted: bool = False


class FakeDomainClassifierLLM:
    def __init__(
        self,
        outputs: list[dict[str, str]] | None = None,
        *,
        failure: bool = False,
        domain_failure_only: bool = False,
        model: str = "fake-domain-model",
    ) -> None:
        self.outputs = outputs or []
        self.failure = failure
        self.domain_failure_only = domain_failure_only
        self.model = model
        self.calls: list[AgentLLMRequest] = []

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        domain_request = request.template_key == "classify_domain_source_types"
        if self.failure and (not self.domain_failure_only or domain_request):
            return AgentLLMFailure(
                error_code="timeout",
                error_message="domain classifier timeout",
                prompt_version="1.0.0",
                input_metadata={"agent_code": request.agent_code},
                raw_text=None,
                repair_attempted=False,
            )
        if request.template_key == "classify_recommendation":
            parsed = RecommendationIntentOutput(
                intent=RecommendationIntent.RECOMMEND,
                confidence=0.9,
                evidence="推荐目标品牌。",
            )
        elif request.template_key == "assess_risk":
            parsed = RiskAssessmentOutput(
                level="low",
                topics=["信源"],
                summary="整体风险可控。",
            )
        elif request.template_key == "generate_insights":
            parsed = InsightSummaryOutput(
                platform_summary="平台表现稳定。",
                key_gaps=[],
                suggestions=[],
            )
        else:
            parsed = DomainSourceTypeLLMOutput(
                items=[
                    DomainSourceTypeLLMItem(
                        domain=item["domain"],
                        source_type=item["source_type"],
                    )
                    for item in self.outputs
                ]
            )
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="1.0.0",
            input_metadata={"agent_code": request.agent_code},
            model=self.model,
            prompt_tokens=10,
            completion_tokens=5,
            raw_text="{}",
        )


def _seed_classifier_run(
    db,
    *,
    run_no: str = "RUN-DOMAIN-1",
    project_domain: str | None = "brand.example.com",
    brand_domain: str | None = None,
    citations: list[_CitationSpec] | None = None,
    soft_deleted_task: bool = False,
    soft_deleted_answer: bool = False,
) -> dict[str, Any]:
    project = MonitorProject(
        project_name=f"域名分类测试-{run_no}",
        status="active",
        official_domain=project_domain,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        official_domain=brand_domain,
        status="active",
    )
    db.add(brand)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="分类集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
    db.flush()
    platform = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == "qwen")
    ).scalar_one_or_none()
    if platform is None:
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义千问",
                model_name="qwen-test",
                enabled=True,
            )
        )
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    now = datetime.now(timezone.utc)
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key=f"domain-{run.id}",
        status="success",
        completed_at=now,
        finished_at=now,
        is_deleted=soft_deleted_task,
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code="qwen",
        prompt_id=prompt.id,
        raw_text="推荐目标品牌。",
        normalized_text="推荐目标品牌。",
        model_name="qwen-test",
        collected_at=now,
        is_deleted=soft_deleted_answer,
    )
    db.add(answer)
    db.flush()
    for index, spec in enumerate(citations or [], start=1):
        db.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=index,
                title=spec.title,
                url=spec.url,
                domain=spec.domain,
                source_type=spec.source_type,
                site_name=spec.site_name,
                is_deleted=spec.deleted,
            )
        )
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "answer_id": answer.id}


def _source_types_by_domain(db, run_id: int) -> dict[str | None, str | None]:
    rows = (
        db.query(AnswerCitation)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .filter(QueryTask.run_id == run_id)
        .order_by(AnswerCitation.citation_no)
        .all()
    )
    return {row.domain: row.source_type for row in rows}


def test_run_dedupes_domains_and_uses_single_llm_batch(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("Example.COM.", "https://example.com/a", title="标题1"),
                _CitationSpec("www.example.com", "https://www.example.com/b", title="标题2"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.unique_domain_count == 1
    assert summary.llm_call_count == 1
    assert len(llm.calls) == 1
    with session_factory() as db:
        assert set(_source_types_by_domain(db, seeded["run_id"]).values()) == {
            "news_media"
        }
        cache = db.execute(select(DomainSourceType)).scalar_one()
        assert cache.domain == "example.com"
        assert cache.source_type == "news_media"


def test_cache_hit_skips_llm_and_backfills_current_run(session_factory):
    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="cached.example.com",
                source_type="news_media",
                classification_source="llm",
                classifier_version=CLASSIFIER_VERSION,
                model_name="old-model",
                classified_at=datetime.now(timezone.utc),
            )
        )
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("cached.example.com", "https://cached.example.com/a")
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "cached.example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.cache_hit_count == 1
    assert llm.calls == []
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["cached.example.com"] == "news_media"


def test_rule_hit_skips_llm_for_known_and_official_domains(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            project_domain="brand.example.com",
            citations=[
                _CitationSpec("brand.example.com", "https://brand.example.com/a"),
                _CitationSpec("tieba.baidu.com", "https://tieba.baidu.com/p/1"),
                _CitationSpec("bilibili.com", "https://bilibili.com/video"),
                _CitationSpec("baike.baidu.com", "https://baike.baidu.com/item/a"),
            ],
        )
    llm = FakeDomainClassifierLLM()

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.rule_hit_count == 4
    assert llm.calls == []
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["brand.example.com"] == "enterprise_official"
        assert values["tieba.baidu.com"] == "content_social"
        assert values["bilibili.com"] == "content_social"
        assert values["baike.baidu.com"] == "encyclopedia_qa"


def test_mixed_cache_rule_llm_and_invalid_domains(session_factory):
    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="cached.example.com",
                source_type="news_media",
                classification_source="manual",
                classifier_version=CLASSIFIER_VERSION,
                classified_at=datetime.now(timezone.utc),
            )
        )
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("cached.example.com", "https://cached.example.com/a"),
                _CitationSpec("jd.com", "https://jd.com/a"),
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a"),
                _CitationSpec(None, "not a url"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "unknown.example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.cache_hit_count == 1
    assert summary.rule_hit_count == 1
    assert summary.llm_classified_count == 1
    assert summary.degraded_count == 0
    assert llm.calls
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["cached.example.com"] == "news_media"
        assert values["jd.com"] == "local_life"
        assert values["unknown.example.com"] == "news_media"
        assert values[None] is None


def test_llm_batches_when_domain_limit_exceeded(session_factory):
    citations = [
        _CitationSpec(f"unknown-{index}.example.com", f"https://unknown-{index}.example.com/a")
        for index in range(5)
    ]
    with session_factory() as db:
        seeded = _seed_classifier_run(db, citations=citations)
    llm = FakeDomainClassifierLLM(
        [
            {
                "domain": f"unknown-{index}.example.com",
                "source_type": "news_media",
            }
            for index in range(5)
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(
            db,
            seeded["run_id"],
            llm_client=llm,
            max_batch_domains=2,
        )

    assert summary.llm_call_count == 3
    assert len(llm.calls) == 3


@pytest.mark.parametrize(
    "outputs",
    [
        [{"domain": "unknown.example.com", "source_type": "bad_type"}],
        [
            {"domain": "unknown.example.com", "source_type": "news_media"},
            {"domain": "unknown.example.com", "source_type": "news_media"},
        ],
        [{"domain": "extra.example.com", "source_type": "news_media"}],
        [],
    ],
)
def test_invalid_duplicate_extra_or_missing_llm_items_degrade_without_cache(
    session_factory, outputs
):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )
    llm = FakeDomainClassifierLLM(outputs)

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["unknown.example.com"] == "other"
        assert db.execute(select(DomainSourceType)).scalars().all() == []


def test_partial_valid_llm_output_is_saved_and_invalid_item_degrades(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("valid.example.com", "https://valid.example.com/a"),
                _CitationSpec("missing.example.com", "https://missing.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "valid.example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.llm_classified_count == 1
    assert summary.degraded_count == 1
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["valid.example.com"] == "news_media"
        assert values["missing.example.com"] == "other"
        cached_domains = {
            row.domain for row in db.execute(select(DomainSourceType)).scalars()
        }
        assert cached_domains == {"valid.example.com"}


def test_technical_failure_other_is_not_cached_but_model_other_is_cached(session_factory):
    with session_factory() as db:
        failed_seed = _seed_classifier_run(
            db,
            run_no="RUN-DOMAIN-FAIL",
            citations=[
                _CitationSpec("failed.example.com", "https://failed.example.com/a")
            ],
        )
    with session_factory() as db:
        failed = classify_run_source_types(
            db,
            failed_seed["run_id"],
            llm_client=FakeDomainClassifierLLM(failure=True),
        )
    assert failed.degraded_count == 1

    with session_factory() as db:
        other_seed = _seed_classifier_run(
            db,
            run_no="RUN-DOMAIN-OTHER",
            citations=[
                _CitationSpec("other.example.com", "https://other.example.com/a")
            ],
        )
    with session_factory() as db:
        ok = classify_run_source_types(
            db,
            other_seed["run_id"],
            llm_client=FakeDomainClassifierLLM(
                [{"domain": "other.example.com", "source_type": "other"}]
            ),
        )
    assert ok.degraded_count == 0

    with session_factory() as db:
        cached = {row.domain: row.source_type for row in db.execute(select(DomainSourceType)).scalars()}
        assert "failed.example.com" not in cached
        assert cached["other.example.com"] == "other"


def test_technical_failure_other_is_retried_not_cached_as_provider(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("retry.example.com", "https://retry.example.com/a")],
        )

    with session_factory() as db:
        failed = classify_run_source_types(
            db,
            seeded["run_id"],
            llm_client=FakeDomainClassifierLLM(failure=True),
        )
    assert failed.degraded_count == 1

    retry_llm = FakeDomainClassifierLLM(
        [{"domain": "retry.example.com", "source_type": "news_media"}]
    )
    with session_factory() as db:
        retried = classify_run_source_types(
            db,
            seeded["run_id"],
            llm_client=retry_llm,
        )

    assert retried.provider_hit_count == 0
    assert retried.llm_call_count == 1
    assert len(retry_llm.calls) == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["retry.example.com"] == "news_media"
        row = db.execute(select(DomainSourceType)).scalar_one()
        assert row.domain == "retry.example.com"
        assert row.source_type == "news_media"
        assert row.classification_source == "llm"


def test_extra_llm_domain_invalidates_batch_even_when_inputs_are_returned(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("wanted.example.com", "https://wanted.example.com/a")],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "wanted.example.com", "source_type": "news_media"},
            {"domain": "extra.example.com", "source_type": "news_media"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["wanted.example.com"] == "other"
        assert db.execute(select(DomainSourceType)).scalars().all() == []


def test_official_domain_rule_overrides_cache_and_matches_subdomains(session_factory):
    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="news.brand.example.com",
                source_type="news_media",
                classification_source="llm",
                classifier_version=CLASSIFIER_VERSION,
                model_name="old-model",
                classified_at=datetime.now(timezone.utc),
            )
        )
        seeded = _seed_classifier_run(
            db,
            project_domain="brand.example.com",
            citations=[
                _CitationSpec(
                    "news.brand.example.com",
                    "https://news.brand.example.com/a",
                )
            ],
        )

    llm = FakeDomainClassifierLLM()
    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.rule_hit_count == 1
    assert summary.cache_hit_count == 0
    assert llm.calls == []
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["news.brand.example.com"] == "enterprise_official"
        row = db.execute(select(DomainSourceType)).scalar_one()
        assert row.source_type == "enterprise_official"
        assert row.classification_source == "rule"


def test_classifier_version_change_expires_cache(session_factory, monkeypatch):
    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="stale.example.com",
                source_type="news_media",
                classification_source="llm",
                classifier_version="old-version",
                classified_at=datetime.now(timezone.utc),
            )
        )
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("stale.example.com", "https://stale.example.com/a")],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "stale.example.com", "source_type": "news_media"}],
        model="new-model",
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.cache_hit_count == 0
    assert llm.calls
    with session_factory() as db:
        row = db.execute(select(DomainSourceType)).scalar_one()
        assert row.source_type == "news_media"
        assert row.classifier_version == CLASSIFIER_VERSION


def test_only_current_run_is_updated_and_soft_deleted_rows_are_ignored(session_factory):
    with session_factory() as db:
        old_seed = _seed_classifier_run(
            db,
            run_no="RUN-DOMAIN-OLD",
            citations=[_CitationSpec("same.example.com", "https://same.example.com/a")],
        )
        new_seed = _seed_classifier_run(
            db,
            run_no="RUN-DOMAIN-NEW",
            citations=[
                _CitationSpec("same.example.com", "https://same.example.com/a"),
                _CitationSpec("deleted.example.com", "https://deleted.example.com/a", deleted=True),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "same.example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, new_seed["run_id"], llm_client=llm)

    assert summary.unique_domain_count == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, new_seed["run_id"])["same.example.com"] == "news_media"
        assert _source_types_by_domain(db, old_seed["run_id"])["same.example.com"] is None
        assert _source_types_by_domain(db, new_seed["run_id"])["deleted.example.com"] is None


def test_repeated_execution_is_idempotent_and_no_citation_run_skips_llm(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("repeat.example.com", "https://repeat.example.com/a")],
        )
        empty = _seed_classifier_run(db, run_no="RUN-DOMAIN-EMPTY", citations=[])
    llm = FakeDomainClassifierLLM(
        [{"domain": "repeat.example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        first = classify_run_source_types(db, seeded["run_id"], llm_client=llm)
    with session_factory() as db:
        second = classify_run_source_types(db, seeded["run_id"], llm_client=llm)
    with session_factory() as db:
        skipped = classify_run_source_types(db, empty["run_id"], llm_client=llm)

    assert first.llm_call_count == 1
    assert second.cache_hit_count == 1
    assert skipped.unique_domain_count == 0
    assert len(llm.calls) == 1
    with session_factory() as db:
        assert len(db.execute(select(DomainSourceType)).scalars().all()) == 1


def test_run_analysis_classifies_before_source_stats_and_records_degradation(
    session_factory,
):
    llm = FakeDomainClassifierLLM(failure=True)
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "partial_success"
    with session_factory() as db:
        citation = db.execute(select(AnswerCitation)).scalar_one()
        stat = db.execute(select(SourceStat)).scalar_one()
        execution = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "source_domain_classifier",
            )
        ).scalar_one()
        assert citation.source_type == "other"
        assert stat.source_type == "other"
        assert execution.status == "failed"
        assert execution.output_json["degraded_count"] == 1


def test_run_analysis_uses_classified_types_in_source_analysis_api(
    client, session_factory, monkeypatch
):
    llm = FakeDomainClassifierLLM(
        [{"domain": "unknown.example.com", "source_type": "news_media"}]
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis.resolve_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.resolve_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.create_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )

    # Direct service call avoids patching the async actor while still exercising
    # the same run_analysis integration used by the API worker.
    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)
    assert result["analysis_status"] == "completed"

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={"source_type": "news_media"},
    )
    data = response.json()["data"]
    assert data["kpi"]["citation_count"] == 1
    assert data["type_distribution"][0]["source_type"] == "news_media"
    assert data["sites"]["items"][0]["source_type"] == "news_media"


def test_source_only_classifier_degradation_keeps_partial_success(session_factory):
    """仅信源分类器失败、后续推荐/洞察 LLM 成功时，Run 仍应为 partial_success。

    回归 classify_answers 曾用空 platform_failures 覆盖 load_run_data 写入的
    source_domain_classifier 降级，导致仅信源分类失败时误判 completed。
    """
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )
    llm = FakeDomainClassifierLLM(domain_failure_only=True)

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "partial_success"
    with session_factory() as db:
        citation = db.execute(select(AnswerCitation)).scalar_one()
        assert citation.source_type == "other"
        execution = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "source_domain_classifier",
            )
        ).scalar_one()
        assert execution.status == "failed"
