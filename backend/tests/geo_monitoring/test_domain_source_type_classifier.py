"""Domain source_type classifier service tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.geo_monitoring.agents.llm import (
    AgentLLMConfig,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
    create_agent_llm_client,
)
from app.geo_monitoring.agents.schemas import (
    BrandSentimentPhrasesLLMOutput,
)
from app.core.id_generator_runtime import next_segment_ids, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    DomainSourceType,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.analysis import AgentExecution, run_analysis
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
    is_citation: bool = True
    deleted: bool = False


@pytest.fixture(autouse=True)
def _init_segment_ids(session_factory):
    """Task 5：Observation 事实 id 依赖分段 id 生成器（测试命名空间）。"""
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    yield
    shutdown_id_generator()


def test_domain_source_type_schema_wraps_only_root_list():
    parsed = DomainSourceTypeLLMOutput.model_validate(
        [
            {"domain": "gsb.qybk.cn", "source_type": "news_media"},
        ]
    )
    assert parsed.items[0].domain == "gsb.qybk.cn"

    object_value = {"items": [{"domain": "a.example", "source_type": "other"}]}
    assert (
        DomainSourceTypeLLMOutput.model_validate(object_value).items[0].domain
        == "a.example"
    )

    with pytest.raises(ValidationError):
        DomainSourceTypeLLMOutput.model_validate([{"domain": "a.example"}])


def _domain_classifier_config() -> AgentLLMConfig:
    return AgentLLMConfig(
        base_url="https://agent-llm.test/v1",
        api_key="sk-domain-test-secret",
        model="qwen-plus",
        provider="openai_compatible",
        timeout_seconds=5.0,
    )


class RecordingTransport:
    """记录每次调用并返回固定 content 的假传输层（用于真实 AgentLLMClient）。"""

    def __init__(self, content: str) -> None:
        self._content = content
        self.calls: list[dict[str, Any]] = []

    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {
            "id": "chatcmpl-recording-1",
            "model": "qwen-plus",
            "choices": [{"message": {"content": self._content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }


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
        if request.template_key == "extract_brand_sentiment_phrases":
            parsed = BrandSentimentPhrasesLLMOutput(items=[])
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
) -> dict[str, Any]:
    """Task 5：直接种子 Observation 事实矩阵（采集期冻结，无 is_deleted 语义）。"""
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
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()
    now = datetime.now(timezone.utc)
    observation = Observation(
        id=next_segment_ids(1)[0],
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        status="success",
        is_valid=True,
        contains_brand=False,
        raw_text="推荐目标品牌。",
        normalized_text="推荐目标品牌。",
        model_name="qwen-test",
        collected_at=now,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.flush()
    for index, spec in enumerate(citations or [], start=1):
        if spec.deleted:
            # ObservationCitation 无 is_deleted：已删除引用在事实模型中被采集期冻结为不存在
            continue
        db.add(
            ObservationCitation(
                id=next_segment_ids(1)[0],
                observation_id=observation.id,
                citation_no=index,
                title=spec.title,
                url=spec.url,
                domain=spec.domain,
                source_type=spec.source_type,
                site_name=spec.site_name,
                is_citation=spec.is_citation,
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "observation_id": observation.id,
    }


def _source_types_by_domain(db, run_id: int) -> dict[str | None, str | None]:
    rows = (
        db.query(ObservationCitation)
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .filter(Observation.run_id == run_id)
        .order_by(ObservationCitation.citation_no)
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
    assert llm.calls[0].enable_json_mode is True
    assert llm.calls[0].extra_body == {"enable_thinking": False}
    with session_factory() as db:
        assert set(_source_types_by_domain(db, seeded["run_id"]).values()) == {
            "news_media"
        }
        cache = db.execute(select(DomainSourceType)).scalar_one()
        assert cache.domain == "example.com"
        assert cache.source_type == "news_media"


def test_bare_array_llm_response_classifies_without_repair(session_factory):
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("example.com", "https://example.com/a", title="标题1"),
            ],
        )
    transport = RecordingTransport(
        '[{"domain":"example.com","source_type":"news_media"}]'
    )
    client = create_agent_llm_client(
        _domain_classifier_config(), transport=transport
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=client)

    assert summary.llm_call_count == 1
    assert len(transport.calls) == 1  # 根数组已在本地兼容，未调用 repair
    with session_factory() as db:
        assert (
            _source_types_by_domain(db, seeded["run_id"])["example.com"]
            == "news_media"
        )


def test_backfills_source_type_for_is_citation_false_references(session_factory):
    """仅 is_citation=false 的域名也应被采样并回填 source_type。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec(
                    "www.fliggy.com",
                    "https://www.fliggy.com/hotel/b",
                    title="仅参考资料",
                    is_citation=False,
                ),
            ],
        )
    llm = FakeDomainClassifierLLM()

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.unique_domain_count == 1
    assert summary.rule_hit_count == 1
    assert summary.llm_call_count == 0
    with session_factory() as db:
        rows = (
            db.query(ObservationCitation)
            .join(Observation, Observation.id == ObservationCitation.observation_id)
            .filter(Observation.run_id == seeded["run_id"])
            .all()
        )
        assert len(rows) == 1
        assert rows[0].is_citation is False
        assert rows[0].source_type == "ota_travel"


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
        [{"domain": "extra.example.com", "source_type": "news_media"}],
        [],
    ],
)
def test_invalid_extra_or_missing_llm_items_degrade_without_cache(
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


def test_extra_llm_domain_does_not_invalidate_batch(session_factory):
    """单个 extra domain 只记录诊断，不应让同批精确匹配项全部降级为 other。"""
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

    assert summary.degraded_count == 0
    assert summary.llm_classified_count == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["wanted.example.com"] == "news_media"
        cached = {
            row.domain: row.source_type
            for row in db.execute(select(DomainSourceType)).scalars()
        }
        assert cached == {"wanted.example.com": "news_media"}
        assert "extra.example.com" not in cached
    assert any(
        "extra.example.com" in batch.get("extra_domains", ())
        for batch in summary.llm_batch_diagnostics
    )


def test_llm_parent_domain_is_reconciled_to_subdomain(session_factory):
    """LLM 把子域名改写为父域名（m.toutiao.com -> toutiao.com）时应安全映射回输入子域名。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("m.toutiao.com", "https://m.toutiao.com/a")],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "toutiao.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 0
    assert summary.llm_classified_count == 1
    assert summary.repaired_or_reconciled_count == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["m.toutiao.com"] == "news_media"
        cached = {
            row.domain: row.source_type
            for row in db.execute(select(DomainSourceType)).scalars()
        }
        # 输入子域名被分类并缓存；父域名 toutiao.com 不是输入，不应单独缓存
        assert cached == {"m.toutiao.com": "news_media"}


def test_llm_parent_domain_reconcile_does_not_break_exact_matches_in_same_batch(
    session_factory,
):
    """父域名映射不得连累同批其他精确匹配项，避免整批被误判失败。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("m.toutiao.com", "https://m.toutiao.com/a"),
                _CitationSpec("acme.example.com", "https://acme.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "toutiao.com", "source_type": "news_media"},
            {"domain": "acme.example.com", "source_type": "enterprise_official"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 0
    assert summary.llm_classified_count == 2
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["m.toutiao.com"] == "news_media"
        assert values["acme.example.com"] == "enterprise_official"


def test_llm_parent_domain_reconcile_records_audit_mapping(session_factory):
    """父域名 reconcile 应在批次诊断记录 input->parent 映射，便于审计宽父域误标风险。

    覆盖单子域名（m.toutiao.com<-toutiao.com）与多子域名（a/b.example.com<-example.com），
    后者正是父域映射可能把异构子域名统一标注的残余风险点，必须可观测。
    """
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("m.toutiao.com", "https://m.toutiao.com/a"),
                _CitationSpec("a.example.com", "https://a.example.com/a"),
                _CitationSpec("b.example.com", "https://b.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "toutiao.com", "source_type": "news_media"},
            {"domain": "example.com", "source_type": "enterprise_official"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 0
    assert summary.repaired_or_reconciled_count == 3
    mappings = summary.llm_batch_diagnostics[0]["reconciled_mappings"]
    assert mappings["m.toutiao.com"] == "toutiao.com"
    assert mappings["a.example.com"] == "example.com"
    assert mappings["b.example.com"] == "example.com"


def test_public_suffix_parent_is_not_adopted(session_factory):
    """公共后缀（com.cn 等）不得作为 reconcile 锚点把不相关主体批量分类并写全局缓存。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("brand1.com.cn", "https://brand1.com.cn/a"),
                _CitationSpec("brand2.com.cn", "https://brand2.com.cn/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "com.cn", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 2
    assert summary.llm_classified_count == 0
    assert summary.repaired_or_reconciled_count == 0
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["brand1.com.cn"] == "other"
        assert values["brand2.com.cn"] == "other"
        assert db.execute(select(DomainSourceType)).scalars().all() == []
    assert any(
        "com.cn" in batch.get("extra_domains", ())
        for batch in summary.llm_batch_diagnostics
    )


def test_multi_hop_parent_is_not_mapped(session_factory):
    """仅允许一跳父域映射；多跳（deep.sub.example.com <- example.com）不得映射或缓存。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("deep.sub.example.com", "https://deep.sub.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 1
    assert summary.repaired_or_reconciled_count == 0
    with session_factory() as db:
        assert (
            _source_types_by_domain(db, seeded["run_id"])["deep.sub.example.com"]
            == "other"
        )
        assert db.execute(select(DomainSourceType)).scalars().all() == []


def test_technical_failure_batch_diagnostics_has_consistent_shape(session_factory):
    """技术失败批次诊断 dict 应与成功批次字段形状一致（含 reconciled_mappings）。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("fail.example.com", "https://fail.example.com/a")],
        )
    llm = FakeDomainClassifierLLM(failure=True)

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 1
    assert summary.llm_batch_diagnostics
    batch = summary.llm_batch_diagnostics[0]
    expected_keys = {
        "batch_index",
        "input_count",
        "accepted_count",
        "repaired_or_reconciled_count",
        "invalid_items_count",
        "missing_domains",
        "extra_domains",
        "conflict_domains",
        "reconciled_mappings",
        "technical_failure",
    }
    assert set(batch.keys()) == expected_keys
    assert batch["technical_failure"] is True
    assert batch["reconciled_mappings"] == {}
    assert batch["accepted_count"] == 0
    assert "fail.example.com" in batch["missing_domains"]


def test_llm_duplicate_same_source_type_is_deduped(session_factory):
    """同一 domain 重复返回相同 source_type 时应去重采纳，不应降级。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[_CitationSpec("dup.example.com", "https://dup.example.com/a")],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "dup.example.com", "source_type": "news_media"},
            {"domain": "dup.example.com", "source_type": "news_media"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 0
    assert summary.llm_classified_count == 1
    with session_factory() as db:
        assert _source_types_by_domain(db, seeded["run_id"])["dup.example.com"] == "news_media"


def test_llm_duplicate_conflicting_source_type_degrades_and_records_conflict(session_factory):
    """同一 domain 重复返回不同 source_type 时只让该 domain 降级并记录冲突，不影响其他项。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("conflict.example.com", "https://conflict.example.com/a"),
                _CitationSpec("clean.example.com", "https://clean.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "conflict.example.com", "source_type": "news_media"},
            {"domain": "conflict.example.com", "source_type": "encyclopedia_qa"},
            {"domain": "clean.example.com", "source_type": "news_media"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 1
    assert summary.llm_classified_count == 1
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["conflict.example.com"] == "other"
        assert values["clean.example.com"] == "news_media"
    assert any(
        "conflict.example.com" in batch.get("conflict_domains", ())
        for batch in summary.llm_batch_diagnostics
    )


def test_llm_missing_domains_degrade_without_affecting_returned_items(session_factory):
    """LLM 漏掉部分 domain 时，已返回项采纳，漏掉项降级为 other，互不影响。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("a.example.com", "https://a.example.com/a"),
                _CitationSpec("b.example.com", "https://b.example.com/a"),
                _CitationSpec("c.example.com", "https://c.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "a.example.com", "source_type": "news_media"},
            {"domain": "b.example.com", "source_type": "content_social"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.llm_classified_count == 2
    assert summary.degraded_count == 1
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["a.example.com"] == "news_media"
        assert values["b.example.com"] == "content_social"
        assert values["c.example.com"] == "other"
    assert any(
        "c.example.com" in batch.get("missing_domains", ())
        for batch in summary.llm_batch_diagnostics
    )


def test_llm_invalid_source_type_only_invalidates_that_item(session_factory):
    """source_type 不在允许枚举中时只让该项无效，不拖垮整批。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("good.example.com", "https://good.example.com/a"),
                _CitationSpec("badtype.example.com", "https://badtype.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "good.example.com", "source_type": "news_media"},
            {"domain": "badtype.example.com", "source_type": "not_a_real_type"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.llm_classified_count == 1
    assert summary.degraded_count == 1
    assert summary.invalid_items_count == 1
    with session_factory() as db:
        values = _source_types_by_domain(db, seeded["run_id"])
        assert values["good.example.com"] == "news_media"
        assert values["badtype.example.com"] == "other"


def test_classifier_summary_records_batch_diagnostics_and_informative_error(session_factory):
    """output_json 含批次级诊断字段，error_message 含可判断价值的摘要而非仅 degraded。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("ok.example.com", "https://ok.example.com/a"),
                _CitationSpec("gone.example.com", "https://gone.example.com/a"),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "ok.example.com", "source_type": "news_media"},
            {"domain": "hallucinated.example.com", "source_type": "news_media"},
        ]
    )

    with session_factory() as db:
        summary = classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    assert summary.degraded_count == 1
    assert summary.llm_classified_count == 1
    assert summary.llm_batch_diagnostics
    batch = summary.llm_batch_diagnostics[0]
    assert batch["input_count"] == 2
    assert batch["accepted_count"] == 1
    assert "gone.example.com" in batch["missing_domains"]
    assert "hallucinated.example.com" in batch["extra_domains"]
    assert batch["invalid_items_count"] == 0

    with session_factory() as db:
        execution = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "source_domain_classifier",
            )
        ).scalar_one()
        assert execution.status == "failed"
        msg = execution.error_message or ""
        assert "degraded" in msg
        # 摘要应包含可判断价值的计数，而不只是一句 "150 domains degraded to other"
        assert any(token in msg for token in ("accepted", "missing", "extra", "conflict"))


def test_run_analysis_partial_degradation_does_not_fail_whole_batch(session_factory):
    """集成：批次含 extra/missing 导致部分降级时，Run 为 partial_success，
    但有效域名不被连累为 other，避免"整批全失败"误判。"""
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "valid.example.com", "source_type": "news_media"},
            {"domain": "extra.example.com", "source_type": "news_media"},
        ]
    )
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("valid.example.com", "https://valid.example.com/a"),
                _CitationSpec("missing.example.com", "https://missing.example.com/a"),
            ],
        )

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "partial_success"
    with session_factory() as db:
        by_domain = _source_types_by_domain(db, seeded["run_id"])
        assert by_domain["valid.example.com"] == "news_media"
        assert by_domain["missing.example.com"] == "other"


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


def test_only_current_run_is_updated_and_deleted_citations_excluded(session_factory):
    """回写只作用于当前 Run；已删除引用在事实模型中冻结为不存在（无 is_deleted）。"""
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
        assert _source_types_by_domain(db, new_seed["run_id"]).get("deleted.example.com") is None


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


def test_run_analysis_classifies_and_records_degradation(session_factory):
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
        citation = db.execute(select(ObservationCitation)).scalar_one()
        execution = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "source_domain_classifier",
            )
        ).scalar_one()
        assert citation.source_type == "other"
        assert execution.status == "failed"
        assert execution.output_json["degraded_count"] == 1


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
        citation = db.execute(select(ObservationCitation)).scalar_one()
        assert citation.source_type == "other"
        execution = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "source_domain_classifier",
            )
        ).scalar_one()
        assert execution.status == "failed"


def _seed_resolve_project(db, *, official_domain: str | None = None) -> int:
    project = MonitorProject(
        project_name="域名解析测试项目",
        status="active",
        official_domain=official_domain,
    )
    db.add(project)
    db.flush()
    return project.id


def _seed_resolve_cache(db, *, domain: str, source_type: str) -> None:
    db.add(
        DomainSourceType(
            domain=domain,
            source_type=source_type,
            classification_source="llm",
            classifier_version=CLASSIFIER_VERSION,
            model_name="test-model",
            classified_at=datetime.now(timezone.utc),
        )
    )


def test_resolve_source_types_cache_then_rule_then_other(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    _seed_resolve_cache(db, domain="cached.example.com", source_type="news_media")
    db.commit()

    result = resolve_source_types_for_domains(
        db,
        project_id,
        {"cached.example.com", "bilibili.com", "unknown-example-xyz.com"},
    )
    assert result["cached.example.com"] == ("news_media", CLASSIFIER_VERSION)
    assert result["bilibili.com"] == ("content_social", None)
    assert result["unknown-example-xyz.com"] == ("other", None)


def test_resolve_source_types_official_domain_wins_over_cache(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db, official_domain="brand.example.com")
    _seed_resolve_cache(
        db, domain="brand.example.com", source_type="content_social"
    )
    db.commit()

    result = resolve_source_types_for_domains(db, project_id, {"brand.example.com"})
    assert result["brand.example.com"] == ("enterprise_official", None)


def test_resolve_source_types_brand_official_domain(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    db.add(
        Brand(
            project_id=project_id,
            brand_name="目标品牌",
            brand_type="target",
            official_domain="brand-2.example.com",
            status="active",
        )
    )
    db.commit()

    result = resolve_source_types_for_domains(db, project_id, {"brand-2.example.com"})
    assert result["brand-2.example.com"] == ("enterprise_official", None)


def test_classifier_backfill_emits_single_update(session_factory):
    """分类回写必须合并为单条 UPDATE（CASE 表达式）。

    死锁回归（psycopg2 DeadlockDetected, e3q8）：分析阶段同一 Run 可能被并发
    执行（stale 自动重入队 / 补录 force 重算），两个分类进程 LLM 结果不同会
    产生不同分批；分批多条 UPDATE 的加锁顺序随分桶顺序变化，并发时循环等待
    同一批引用行导致死锁。单条 UPDATE 全量行按一致顺序加锁，并发只能排队。
    """
    from sqlalchemy import event as sa_event

    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("brand.example.com", "https://brand.example.com/a"),
                _CitationSpec("news.cn", "https://news.cn/a"),
                _CitationSpec("gov.cn", "https://gov.cn/a"),
            ],
        )
        db.add_all(
            [
                DomainSourceType(
                    domain="news.cn",
                    source_type="news_media",
                    classification_source="llm",
                    classifier_version=CLASSIFIER_VERSION,
                    model_name="test-model",
                    classified_at=datetime.now(timezone.utc),
                ),
                DomainSourceType(
                    domain="gov.cn",
                    source_type="government_official",
                    classification_source="llm",
                    classifier_version=CLASSIFIER_VERSION,
                    model_name="test-model",
                    classified_at=datetime.now(timezone.utc),
                ),
            ]
        )
        db.commit()
        engine = db.get_bind()

    captured: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql = str(statement).lstrip()
        if sql.startswith("UPDATE geo_observation_citation"):
            captured.append(sql)

    sa_event.listen(engine, "before_cursor_execute", _capture)
    try:
        with session_factory() as db:
            classify_run_source_types(db, seeded["run_id"], llm_client=None)
    finally:
        sa_event.remove(engine, "before_cursor_execute", _capture)

    updates = [sql for sql in captured if "SET source_type" in sql]
    assert len(updates) == 1, f"期望单条 UPDATE 合并回写，实际 {len(updates)} 条"
    assert "CASE" in updates[0]
    with session_factory() as db:
        types = _source_types_by_domain(db, seeded["run_id"])
        assert types["brand.example.com"] == "enterprise_official"
        assert types["news.cn"] == "news_media"
        assert types["gov.cn"] == "government_official"


def test_resolve_source_types_ignores_soft_deleted_cache(db) -> None:
    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    row = DomainSourceType(
        domain="deleted.example.com",
        source_type="news_media",
        classification_source="llm",
        classifier_version=CLASSIFIER_VERSION,
        model_name="test-model",
        classified_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.flush()
    row.is_deleted = True
    db.commit()

    result = resolve_source_types_for_domains(db, project_id, {"deleted.example.com"})
    assert result["deleted.example.com"] == ("other", None)


def test_resolve_source_types_cache_lookup_is_single_query(db) -> None:
    from sqlalchemy import event

    from app.geo_monitoring.services.domain_source_types import (
        resolve_source_types_for_domains,
    )

    project_id = _seed_resolve_project(db)
    _seed_resolve_cache(db, domain="a.example.com", source_type="news_media")
    _seed_resolve_cache(db, domain="b.example.com", source_type="local_life")
    db.commit()

    hits: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany) -> None:
        if "geo_domain_source_type" in str(statement):
            hits.append(str(statement))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _record)
    try:
        resolve_source_types_for_domains(
            db, project_id, {"a.example.com", "b.example.com"}
        )
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    assert len(hits) == 1


# ---------------------------------------------------------------------------
# 域名规范站点名：同域名 site_name 样本归一化写入 canonical_site_name
# ---------------------------------------------------------------------------


def _canonical_rows_by_domain(db, domains: set[str]) -> dict[str, DomainSourceType]:
    return {
        row.domain: row
        for row in db.execute(
            select(DomainSourceType).where(DomainSourceType.domain.in_(domains))
        ).scalars()
    }


def test_classify_writes_most_frequent_site_name_as_canonical(session_factory):
    """同域名多个 provider siteName：出现次数最高者写入 canonical_site_name。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec(
                    "news.example.com", "https://news.example.com/a", site_name="新闻站"
                ),
                _CitationSpec(
                    "news.example.com", "https://news.example.com/b", site_name="新闻站"
                ),
                _CitationSpec(
                    "news.example.com",
                    "https://news.example.com/c",
                    site_name="News Site",
                ),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "news.example.com", "source_type": "news_media"}]
    )

    with session_factory() as db:
        classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        row = _canonical_rows_by_domain(db, {"news.example.com"})["news.example.com"]
        assert row.canonical_site_name == "新闻站"
        assert row.canonical_site_name_source == "provider"
        assert row.canonical_site_name_updated_at is not None


def test_classify_canonical_site_name_tie_break_is_order_independent(
    session_factory,
):
    """票数并列时按名称字典序取最小，与引用出现顺序无关（运行间不抖动）。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                # tie-a：字典序较大者先出现；tie-b：字典序较小者先出现
                _CitationSpec(
                    "tie-a.example.com", "https://tie-a.example.com/1", site_name="Beta"
                ),
                _CitationSpec(
                    "tie-a.example.com", "https://tie-a.example.com/2", site_name="Alpha"
                ),
                _CitationSpec(
                    "tie-b.example.com", "https://tie-b.example.com/1", site_name="Alpha"
                ),
                _CitationSpec(
                    "tie-b.example.com", "https://tie-b.example.com/2", site_name="Beta"
                ),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [
            {"domain": "tie-a.example.com", "source_type": "news_media"},
            {"domain": "tie-b.example.com", "source_type": "news_media"},
        ]
    )

    with session_factory() as db:
        classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        rows = _canonical_rows_by_domain(
            db, {"tie-a.example.com", "tie-b.example.com"}
        )
        assert rows["tie-a.example.com"].canonical_site_name == "Alpha"
        assert rows["tie-b.example.com"].canonical_site_name == "Alpha"


def test_classify_never_overwrites_manual_canonical_site_name(session_factory):
    """人工配置的 canonical 名称不被自动归一化覆盖（分类结果仍可更新）。"""
    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="manual.example.com",
                source_type="news_media",
                classification_source="manual",
                classifier_version="domain-source-type-v1.0.0",
                classified_at=datetime.now(timezone.utc),
                canonical_site_name="人工规范名",
                canonical_site_name_source="manual",
                canonical_site_name_updated_at=datetime.now(timezone.utc),
            )
        )
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec(
                    "manual.example.com",
                    "https://manual.example.com/a",
                    site_name="站点甲",
                ),
                _CitationSpec(
                    "manual.example.com",
                    "https://manual.example.com/b",
                    site_name="站点甲",
                ),
            ],
        )
    llm = FakeDomainClassifierLLM(
        [{"domain": "manual.example.com", "source_type": "content_social"}]
    )

    with session_factory() as db:
        classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        row = _canonical_rows_by_domain(db, {"manual.example.com"})[
            "manual.example.com"
        ]
        assert row.canonical_site_name == "人工规范名"
        assert row.canonical_site_name_source == "manual"
        # 分类结果本身仍按现有口径更新，规范名保护不改变分类语义
        assert row.source_type == "content_social"
        assert row.classification_source == "llm"


def test_classify_ignores_blank_site_names_for_canonical(session_factory):
    """空白 site_name 不参与归一化：规则命中域名保持无 canonical。"""
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec(
                    "baike.baidu.com", "https://baike.baidu.com/a", site_name=None
                ),
                _CitationSpec(
                    "baike.baidu.com", "https://baike.baidu.com/b", site_name="   "
                ),
            ],
        )
    llm = FakeDomainClassifierLLM()

    with session_factory() as db:
        classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        row = _canonical_rows_by_domain(db, {"baike.baidu.com"})["baike.baidu.com"]
        assert row.canonical_site_name is None
        assert row.canonical_site_name_source is None
        assert row.canonical_site_name_updated_at is None


def test_classify_clips_canonical_site_name_to_existing_limit(session_factory):
    """规范名沿用既有 site_name 采集长度上限（trim + 截断 80 字符）。"""
    long_name = "长" * 200
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec(
                    "baike.baidu.com",
                    "https://baike.baidu.com/a",
                    site_name=f"  {long_name}  ",
                ),
            ],
        )
    llm = FakeDomainClassifierLLM()

    with session_factory() as db:
        classify_run_source_types(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        row = _canonical_rows_by_domain(db, {"baike.baidu.com"})["baike.baidu.com"]
        assert row.canonical_site_name == long_name[:80]
        assert len(row.canonical_site_name) == 80


def test_build_classified_citations_preserves_numbering_source():
    """分类映射不得丢弃引用原始编号与来源（0065 溯源契约）。"""
    from types import SimpleNamespace

    from app.geo_monitoring.services.domain_source_types import (
        build_classified_observation_citations,
    )

    classified = build_classified_observation_citations(
        [
            SimpleNamespace(
                citation_no=3,
                provider_index=3,
                citation_no_source="provider_index",
                title="来源A",
                url="https://example.com/a",
                is_citation=True,
            ),
            SimpleNamespace(
                citation_no=4,
                provider_index=3,
                citation_no_source="generated",
                title="来源B",
                url="https://example.com/b",
                is_citation=True,
            ),
        ]
    )
    assert [
        (item.citation_no, item.provider_index, item.citation_no_source)
        for item in classified
    ] == [(3, 3, "provider_index"), (4, 3, "generated")]


def test_canonical_site_name_requires_declared_source(session_factory):
    """规范名必须与来源成对：手工 UPDATE 漏写来源时直接报错而非被静默覆盖。"""
    from sqlalchemy.exc import IntegrityError

    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="pairing.example.com",
                source_type="news_media",
                classification_source="manual",
                classifier_version=CLASSIFIER_VERSION,
                classified_at=datetime.now(timezone.utc),
                canonical_site_name="人工规范名",
                canonical_site_name_source=None,
                canonical_site_name_updated_at=datetime.now(timezone.utc),
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
