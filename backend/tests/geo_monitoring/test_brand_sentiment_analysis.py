"""品牌情绪分析：匹配、提取链路、指标与 API。"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    BrandSentimentPhraseLLMItem,
    BrandSentimentPhrasesLLMOutput,
    DomainSourceTypeLLMItem,
    DomainSourceTypeLLMOutput,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    BrandSentimentPhrase,
)
from app.geo_monitoring.services.brand_sentiment import (
    CURRENT_SENTIMENT_ANALYSIS_VERSION,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.analysis import run_analysis
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)


def make_phrases(polarities: tuple[str, ...]) -> list[SimpleNamespace]:
    return [SimpleNamespace(sentiment=polarity) for polarity in polarities]


@pytest.mark.parametrize(
    ("polarities", "expected"),
    [
        (("positive",), "positive"),
        (("negative",), "negative"),
        (("positive", "neutral"), "positive"),
        (("positive", "negative"), "mixed"),
        (("neutral",), "neutral"),
    ],
)
def test_derive_brand_sentiment_label(polarities, expected):
    from app.geo_monitoring.services.brand_sentiment import derive_sentiment_label

    assert derive_sentiment_label(make_phrases(polarities)) == expected


def test_provider_keyword_does_not_need_to_be_exact_context_substring():
    from app.geo_monitoring.services.brand_sentiment import (
        build_provider_sentiment_outcome,
    )

    outcome = build_provider_sentiment_outcome(
        keyword_evaluations=[{
            "keyword": "影像体验出色",
            "nature": "positive",
            "context": "影像与鸿蒙生态体验出色",
        }],
        provider_sentiment="negative",
        answer_text="该产品影像与鸿蒙生态体验出色，适合商务人士。",
    )
    assert outcome.status == "success"
    # 标签只由合法 nature 汇总，不被 provider_sentiment 覆盖
    assert outcome.sentiment_label == "positive"
    assert outcome.phrase_payloads[0] == {
        "sentiment": "positive",
        "raw_phrase": "影像体验出色",
        "normalized_phrase": "影像体验出色",
        "evidence_text": "影像与鸿蒙生态体验出色",
        "confidence": None,
    }


@pytest.mark.parametrize(
    ("natures", "expected"),
    [
        (["positive"], "positive"),
        (["negative"], "negative"),
        (["neutral"], "neutral"),
        (["positive", "negative"], "mixed"),
        (["positive", "neutral"], "positive"),
    ],
)
def test_provider_nature_sets_label(natures, expected):
    from app.geo_monitoring.services.brand_sentiment import (
        build_provider_sentiment_outcome,
    )

    items = []
    contexts = []
    for index, nature in enumerate(natures):
        context = f"杭州宋城词{index}体验"
        contexts.append(context)
        items.append({"keyword": f"词{index}", "nature": nature, "context": context})
    outcome = build_provider_sentiment_outcome(
        keyword_evaluations=items,
        provider_sentiment="negative",
        answer_text="，".join(contexts),
    )
    assert outcome.status == "success"
    assert outcome.sentiment_label == expected
    assert outcome.valid_count == len(natures)


def test_provider_partial_invalid_items_are_dropped():
    from app.geo_monitoring.services.brand_sentiment import (
        build_provider_sentiment_outcome,
    )

    outcome = build_provider_sentiment_outcome(
        keyword_evaluations=[
            {"keyword": "体验好", "nature": "positive", "context": "杭州宋城体验好"},
            {"keyword": "坏词", "nature": "unknown", "context": "杭州宋城坏词"},
            {"keyword": "", "nature": "positive", "context": "杭州宋城空词"},
            "bad",
        ],
        provider_sentiment="negative",
        answer_text="杭州宋城体验好，杭州宋城坏词。",
    )
    assert outcome.status == "success"
    assert len(outcome.phrase_payloads) == 1
    assert outcome.valid_count == 1
    assert outcome.invalid_count == 3
    assert outcome.sentiment_label == "positive"


def test_provider_empty_and_unavailable_semantics():
    from app.geo_monitoring.services.brand_sentiment import (
        build_provider_sentiment_outcome,
    )

    assert build_provider_sentiment_outcome(
        keyword_evaluations=[], provider_sentiment="neutral", answer_text="回答"
    ).sentiment_label == "neutral"
    assert build_provider_sentiment_outcome(
        keyword_evaluations=[], provider_sentiment="", answer_text="回答"
    ).error_code == "provider_keyword_evaluations_unavailable"
    assert build_provider_sentiment_outcome(
        keyword_evaluations=None, provider_sentiment="positive", answer_text="回答"
    ).error_code == "provider_keyword_evaluations_unavailable"
    assert build_provider_sentiment_outcome(
        keyword_evaluations=[{}], provider_sentiment="positive", answer_text="回答"
    ).error_code == "provider_keyword_evaluations_invalid"


def test_provider_context_outside_answer_is_invalid():
    from app.geo_monitoring.services.brand_sentiment import (
        build_provider_sentiment_outcome,
    )

    outcome = build_provider_sentiment_outcome(
        keyword_evaluations=[{
            "keyword": "体验好",
            "nature": "positive",
            "context": "完全不相关的上下文",
        }],
        provider_sentiment="positive",
        answer_text="杭州宋城体验好。",
    )
    assert outcome.status == "failed"
    assert outcome.error_code == "provider_keyword_evaluations_invalid"
    assert outcome.phrase_payloads == ()


class SentimentFakeLLM:
    """可按 template / 平台 / 回答 / 品牌名控制品牌情绪提取结果。"""

    def __init__(
        self,
        *,
        fail_platforms: set[str] | None = None,
        sentiment_by_answer: dict[int, BrandSentimentPhrasesLLMOutput | str] | None = None,
        sentiment_by_brand: dict[str, BrandSentimentPhrasesLLMOutput | str] | None = None,
        default_items: list[BrandSentimentPhraseLLMItem] | None = None,
        assert_db_idle: Any | None = None,
    ) -> None:
        self.calls: list[AgentLLMRequest] = []
        self.fail_platforms = fail_platforms or set()
        self.sentiment_by_answer = sentiment_by_answer or {}
        self.sentiment_by_brand = sentiment_by_brand or {}
        self.assert_db_idle = assert_db_idle
        self.llm_saw_open_transaction = False
        self.default_items = default_items or [
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强，舞台效果很震撼",
                confidence=0.92,
            )
        ]

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        if self.assert_db_idle is not None:
            db = self.assert_db_idle
            if db.in_transaction():
                self.llm_saw_open_transaction = True
        platform_code = request.variables.get("platform_code") or ""
        if request.template_key == "classify_domain_source_types":
            import json

            parsed = DomainSourceTypeLLMOutput(
                items=[
                    DomainSourceTypeLLMItem(
                        domain=item["domain"],
                        source_type=(
                            "enterprise_official"
                            if item["domain"] == "example.com"
                            else "news_media"
                        ),
                    )
                    for item in json.loads(request.variables.get("items_json") or "[]")
                ]
            )
        elif request.template_key == "extract_brand_sentiment_phrases":
            answer_id = int(request.variables.get("answer_id") or 0)
            brand_name = str(request.variables.get("brand_name") or "")
            override = self.sentiment_by_brand.get(brand_name)
            if override is None:
                override = self.sentiment_by_answer.get(answer_id)
            if override == "fail":
                return AgentLLMFailure(
                    error_code="provider_error",
                    error_message="sentiment extract failed",
                    prompt_version="1.0.0",
                    input_metadata={"answer_id": answer_id, "brand_name": brand_name},
                    raw_text=None,
                    repair_attempted=False,
                )
            if override == "raise":
                raise RuntimeError("sentiment extract transport error")
            if isinstance(override, BrandSentimentPhrasesLLMOutput):
                parsed = override
            else:
                parsed = BrandSentimentPhrasesLLMOutput(items=list(self.default_items))
        else:
            raise AssertionError(f"unexpected template: {request.template_key}")

        return AgentLLMResult(
            parsed=parsed,
            prompt_version="1.0.0",
            input_metadata={
                "agent_code": request.agent_code,
                "template_key": request.template_key,
                "platform_code": platform_code,
            },
            model="fake-agent-model",
            prompt_tokens=12,
            completion_tokens=8,
            raw_text="{}",
        )


def _seed_fact_sentiment_observation(
    db,
    *,
    collection_source: str = "official",
    provider_keyword_evaluations: list[dict[str, Any]] | None = None,
    provider_sentiment: str | None = None,
) -> dict[str, Any]:
    """新 schema：同一 Observation 下目标/竞品均可提及，供品牌级情感事实测试。"""
    ensure_fact_tables(db)
    project = MonitorProject(project_name="品牌级情感事实", status="active")
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="杭州宋城",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乐园",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    db.add(
        BrandAlias(
            brand_id=target.id,
            alias_name="宋城千古情",
            match_mode="contains",
            enabled=True,
        )
    )

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="sentiment-fact",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="sf1",
        prompt_text="文旅推荐",
        contains_brand=False,
        enabled=True,
        sort_order=0,
    )
    db.add(prompt)
    db.add(
        AIPlatform(
            platform_code="sent_fact",
            platform_name="情感事实平台",
            model_name="sent-model",
            enabled=True,
        )
    )
    db.flush()

    run = MonitorRun(
        run_no="RUN-SENT-FACT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["sent_fact"],
        total_tasks=1,
        expected_query_count=1,
        status="analyzing",
        collection_status="completed",
        collection_source=collection_source,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=1,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    scopes_by_brand = {
        scope.configured_brand_id_snapshot: scope
        for scope in scopes
        if scope.configured_brand_id_snapshot is not None
    }

    text = "杭州宋城体验很好，竞品乐园服务很差。"
    observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="sent_fact",
        status="success",
        is_valid=True,
        contains_brand=True,
        raw_text=text,
        normalized_text=text,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        provider_keyword_evaluations_json=provider_keyword_evaluations,
        provider_sentiment=provider_sentiment,
    )
    db.add(observation)
    db.flush()

    target_row = ObservationBrand(
        id=next_segment_id(),
        observation_id=observation.id,
        run_brand_scope_id=scopes_by_brand[target.id].id,
        is_mentioned=True,
        mention_count=1,
        first_position=0,
        rank_no=1,
        rank_source="local",
        analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
    )
    competitor_row = ObservationBrand(
        id=next_segment_id(),
        observation_id=observation.id,
        run_brand_scope_id=scopes_by_brand[competitor.id].id,
        is_mentioned=True,
        mention_count=1,
        first_position=8,
        rank_no=2,
        rank_source="local",
        analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
    )
    db.add_all([target_row, competitor_row])
    db.flush()
    db.commit()
    return {
        "run_id": run.id,
        "observation_id": observation.id,
        "target_brand_row_id": target_row.id,
        "competitor_brand_row_id": competitor_row.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
        "scopes_by_brand": scopes_by_brand,
        "project_id": project.id,
        "prompt_id": prompt.id,
        "prompt_set_id": prompt_set.id,
    }


def test_same_answer_target_positive_competitor_negative_are_separate(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        from app.geo_monitoring.services.brand_sentiment import (
            persist_observation_brand_sentiment_success,
        )

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            assert target is not None and competitor is not None

            persist_observation_brand_sentiment_success(
                db,
                observation_id=seeded["observation_id"],
                observation_brand=target,
                phrase_payloads=[
                    {
                        "sentiment": "positive",
                        "raw_phrase": "体验很好",
                        "normalized_phrase": "体验很好",
                        "evidence_text": "杭州宋城体验很好",
                        "confidence": Decimal("0.91"),
                    }
                ],
                model_provider="fake",
                model_name="fake-agent-model",
            )
            persist_observation_brand_sentiment_success(
                db,
                observation_id=seeded["observation_id"],
                observation_brand=competitor,
                phrase_payloads=[
                    {
                        "sentiment": "negative",
                        "raw_phrase": "服务很差",
                        "normalized_phrase": "服务很差",
                        "evidence_text": "竞品乐园服务很差",
                        "confidence": Decimal("0.88"),
                    }
                ],
                model_provider="fake",
                model_name="fake-agent-model",
            )
            db.commit()

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            assert target is not None and competitor is not None
            assert target.sentiment_label == "positive"
            assert competitor.sentiment_label == "negative"

            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id.in_(
                            [
                                seeded["target_brand_row_id"],
                                seeded["competitor_brand_row_id"],
                            ]
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(phrases) == 2
            by_brand = {p.observation_brand_id: p.sentiment for p in phrases}
            assert by_brand[seeded["target_brand_row_id"]] == "positive"
            assert by_brand[seeded["competitor_brand_row_id"]] == "negative"
    finally:
        shutdown_id_generator()


def test_validated_persist_writes_nullable_confidence(session_factory):
    """来源中立持久化边界：Provider 行 confidence=NULL，标签采用显式传入值。"""
    from app.geo_monitoring.services.brand_sentiment import (
        _persist_validated_observation_brand_sentiment_success,
        build_provider_sentiment_outcome,
    )

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)
        with session_factory() as db:
            outcome = build_provider_sentiment_outcome(
                keyword_evaluations=[{
                    "keyword": "影像体验出色",
                    "nature": "positive",
                    "context": "影像与鸿蒙生态体验出色",
                }],
                provider_sentiment="negative",
                answer_text="该产品影像与鸿蒙生态体验出色，适合商务人士。",
            )
            assert outcome.status == "success"
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            label = _persist_validated_observation_brand_sentiment_success(
                db,
                observation_id=seeded["observation_id"],
                observation_brand=target,
                phrase_payloads=outcome.phrase_payloads,
                sentiment_label=outcome.sentiment_label,
                model_provider="molizhishu",
                model_name=None,
            )
            db.commit()
            assert label == "positive"
            phrase = db.scalar(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.observation_brand_id == target.id
                )
            )
            assert phrase is not None
            assert phrase.confidence is None
            assert phrase.extraction_model_provider == "molizhishu"
            assert phrase.extraction_model_name is None
            assert (
                phrase.extraction_version
                == CURRENT_SENTIMENT_ANALYSIS_VERSION
            )
    finally:
        shutdown_id_generator()


def test_validated_persist_empty_phrases_with_explicit_label(session_factory):
    """空短语 + 显式 neutral 标签：成功写入且数据库无伪短语。"""
    from app.geo_monitoring.services.brand_sentiment import (
        _persist_validated_observation_brand_sentiment_success,
    )

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)
        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            label = _persist_validated_observation_brand_sentiment_success(
                db,
                observation_id=seeded["observation_id"],
                observation_brand=target,
                phrase_payloads=(),
                sentiment_label="neutral",
                model_provider="molizhishu",
                model_name=None,
            )
            db.commit()
            assert label == "neutral"
            assert target.sentiment_label == "neutral"
            phrase_count = db.scalar(
                select(func.count()).select_from(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.observation_brand_id == target.id
                )
            )
            assert phrase_count == 0
    finally:
        shutdown_id_generator()


def test_failed_brand_sentiment_keeps_null_label(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        from app.geo_monitoring.services.brand_sentiment import (
            persist_observation_brand_sentiment_failure,
        )

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            assert target is not None
            persist_observation_brand_sentiment_failure(
                db,
                observation_id=seeded["observation_id"],
                observation_brand=target,
                error_code="provider_error",
                error_message="sentiment extract failed",
            )
            db.commit()

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            assert target is not None
            assert target.sentiment_label is None
            state = db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.observation_id == seeded["observation_id"],
                    ObservationAnalysisState.observation_brand_id
                    == seeded["target_brand_row_id"],
                    ObservationAnalysisState.analyzer_code == "sentiment",
                )
            ).scalar_one()
            assert state.status == "failed"
            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id
                        == seeded["target_brand_row_id"]
                    )
                )
                .scalars()
                .all()
            )
            assert phrases == []
    finally:
        shutdown_id_generator()


def test_only_mentioned_brands_create_sentiment_targets(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)
            # 追加一个未提及的零值品牌行（使用独立 observation 避免 unique 冲突）
            scope = seeded["scopes_by_brand"][seeded["competitor_brand_id"]]
            orphan_obs = Observation(
                id=next_segment_id(),
                project_id=seeded["project_id"],
                run_id=seeded["run_id"],
                prompt_id=seeded["prompt_id"],
                platform_code="sent_fact_b",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="无关描述",
                normalized_text="无关描述",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
            db.add(orphan_obs)
            db.flush()
            unmentioned = ObservationBrand(
                id=next_segment_id(),
                observation_id=orphan_obs.id,
                run_brand_scope_id=scope.id,
                is_mentioned=False,
                mention_count=0,
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
            db.add(unmentioned)
            db.commit()
            unmentioned_id = unmentioned.id
            orphan_obs_id = orphan_obs.id

        from app.geo_monitoring.services.brand_sentiment import (
            list_sentiment_target_observation_brands,
        )

        with session_factory() as db:
            targets = list_sentiment_target_observation_brands(
                db, observation_id=seeded["observation_id"]
            )
            target_ids = {row.id for row in targets}
            assert seeded["target_brand_row_id"] in target_ids
            assert seeded["competitor_brand_row_id"] in target_ids

            orphan_targets = list_sentiment_target_observation_brands(
                db, observation_id=orphan_obs_id
            )
            assert orphan_targets == []
            assert db.get(ObservationBrand, unmentioned_id).is_mentioned is False
    finally:
        shutdown_id_generator()


def _run_observation_sentiment_extract(
    db,
    *,
    seeded: dict[str, Any],
    llm: SentimentFakeLLM,
) -> dict[str, Any]:
    import asyncio

    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )

    return asyncio.run(
        extract_observation_brand_sentiments_for_run(
            db,
            run_id=seeded["run_id"],
            llm_client=llm,
            brand_names={
                seeded["target_brand_id"]: "杭州宋城",
                seeded["competitor_brand_id"]: "竞品乐园",
            },
            target_brand_id=seeded["target_brand_id"],
            target_aliases=("宋城千古情",),
            competitor_brand_ids=(seeded["competitor_brand_id"],),
        )
    )


def _seed_molizhishu_sentiment(
    session_factory,
    *,
    keyword_evaluations: list[dict[str, Any]] | None,
    provider_sentiment: str | None = None,
) -> dict[str, Any]:
    with session_factory() as db:
        return _seed_fact_sentiment_observation(
            db,
            collection_source="molizhishu",
            provider_keyword_evaluations=keyword_evaluations,
            provider_sentiment=provider_sentiment,
        )


def _sentiment_state_for(
    db, *, brand_row_id: int
) -> ObservationAnalysisState:
    return db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_brand_id == brand_row_id,
            ObservationAnalysisState.analyzer_code == "sentiment",
        )
    ).scalar_one()


def _sentiment_llm_calls(llm: SentimentFakeLLM) -> list[AgentLLMRequest]:
    return [c for c in llm.calls if c.template_key == "extract_brand_sentiment_phrases"]


def test_molizhishu_uses_provider_target_only_without_sentiment_llm(session_factory):
    """molizhishu Run：目标品牌用 Provider 评价词、零评价词 LLM；竞品不落事实。"""
    init_segment_ids(session_factory)
    try:
        seeded = _seed_molizhishu_sentiment(
            session_factory,
            keyword_evaluations=[
                {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"},
                {"keyword": "位置便利", "nature": "neutral", "context": "杭州宋城体验很好"},
            ],
            provider_sentiment="negative",
        )
        with session_factory() as db:
            llm = SentimentFakeLLM()
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)

            assert _sentiment_llm_calls(llm) == []
            assert summary["llm_call_count"] == 0
            assert summary["extracted_count"] == 1

            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            assert target.sentiment_label == "positive"
            assert competitor.sentiment_label is None
            target_phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id == target.id
                    )
                )
                .scalars()
                .all()
            )
            assert {p.sentiment for p in target_phrases} == {"positive", "neutral"}
            assert all(
                p.extraction_model_provider == "molizhishu" for p in target_phrases
            )
            assert all(p.confidence is None for p in target_phrases)
            assert all(p.extraction_model_name is None for p in target_phrases)
            target_state = _sentiment_state_for(db, brand_row_id=target.id)
            assert target_state.status == "success"
            assert target_state.error_code is None
            competitor_state = _sentiment_state_for(
                db, brand_row_id=competitor.id
            )
            assert competitor_state.status == "skipped"
            assert competitor_state.error_code == "provider_target_only"
    finally:
        shutdown_id_generator()


@pytest.mark.parametrize(
    ("items", "provider_sentiment", "status", "error_code", "label"),
    [
        ([], "positive", "success", None, "positive"),
        ([], None, "failed", "provider_keyword_evaluations_unavailable", None),
        (None, "positive", "failed", "provider_keyword_evaluations_unavailable", None),
        ([{}], "positive", "failed", "provider_keyword_evaluations_invalid", None),
    ],
)
def test_molizhishu_provider_outcome_state(
    session_factory, items, provider_sentiment, status, error_code, label
):
    init_segment_ids(session_factory)
    try:
        seeded = _seed_molizhishu_sentiment(
            session_factory,
            keyword_evaluations=items,
            provider_sentiment=provider_sentiment,
        )
        with session_factory() as db:
            summary = _run_observation_sentiment_extract(
                db,
                seeded=seeded,
                llm=SentimentFakeLLM(),
            )
            assert summary["llm_call_count"] == 0
        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            state = _sentiment_state_for(db, brand_row_id=target.id)
            assert state.status == status
            assert state.error_code == error_code
            assert target.sentiment_label == label
            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id == target.id
                    )
                )
                .scalars()
                .all()
            )
            # 无合法评价词时不得制造伪短语
            assert phrases == []
    finally:
        shutdown_id_generator()


def test_molizhishu_target_not_mentioned_is_skipped(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=[
                    {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"}
                ],
            )
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            target.is_mentioned = False
            db.commit()
        with session_factory() as db:
            llm = SentimentFakeLLM()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert _sentiment_llm_calls(llm) == []
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            state = _sentiment_state_for(db, brand_row_id=target.id)
            assert state.status == "skipped"
            assert state.error_code == "brand_not_mentioned"
            assert target.sentiment_label is None
            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id == target.id
                    )
                )
                .scalars()
                .all()
            )
            assert phrases == []
    finally:
        shutdown_id_generator()


def test_molizhishu_scope_missing_is_skipped(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=[
                    {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"}
                ],
            )
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            # run_brand_scope_id 为 NOT NULL：赋一个不存在于该 Run 的合法 12 位 id
            target.run_brand_scope_id = next_segment_id()
            db.commit()
        with session_factory() as db:
            llm = SentimentFakeLLM()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert _sentiment_llm_calls(llm) == []
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            state = _sentiment_state_for(db, brand_row_id=target.id)
            assert state.status == "skipped"
            assert state.error_code == "scope_missing"
            assert target.sentiment_label is None
    finally:
        shutdown_id_generator()


def test_molizhishu_rerun_clears_old_target_and_competitor_llm_phrases(session_factory):
    """Provider 重跑清除旧 LLM 目标与竞品短语，不残留旧来源事实。"""
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=[
                    {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"}
                ],
                provider_sentiment="positive",
            )
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            db.add_all(
                [
                    BrandSentimentPhrase(
                        id=next_segment_id(),
                        observation_brand_id=target.id,
                        sentiment="positive",
                        raw_phrase="旧目标词",
                        normalized_phrase="旧目标词",
                        evidence_text="杭州宋城体验很好",
                        confidence=Decimal("0.9"),
                        extraction_model_provider="fake",
                        extraction_model_name="old-model",
                        extraction_version=1,
                    ),
                    BrandSentimentPhrase(
                        id=next_segment_id(),
                        observation_brand_id=competitor.id,
                        sentiment="negative",
                        raw_phrase="旧竞品词",
                        normalized_phrase="旧竞品词",
                        evidence_text="竞品乐园服务很差",
                        confidence=Decimal("0.9"),
                        extraction_model_provider="fake",
                        extraction_model_name="old-model",
                        extraction_version=1,
                    ),
                ]
            )
            target.sentiment_label = "positive"
            competitor.sentiment_label = "negative"
            db.commit()

        with session_factory() as db:
            llm = SentimentFakeLLM()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert _sentiment_llm_calls(llm) == []

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            target_phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id == target.id
                    )
                )
                .scalars()
                .all()
            )
            competitor_phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id == competitor.id
                    )
                )
                .scalars()
                .all()
            )
            assert {p.raw_phrase for p in target_phrases} == {"体验很好"}
            assert all(
                p.extraction_model_provider == "molizhishu" for p in target_phrases
            )
            assert competitor_phrases == []
            assert competitor.sentiment_label is None
            competitor_state = _sentiment_state_for(
                db, brand_row_id=competitor.id
            )
            assert competitor_state.status == "skipped"
            assert competitor_state.error_code == "provider_target_only"
    finally:
        shutdown_id_generator()


def test_molizhishu_partial_invalid_still_succeeds_with_warning(
    session_factory, caplog
):
    init_segment_ids(session_factory)
    try:
        with caplog.at_level("WARNING", logger="app.geo_monitoring.services.brand_sentiment"):
            seeded = _seed_molizhishu_sentiment(
                session_factory,
                keyword_evaluations=[
                    {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"},
                    {"keyword": "坏词", "nature": "unknown", "context": "杭州宋城坏词"},
                ],
            )
            with session_factory() as db:
                llm = SentimentFakeLLM()
                _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
                assert _sentiment_llm_calls(llm) == []
                target = db.get(ObservationBrand, seeded["target_brand_row_id"])
                state = _sentiment_state_for(db, brand_row_id=target.id)
                assert state.status == "success"
                assert state.error_code is None
                assert target.sentiment_label == "positive"
        assert "partially invalid" in caplog.text
        assert "valid=1" in caplog.text
        assert "invalid=1" in caplog.text
    finally:
        shutdown_id_generator()


def test_molizhishu_does_not_fallback_to_raw_response_parsing(session_factory):
    """升级前仅 raw_response_json 含评价列表的历史样本：不可用且零评价词 LLM。"""
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=None,
                provider_sentiment=None,
            )
            observation = db.get(Observation, seeded["observation_id"])
            observation.raw_response_json = {
                "result": {
                    "data": {
                        "keywordEvaluations": [{
                            "keyword": "历史好评",
                            "nature": "positive",
                            "context": "杭州宋城体验很好",
                        }]
                    }
                }
            }
            db.commit()
        with session_factory() as db:
            llm = SentimentFakeLLM()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert _sentiment_llm_calls(llm) == []
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            state = _sentiment_state_for(db, brand_row_id=target.id)
            assert state.status == "failed"
            assert state.error_code == "provider_keyword_evaluations_unavailable"
            assert target.sentiment_label is None
    finally:
        shutdown_id_generator()


def test_molizhishu_rerun_is_idempotent(session_factory):
    """连续两次有效 Provider 分析：短语数量不翻倍、标签和状态不变。"""
    init_segment_ids(session_factory)
    try:
        seeded = _seed_molizhishu_sentiment(
            session_factory,
            keyword_evaluations=[
                {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"},
                {"keyword": "位置便利", "nature": "neutral", "context": "杭州宋城体验很好"},
            ],
        )
        with session_factory() as db:
            llm = SentimentFakeLLM()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
        with session_factory() as db:
            llm = SentimentFakeLLM()
            summary = _run_observation_sentiment_extract(
                db, seeded=seeded, llm=llm
            )
            assert summary["llm_call_count"] == 0
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id == target.id
                    )
                )
                .scalars()
                .all()
            )
            assert len(phrases) == 2
            assert target.sentiment_label == "positive"
            state = _sentiment_state_for(db, brand_row_id=target.id)
            assert state.status == "success"
    finally:
        shutdown_id_generator()


def test_molizhishu_provider_extract_query_count_bounded(session_factory):
    """Provider 情感路径批量预加载：SELECT 总数有上限，不随 Observation 数线性增长。"""
    import asyncio

    from sqlalchemy import event

    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=[
                    {
                        "keyword": "体验很好",
                        "nature": "positive",
                        "context": "杭州宋城体验很好",
                    }
                ],
                provider_sentiment="positive",
            )
            # 同一 Run 追加两条 Observation（独立 Prompt 满足运行级唯一键），
            # 制造多 Observation 场景
            from app.geo_monitoring.models import Prompt

            for index in range(2):
                extra_prompt = Prompt(
                    prompt_set_id=seeded["prompt_set_id"],
                    prompt_code=f"sf-extra-{index}",
                    prompt_text="补充问题",
                    contains_brand=False,
                    enabled=True,
                    sort_order=10 + index,
                )
                db.add(extra_prompt)
                db.flush()
                db.add(
                    Observation(
                        id=next_segment_id(),
                        project_id=seeded["project_id"],
                        run_id=seeded["run_id"],
                        prompt_id=extra_prompt.id,
                        platform_code="sent_fact",
                        status="success",
                        is_valid=True,
                        contains_brand=True,
                        raw_text="杭州宋城体验很好，竞品乐园服务很差。",
                        normalized_text="杭州宋城体验很好，竞品乐园服务很差。",
                        normalization_version=CURRENT_NORMALIZATION_VERSION,
                        provider_keyword_evaluations_json=[
                            {
                                "keyword": "体验很好",
                                "nature": "positive",
                                "context": "杭州宋城体验很好",
                            }
                        ],
                        provider_sentiment="positive",
                    )
                )
            db.commit()

        with session_factory() as db:
            queries: list[str] = []
            engine = db.get_bind()

            @event.listens_for(engine, "before_cursor_execute")
            def _count(
                _conn, _cursor, statement, _parameters, _context, _executemany
            ):
                sql = str(statement).lstrip().lower()
                if sql.startswith(("select", "with")):
                    queries.append(sql)

            asyncio.run(
                extract_observation_brand_sentiments_for_run(
                    db,
                    run_id=seeded["run_id"],
                    llm_client=SentimentFakeLLM(),
                    brand_names={},
                    target_brand_id=None,
                    target_aliases=(),
                    competitor_brand_ids=(),
                )
            )
        # 3 条 Observation 下 SELECT 总数有固定上限（批量预加载，非逐回答查询）
        assert len(queries) <= 12
    finally:
        shutdown_id_generator()


def test_observation_sentiment_llm_awaits_outside_db_transaction(session_factory):
    """P0：Fake LLM await 期间不得持有打开的 DB 事务。"""
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        with session_factory() as db:
            llm = SentimentFakeLLM(
                assert_db_idle=db,
                sentiment_by_brand={
                    "杭州宋城": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="positive",
                                raw_phrase="体验很好",
                                normalized_phrase="体验很好",
                                evidence_text="杭州宋城体验很好",
                                confidence=0.91,
                            )
                        ]
                    ),
                    "竞品乐园": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="negative",
                                raw_phrase="服务很差",
                                normalized_phrase="服务很差",
                                evidence_text="竞品乐园服务很差",
                                confidence=0.88,
                            )
                        ]
                    ),
                },
            )
            # 先制造一次读，确保若未结束事务则 in_transaction 为真
            db.execute(select(ObservationBrand).limit(1)).scalars().first()
            assert db.in_transaction()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert llm.calls
            assert llm.llm_saw_open_transaction is False
    finally:
        shutdown_id_generator()


def test_extract_observation_sentiments_target_positive_competitor_negative(
    session_factory,
):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        with session_factory() as db:
            llm = SentimentFakeLLM(
                sentiment_by_brand={
                    "杭州宋城": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="positive",
                                raw_phrase="体验很好",
                                normalized_phrase="体验很好",
                                evidence_text="杭州宋城体验很好",
                                confidence=0.91,
                            )
                        ]
                    ),
                    "竞品乐园": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="negative",
                                raw_phrase="服务很差",
                                normalized_phrase="服务很差",
                                evidence_text="竞品乐园服务很差",
                                confidence=0.88,
                            )
                        ]
                    ),
                },
            )
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["extracted_count"] == 2
            assert summary["failed_count"] == 0

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            assert target is not None and competitor is not None
            assert target.sentiment_label == "positive"
            assert competitor.sentiment_label == "negative"
    finally:
        shutdown_id_generator()


def test_extract_observation_sentiments_only_neutral_succeeds(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)
            obs = db.get(Observation, seeded["observation_id"])
            assert obs is not None
            obs.normalized_text = "杭州宋城位于杭州，竞品乐园是主题乐园。"
            obs.raw_text = obs.normalized_text
            db.commit()

        with session_factory() as db:
            llm = SentimentFakeLLM(
                sentiment_by_brand={
                    "杭州宋城": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="neutral",
                                raw_phrase="位于杭州",
                                normalized_phrase="位于杭州",
                                evidence_text="杭州宋城位于杭州",
                                confidence=0.8,
                            )
                        ]
                    ),
                    "竞品乐园": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="neutral",
                                raw_phrase="主题乐园",
                                normalized_phrase="主题乐园",
                                evidence_text="竞品乐园是主题乐园",
                                confidence=0.75,
                            )
                        ]
                    ),
                },
            )
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["failed_count"] == 0
            assert summary["extracted_count"] == 2

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            assert target is not None and competitor is not None
            assert target.sentiment_label == "neutral"
            assert competitor.sentiment_label == "neutral"
            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id
                        == seeded["target_brand_row_id"]
                    )
                )
                .scalars()
                .all()
            )
            assert len(phrases) == 1
            assert phrases[0].sentiment == "neutral"
    finally:
        shutdown_id_generator()


def test_extract_observation_sentiments_accepts_configured_confidence_boundary(
    session_factory, monkeypatch
):
    from app.core.config import get_settings

    init_segment_ids(session_factory)
    monkeypatch.setenv("MIN_SENTIMENT_PHRASE_CONFIDENCE", "0.40")
    get_settings.cache_clear()
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        with session_factory() as db:
            llm = SentimentFakeLLM(
                sentiment_by_brand={
                    "杭州宋城": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="positive",
                                raw_phrase="体验很好",
                                normalized_phrase="体验很好",
                                evidence_text="杭州宋城体验很好",
                                confidence=0.40,
                            )
                        ]
                    ),
                    "竞品乐园": BrandSentimentPhrasesLLMOutput(items=[]),
                }
            )
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary == {
                "extracted_count": 2,
                "failed_count": 0,
                "skipped_count": 0,
                "llm_call_count": 2,
            }

        with session_factory() as db:
            phrases = list(
                db.execute(
                    select(BrandSentimentPhrase).where(
                        BrandSentimentPhrase.observation_brand_id
                        == seeded["target_brand_row_id"]
                    )
                )
                .scalars()
                .all()
            )
            assert len(phrases) == 1
            assert phrases[0].confidence == Decimal("0.40")
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


def test_extract_observation_sentiments_low_confidence_or_nondirected_fails_null(
    session_factory,
):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        with session_factory() as db:
            llm = SentimentFakeLLM(
                sentiment_by_brand={
                    "杭州宋城": BrandSentimentPhrasesLLMOutput(
                        items=[
                            BrandSentimentPhraseLLMItem(
                                sentiment="positive",
                                raw_phrase="很好",
                                normalized_phrase="很好",
                                evidence_text="杭州宋城体验很好",
                                confidence=0.2,
                            ),
                            BrandSentimentPhraseLLMItem(
                                sentiment="negative",
                                raw_phrase="很差",
                                normalized_phrase="很差",
                                evidence_text="整体体验很差",
                                confidence=0.9,
                            ),
                        ]
                    ),
                    "竞品乐园": BrandSentimentPhrasesLLMOutput(items=[]),
                },
            )
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["failed_count"] >= 1

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            assert target is not None
            assert target.sentiment_label is None
            state = db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.observation_id == seeded["observation_id"],
                    ObservationAnalysisState.observation_brand_id
                    == seeded["target_brand_row_id"],
                    ObservationAnalysisState.analyzer_code == "sentiment",
                )
            ).scalar_one()
            assert state.status == "failed"
    finally:
        shutdown_id_generator()


def test_extract_observation_sentiments_llm_failure_keeps_null(session_factory):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(db)

        with session_factory() as db:
            llm = SentimentFakeLLM(
                sentiment_by_brand={
                    "杭州宋城": "fail",
                    "竞品乐园": "fail",
                },
            )
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["failed_count"] == 2
            assert summary["extracted_count"] == 0

        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            competitor = db.get(ObservationBrand, seeded["competitor_brand_row_id"])
            assert target is not None and competitor is not None
            assert target.sentiment_label is None
            assert competitor.sentiment_label is None
    finally:
        shutdown_id_generator()


def test_sentiment_analysis_writes_only_observation_facts(session_factory):
    """run_analysis（含品牌情绪提取）只写 Observation 情感事实。

    情绪事实只走 Observation 情感路径（extract_observation_brand_sentiments_for_run
    → BrandSentimentPhrase / ObservationAnalysisState）；legacy 情绪表
    ORM 已物理删除（Task 6），写入结构上不可能落旧表。
    """
    from tests.geo_monitoring.observation_factories import create_fact_run

    init_segment_ids(session_factory)
    try:
        llm = SentimentFakeLLM(
            sentiment_by_brand={
                "目标品牌": BrandSentimentPhrasesLLMOutput(
                    items=[
                        BrandSentimentPhraseLLMItem(
                            sentiment="positive",
                            raw_phrase="视觉冲击力极强",
                            normalized_phrase="视觉冲击力强",
                            evidence_text="目标品牌视觉冲击力极强",
                            confidence=0.92,
                        )
                    ]
                ),
                "竞品B": BrandSentimentPhrasesLLMOutput(items=[]),
            },
        )
        with session_factory() as db:
            seeded = create_fact_run(db, with_sentiment=True)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert result["analysis_status"] == "completed"
        assert any(
            call.template_key == "extract_brand_sentiment_phrases" for call in llm.calls
        )

        with session_factory() as db:
            from app.geo_monitoring import models as _m
            from app.geo_monitoring.services import analysis as _a

            assert not hasattr(_m, "BrandSentimentExtraction")
            assert not hasattr(_m, "BrandSentimentPhrase")
            assert not hasattr(_a, "PlatformAnalysis")
    finally:
        shutdown_id_generator()


# ---------------------------------------------------------------------------
# Task 15: ObservationScope + Metric Engine sentiment query cutover
# ---------------------------------------------------------------------------

from datetime import datetime as _dt_bs
from decimal import Decimal as _Decimal_bs

from sqlalchemy import select as _select_bs

from app.core.id_generator_runtime import next_segment_id as _next_id_bs
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION as _CFS_bs,
    CURRENT_METRIC_VERSION as _CMV_bs,
    CURRENT_NORMALIZATION_VERSION as _CNV_bs,
    Observation as _Obs_bs,
    ObservationAnalysisState as _State_bs,
    ObservationBrand as _ObsBrand_bs,
    BrandSentimentPhrase as _Phrase_bs,
    RunBrandScope as _RBS_bs,
)
from app.geo_monitoring.services.brand_sentiment import (
    CURRENT_SENTIMENT_ANALYSIS_VERSION as _CSAV_bs,
)
from app.geo_monitoring.repositories import brand_facts as _bf_bs
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables as _eft_bs,
    init_segment_ids as _isi_bs,
)

_SIX_OUTCOMES = (
    "positive",
    "neutral",
    "negative",
    "mixed",
    "not_mentioned",
    "unavailable",
)


def _seed_observation_sentiment_project(session_factory) -> dict:
    """Ten brand_directed outcomes 2/1/2/2/1/2 + running + incompatible version run."""
    with session_factory() as db:
        _eft_bs(db)
        db.commit()
    _isi_bs(session_factory)
    with session_factory() as db:
        _eft_bs(db)
        project = MonitorProject(
            project_name="task15-sentiment-obs",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="杭州宋城",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品乐园",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="t15-sent",
            version_no="v1",
            status="active",
            prompt_count=10,
        )
        db.add(prompt_set)
        db.flush()
        prompts = []
        for index in range(10):
            prompts.append(
                Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=f"s{index+1}",
                    prompt_text="杭州宋城怎么样？",
                    contains_brand=True,
                    enabled=True,
                    sort_order=index,
                )
            )
        db.add_all(prompts)
        db.flush()
        existing = db.execute(
            _select_bs(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="通义",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
            db.flush()

        day = _dt_bs(2026, 7, 16, 10, 0, 0)
        run = MonitorRun(
            run_no="T15-SENT-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=_CNV_bs,
            metric_version=_CMV_bs,
            fact_schema_version=_CFS_bs,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=10,
            expected_query_count=10,
            succeeded_tasks=10,
            valid_answer_count=10,
        )
        db.add(run)
        db.flush()
        scopes = _bf_bs.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")

        plan = [
            "positive",
            "positive",
            "neutral",
            "negative",
            "negative",
            "mixed",
            "mixed",
            "not_mentioned",
            "unavailable",
            "unavailable",
        ]
        for index, outcome in enumerate(plan):
            obs = _Obs_bs(
                id=_next_id_bs(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompts[index].id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=f"sent-{outcome}",
                normalized_text=f"sent-{outcome}",
                normalization_version=_CNV_bs,
                collected_at=day,
            )
            db.add(obs)
            db.flush()
            if outcome == "unavailable":
                db.add(
                    _State_bs(
                        id=_next_id_bs(),
                        observation_id=obs.id,
                        observation_brand_id=None,
                        analyzer_code="brand",
                        status="failed",
                        analysis_version=_CNV_bs,
                    )
                )
                continue
            db.add(
                _State_bs(
                    id=_next_id_bs(),
                    observation_id=obs.id,
                    observation_brand_id=None,
                    analyzer_code="brand",
                    status="success",
                    analysis_version=_CNV_bs,
                )
            )
            if outcome == "not_mentioned":
                db.add(
                    _ObsBrand_bs(
                        id=_next_id_bs(),
                        observation_id=obs.id,
                        run_brand_scope_id=target_scope.id,
                        is_mentioned=False,
                        mention_count=0,
                        analysis_version=_CSAV_bs,
                    )
                )
                continue
            brand_row = _ObsBrand_bs(
                id=_next_id_bs(),
                observation_id=obs.id,
                run_brand_scope_id=target_scope.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                sentiment_label=outcome,
                analysis_version=_CSAV_bs,
            )
            db.add(brand_row)
            db.flush()
            db.add(
                _State_bs(
                    id=_next_id_bs(),
                    observation_id=obs.id,
                    observation_brand_id=brand_row.id,
                    analyzer_code="sentiment",
                    status="success",
                    analysis_version=_CSAV_bs,
                )
            )
            # phrases for cloud API（neutral 也建短语；Provider 风格行 confidence=NULL）
            if outcome in {"positive", "negative", "neutral", "mixed"}:
                polarities = (
                    ("positive", "negative")
                    if outcome == "mixed"
                    else (outcome,)
                )
                for polarity in polarities:
                    db.add(
                        _Phrase_bs(
                            id=_next_id_bs(),
                            observation_brand_id=brand_row.id,
                            sentiment=polarity,
                            raw_phrase=f"原始{polarity}{index}",
                            normalized_phrase=f"归一{polarity}",
                            evidence_text=f"sent-{outcome}",
                            confidence=(
                                None
                                if polarity == "neutral"
                                else _Decimal_bs("0.9")
                            ),
                            extraction_version=_CSAV_bs,
                        )
                    )

        # running run must stay invisible
        running = MonitorRun(
            run_no="T15-SENT-RUNNING",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=_CNV_bs,
            metric_version=_CMV_bs,
            fact_schema_version=_CFS_bs,
            fact_integrity_status="pending",
            platform_codes=["qwen"],
            status="analyzing",
            collection_status="completed",
            analysis_status="running",
            completed_at=day.replace(hour=20),
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(running)
        db.flush()
        obs_r = _Obs_bs(
            id=_next_id_bs(),
            project_id=project.id,
            run_id=running.id,
            prompt_id=prompts[0].id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="running-sent",
            normalized_text="running-sent",
            normalization_version=_CNV_bs,
            collected_at=day,
        )
        db.add(obs_r)

        # incompatible sentiment version cohort (different metric_version)
        incompatible = MonitorRun(
            run_no="T15-SENT-INCOMPAT",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            collection_source="official",
            normalization_version=_CNV_bs,
            metric_version=_CMV_bs + 99,
            fact_schema_version=_CFS_bs,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day.replace(hour=8),
            finished_at=day.replace(hour=8),
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(incompatible)
        db.flush()
        scopes_i = _bf_bs.freeze_run_brand_scope(db, incompatible)
        target_i = next(s for s in scopes_i if s.brand_role == "target")
        obs_i = _Obs_bs(
            id=_next_id_bs(),
            project_id=project.id,
            run_id=incompatible.id,
            prompt_id=prompts[0].id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="incompat",
            normalized_text="incompat",
            normalization_version=_CNV_bs,
            collected_at=day,
        )
        db.add(obs_i)
        db.flush()
        db.add(
            _State_bs(
                id=_next_id_bs(),
                observation_id=obs_i.id,
                observation_brand_id=None,
                analyzer_code="brand",
                status="success",
                analysis_version=_CNV_bs,
            )
        )
        brand_i = _ObsBrand_bs(
            id=_next_id_bs(),
            observation_id=obs_i.id,
            run_brand_scope_id=target_i.id,
            is_mentioned=True,
            mention_count=1,
            sentiment_label="positive",
            analysis_version=_CNV_bs,
        )
        db.add(brand_i)
        db.flush()
        db.add(
            _State_bs(
                id=_next_id_bs(),
                observation_id=obs_i.id,
                observation_brand_id=brand_i.id,
                analyzer_code="sentiment",
                status="success",
                analysis_version=_CNV_bs,
            )
        )

        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "incompatible_run_id": incompatible.id,
            "running_run_id": running.id,
            "target_brand_id": target.id,
        }


def test_sentiment_six_outcomes_share_fixed_denominator_observation(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_id"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert sum(data[code]["numerator"] for code in _SIX_OUTCOMES) == data[
        "brand_directed_answer_count"
    ]
    assert data["brand_directed_answer_count"] == 10
    assert data["sentiment_unavailable_rate"] != "0"
    assert data["unavailable"]["numerator"] == 2
    # 六类仍用品牌导向分母 10；presence 改用实际提及目标品牌的 7 条回答。
    assert data["sentiment_positive_presence_rate"] == "0.5714"
    assert data["sentiment_negative_presence_rate"] == "0.5714"
    assert data["presence_sample"] == {
        "sample_scope": "target_brand_mentioned_valid",
        "metric_version": 2,
        "mentioned_answer_count": 7,
        "analyzed_answer_count": 7,
        "unavailable_answer_count": 0,
        "coverage_rate": "1.0000",
        "brand_analysis_coverage_rate": "0.8000",
        "data_status": "incomplete",
    }


def test_sentiment_failure_not_rewritten_as_neutral_observation(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={"project_id": seeded["project_id"], "run_id": seeded["run_id"]},
    )
    data = response.json()["data"]
    assert data["neutral"]["numerator"] == 1
    assert data["unavailable"]["numerator"] == 2
    assert data["neutral"]["numerator"] + data["unavailable"]["numerator"] == 3


def test_sentiment_running_and_incompatible_excluded_observation(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-16T00:00:00+00:00",
            "end_at": "2026-07-16T23:59:59+00:00",
        },
    )
    data = response.json()["data"]
    run_ids = set((data.get("data_scope") or {}).get("run_ids") or [])
    assert seeded["run_id"] in run_ids
    assert seeded["running_run_id"] not in run_ids
    assert seeded["incompatible_run_id"] not in run_ids
    assert data["brand_directed_answer_count"] == 10


def test_sentiment_phrases_read_observation_facts(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_id"],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0, body
    phrases = {item["normalized_phrase"] for item in body["data"]["items"]}
    assert "归一positive" in phrases or "归一negative" in phrases
    assert body["data"]["total"] >= 1


def test_sentiment_phrases_latest_seen_at_is_max_collected_at(client, session_factory):
    """latest_seen_at 应取同组短语观测的最大 collected_at（schema 重构回归）。"""
    seeded = _seed_observation_sentiment_project(session_factory)
    with session_factory() as db:
        rows = list(
            db.execute(
                select(Observation)
                .where(
                    Observation.run_id == seeded["run_id"],
                    Observation.raw_text == "sent-positive",
                )
                .order_by(Observation.id)
            ).scalars()
        )
        assert len(rows) >= 2
        rows[0].collected_at = _dt_bs(2026, 7, 16, 9, 0, 0)
        rows[1].collected_at = _dt_bs(2026, 7, 16, 11, 30, 0)
        db.commit()

    response = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_id"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    positive = next(
        item
        for item in body["data"]["items"]
        if item["sentiment"] == "positive"
        and item["normalized_phrase"] == "归一positive"
    )
    assert positive["latest_seen_at"] is not None
    # 出参必须归一化为 UTC Z；SQLite 下 naive 写入值视为已按 UTC 存储
    assert positive["latest_seen_at"].endswith("Z"), positive["latest_seen_at"]
    assert (
        _dt_bs.fromisoformat(positive["latest_seen_at"]).replace(tzinfo=None)
        == _dt_bs(2026, 7, 16, 11, 30, 0)
    )


def test_sentiment_scope_rejects_naive_time_bounds(client, session_factory):
    """时间筛选必须带时区偏移，裸时间（无 tzinfo）返回 422。"""
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-16T00:00:00",
            "end_at": "2026-07-16T23:59:59",
        },
    )
    assert response.json()["code"] == 422
    assert "时区" in response.json()["message"]


def test_sentiment_data_scope_echoes_normalized_utc(client, session_factory):
    """data_scope 回显的 start_at/end_at 必须归一化为 UTC Z，不回显原偏移。"""
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-16T00:00:00+08:00",
            "end_at": "2026-07-17T00:00:00+08:00",
        },
    )
    assert response.status_code == 200, response.text
    data_scope = response.json()["data"]["data_scope"]
    assert data_scope["start_at"] == "2026-07-15T16:00:00Z"
    assert data_scope["end_at"] == "2026-07-16T16:00:00Z"


def test_sentiment_trend_daily_presence_observation(client, session_factory):
    """Trend series must expose daily presence rates from Metric Engine."""
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-16T00:00:00+00:00",
            "end_at": "2026-07-16T23:59:59+00:00",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    items = body["data"]["items"]
    assert len(items) >= 1
    day = next(item for item in items if item["date"] == "2026-07-16")
    assert day["positive_rate"] == "0.5714"
    assert day["negative_rate"] == "0.5714"
    assert day["presence_sample"]["mentioned_answer_count"] == 7
    assert day["presence_sample"]["metric_version"] == 2
    assert day["presence_sample"]["data_status"] == "incomplete"
    run_ids = set((body["data"].get("data_scope") or {}).get("run_ids") or [])
    assert seeded["run_id"] in run_ids
    assert seeded["running_run_id"] not in run_ids
    assert seeded["incompatible_run_id"] not in run_ids


def _seed_presence_project(
    session_factory,
    cases: list[dict[str, Any]],
    *,
    run_count: int = 1,
    prompts_contains_brand: bool = False,
) -> dict:
    """Seed natural-prompt observations that mention the target brand.

    Each case controls one Observation and its frozen facts. All observations
    live in the same local business day so overview/trend scopes converge.
    """
    with session_factory() as db:
        _eft_bs(db)
        db.commit()
    _isi_bs(session_factory)

    with session_factory() as db:
        _eft_bs(db)
        project = MonitorProject(
            project_name="presence-mentioned-sample",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="杭州宋城",
            brand_type="target",
            status="active",
        )
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品乐园",
            brand_type="competitor",
            status="active",
        )
        db.add_all([target, competitor])
        db.flush()

        prompt_count = 12
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="presence-mentioned",
            version_no="v1",
            status="active",
            prompt_count=prompt_count,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{index + 1:02d}",
                prompt_text=f"自然推荐问题 {index + 1}",
                contains_brand=prompts_contains_brand,
                enabled=True,
                sort_order=index,
            )
            for index in range(prompt_count)
        ]
        db.add_all(prompts)
        db.flush()

        platform_codes = sorted(
            {str(case.get("platform", "qwen")) for case in cases} or {"qwen"}
        )
        for platform_code in platform_codes:
            existing = db.execute(
                _select_bs(AIPlatform).where(
                    AIPlatform.platform_code == platform_code
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=platform_code,
                        platform_name=platform_code,
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
                db.flush()

        day = _dt_bs(2026, 7, 18, 10, 0, 0)
        runs: list[MonitorRun] = []
        scopes_by_run: dict[int, dict[str, Any]] = {}
        for index in range(run_count):
            run = MonitorRun(
                run_no=f"PRESENCE-{project.id}-{index + 1}",
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                collection_source="official",
                normalization_version=_CNV_bs,
                metric_version=_CMV_bs,
                fact_schema_version=_CFS_bs,
                fact_integrity_status="passed",
                platform_codes=platform_codes,
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                completed_at=day.replace(minute=index + 1),
                finished_at=day.replace(minute=index + 1),
                total_tasks=prompt_count,
                expected_query_count=prompt_count,
                succeeded_tasks=prompt_count,
                valid_answer_count=prompt_count,
            )
            db.add(run)
            db.flush()
            scopes = _bf_bs.freeze_run_brand_scope(db, run)
            scopes_by_run[run.id] = {
                scope.brand_role: scope for scope in scopes
            }
            runs.append(run)

        for case in cases:
            run = runs[int(case.get("run", 0))]
            prompt = prompts[int(case.get("prompt", 0))]
            status = str(case.get("status", "success"))
            is_valid = bool(case.get("is_valid", True))
            obs = _Obs_bs(
                id=_next_id_bs(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=str(case.get("platform", "qwen")),
                status=status,
                is_valid=is_valid,
                contains_brand=bool(case.get("contains_brand", False)),
                raw_text=f"presence-{prompt.prompt_code}-{run.id}",
                normalized_text=(
                    f"presence-{prompt.prompt_code}-{run.id}"
                    if status == "success"
                    else None
                ),
                normalization_version=_CNV_bs,
                collected_at=day,
            )
            db.add(obs)
            db.flush()
            if status != "success" or not is_valid:
                continue

            brand_status = str(case.get("brand_status", "success"))
            db.add(
                _State_bs(
                    id=_next_id_bs(),
                    observation_id=obs.id,
                    observation_brand_id=None,
                    analyzer_code="brand",
                    status=brand_status,
                    analysis_version=_CNV_bs,
                )
            )
            if brand_status != "success":
                continue

            mentioned = case.get("mentioned", True)
            if mentioned is None:
                continue
            brand_row = _ObsBrand_bs(
                id=_next_id_bs(),
                observation_id=obs.id,
                run_brand_scope_id=scopes_by_run[run.id]["target"].id,
                is_mentioned=bool(mentioned),
                mention_count=int(case.get("mention_count", 1)) if mentioned else 0,
                first_position=0 if mentioned else None,
                rank_no=1 if mentioned else None,
                sentiment_label=case.get("label"),
                analysis_version=_CSAV_bs,
            )
            db.add(brand_row)
            db.flush()
            sentiment_status = case.get("sentiment_status")
            if sentiment_status is None and case.get("label") is not None:
                sentiment_status = "success"
            if mentioned and sentiment_status is not None:
                db.add(
                    _State_bs(
                        id=_next_id_bs(),
                        observation_id=obs.id,
                        observation_brand_id=brand_row.id,
                        analyzer_code="sentiment",
                        status=str(sentiment_status),
                        analysis_version=_CSAV_bs,
                    )
                )
            if case.get("competitor_mentioned"):
                db.add(
                    _ObsBrand_bs(
                        id=_next_id_bs(),
                        observation_id=obs.id,
                        run_brand_scope_id=scopes_by_run[run.id]["competitor"].id,
                        is_mentioned=True,
                        mention_count=1,
                        analysis_version=_CSAV_bs,
                    )
                )
            for polarity in case.get("phrases", []):
                db.add(
                    _Phrase_bs(
                        id=_next_id_bs(),
                        observation_brand_id=brand_row.id,
                        sentiment=str(polarity),
                        raw_phrase=f"原始{polarity}",
                        normalized_phrase=f"归一{polarity}",
                        evidence_text=obs.raw_text,
                        confidence=None,
                        extraction_version=_CSAV_bs,
                    )
                )

        db.commit()
        return {
            "project_id": project.id,
            "run_ids": [run.id for run in runs],
            "target_brand_id": target.id,
            "prompt_ids": [prompt.id for prompt in prompts],
        }


def test_sentiment_presence_sample_natural_mentions_overview_and_trend(
    client, session_factory
):
    """全自然问题但实际提及目标品牌：出现率有值，旧顶层诊断仍可为空。"""
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "label": "positive"},
            {
                "prompt": 1,
                "label": "mixed",
                "mention_count": 9,
                "phrases": ["positive", "negative"],
            },
            {"prompt": 2, "label": "negative"},
            {"prompt": 3, "label": "neutral"},
            {"prompt": 4, "sentiment_status": "failed"},
            {"prompt": 5, "mentioned": False},
        ],
    )
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_ids"][0],
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["sentiment_positive_presence_rate"] == "0.4000"
    assert data["sentiment_negative_presence_rate"] == "0.4000"
    assert data["presence_sample"] == {
        "sample_scope": "target_brand_mentioned_valid",
        "metric_version": 2,
        "mentioned_answer_count": 5,
        "analyzed_answer_count": 4,
        "unavailable_answer_count": 1,
        "coverage_rate": "0.8000",
        "brand_analysis_coverage_rate": "1.0000",
        "data_status": "incomplete",
    }
    # 六类诊断仍为旧口径：无品牌导向样本。
    assert data["data_status"] == "unavailable"
    assert data["brand_directed_answer_count"] == 0
    assert data["sentiment_coverage_rate"] is None
    assert all(data[outcome]["numerator"] == 0 for outcome in _SIX_OUTCOMES)
    assert all(data[outcome]["denominator"] == 0 for outcome in _SIX_OUTCOMES)

    trend = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-18T00:00:00+00:00",
            "end_at": "2026-07-18T23:59:59+00:00",
        },
    )
    assert trend.status_code == 200, trend.text
    day = next(
        item
        for item in trend.json()["data"]["items"]
        if item["date"] == "2026-07-18"
    )
    assert day["positive_rate"] == "0.4000"
    assert day["negative_rate"] == "0.4000"
    assert day["presence_sample"] == data["presence_sample"]


def test_sentiment_presence_sample_complete_while_top_status_unavailable(
    client, session_factory
):
    """旧顶层状态 unavailable、新 presence complete、出现率有值可同时成立。"""
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "label": "positive"},
            {"prompt": 1, "label": "negative"},
            {"prompt": 2, "label": "mixed"},
            {"prompt": 3, "label": "neutral"},
        ],
    )
    data = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_ids"][0],
        },
    ).json()["data"]

    assert data["data_status"] == "unavailable"
    assert data["sentiment_coverage_rate"] is None
    assert data["sentiment_positive_presence_rate"] == "0.5000"
    assert data["sentiment_negative_presence_rate"] == "0.5000"
    assert data["presence_sample"]["data_status"] == "complete"
    assert data["presence_sample"]["mentioned_answer_count"] == 4
    assert data["presence_sample"]["analyzed_answer_count"] == 4
    assert data["presence_sample"]["unavailable_answer_count"] == 0
    assert data["presence_sample"]["coverage_rate"] == "1.0000"


def test_sentiment_presence_sample_all_unavailable_keeps_counts(
    client, session_factory
):
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "sentiment_status": "failed"},
            {"prompt": 1, "sentiment_status": "failed"},
            {"prompt": 2, "sentiment_status": None},
        ],
    )
    data = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_ids"][0],
        },
    ).json()["data"]

    assert data["sentiment_positive_presence_rate"] is None
    assert data["sentiment_negative_presence_rate"] is None
    assert data["presence_sample"] == {
        "sample_scope": "target_brand_mentioned_valid",
        "metric_version": 2,
        "mentioned_answer_count": 3,
        "analyzed_answer_count": 0,
        "unavailable_answer_count": 3,
        "coverage_rate": "0.0000",
        "brand_analysis_coverage_rate": "1.0000",
        "data_status": "unavailable",
    }


def test_sentiment_presence_sample_all_neutral_is_complete_zero(
    client, session_factory
):
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "label": "neutral"},
            {"prompt": 1, "label": "neutral"},
        ],
    )
    data = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_ids"][0],
        },
    ).json()["data"]

    assert data["sentiment_positive_presence_rate"] == "0.0000"
    assert data["sentiment_negative_presence_rate"] == "0.0000"
    sample = data["presence_sample"]
    assert sample["mentioned_answer_count"] == 2
    assert sample["analyzed_answer_count"] == 2
    assert sample["unavailable_answer_count"] == 0
    assert sample["coverage_rate"] == "1.0000"
    assert sample["data_status"] == "complete"


def test_sentiment_presence_sample_precise_counts_for_d3_k1(
    client, session_factory
):
    """D=3、K=1：接口计数 3/1/2，覆盖率 "0.3333"，不从比率反推计数。"""
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "label": "positive"},
            {"prompt": 1, "sentiment_status": "failed"},
            {"prompt": 2, "sentiment_status": "failed"},
        ],
    )
    data = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_ids"][0],
        },
    ).json()["data"]

    assert data["sentiment_positive_presence_rate"] == "0.3333"
    assert data["sentiment_negative_presence_rate"] == "0.0000"
    sample = data["presence_sample"]
    assert sample["mentioned_answer_count"] == 3
    assert sample["analyzed_answer_count"] == 1
    assert sample["unavailable_answer_count"] == 2
    assert sample["coverage_rate"] == "0.3333"
    assert sample["data_status"] == "incomplete"


def test_sentiment_presence_sample_zero_mentions(client, session_factory):
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "mentioned": False},
            {"prompt": 1, "brand_status": "failed"},
            {
                "prompt": 2,
                "mentioned": False,
                "competitor_mentioned": True,
            },
        ],
    )
    data = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_ids"][0],
        },
    ).json()["data"]

    assert data["sentiment_positive_presence_rate"] is None
    assert data["sentiment_negative_presence_rate"] is None
    assert data["presence_sample"] == {
        "sample_scope": "target_brand_mentioned_valid",
        "metric_version": 2,
        "mentioned_answer_count": 0,
        "analyzed_answer_count": 0,
        "unavailable_answer_count": 0,
        "coverage_rate": None,
        "brand_analysis_coverage_rate": "0.6667",
        "data_status": "unavailable",
    }


def test_sentiment_presence_sample_filters_and_pooling(client, session_factory):
    seeded = _seed_presence_project(
        session_factory,
        [
            {"prompt": 0, "label": "positive", "run": 0, "platform": "qwen"},
            {"prompt": 1, "label": "negative", "run": 0, "platform": "qwen"},
            {"prompt": 0, "label": "neutral", "run": 1, "platform": "doubao"},
            {
                "prompt": 1,
                "sentiment_status": "failed",
                "run": 1,
                "platform": "doubao",
            },
        ],
        run_count=2,
    )
    common = {"project_id": seeded["project_id"]}

    full = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            **common,
            "start_at": "2026-07-18T00:00:00+00:00",
            "end_at": "2026-07-18T23:59:59+00:00",
        },
    ).json()["data"]
    assert full["sentiment_positive_presence_rate"] == "0.2500"
    assert full["sentiment_negative_presence_rate"] == "0.2500"
    assert full["presence_sample"]["mentioned_answer_count"] == 4
    assert full["presence_sample"]["analyzed_answer_count"] == 3
    assert full["presence_sample"]["unavailable_answer_count"] == 1
    assert full["presence_sample"]["coverage_rate"] == "0.7500"
    assert full["presence_sample"]["data_status"] == "incomplete"

    by_prompt = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            **common,
            "prompt_ids": [seeded["prompt_ids"][0]],
            "start_at": "2026-07-18T00:00:00+00:00",
            "end_at": "2026-07-18T23:59:59+00:00",
        },
    ).json()["data"]
    assert by_prompt["sentiment_positive_presence_rate"] == "0.5000"
    assert by_prompt["sentiment_negative_presence_rate"] == "0.0000"
    assert by_prompt["presence_sample"]["mentioned_answer_count"] == 2

    by_platform = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={
            **common,
            "platform_codes": ["qwen"],
            "start_at": "2026-07-18T00:00:00+00:00",
            "end_at": "2026-07-18T23:59:59+00:00",
        },
    ).json()["data"]
    assert by_platform["sentiment_positive_presence_rate"] == "0.5000"
    assert by_platform["sentiment_negative_presence_rate"] == "0.5000"
    assert by_platform["presence_sample"]["mentioned_answer_count"] == 2

    by_run = client.get(
        "/api/geo-monitoring/brand-sentiment/overview",
        params={**common, "run_id": seeded["run_ids"][1]},
    ).json()["data"]
    assert by_run["sentiment_positive_presence_rate"] == "0.0000"
    assert by_run["sentiment_negative_presence_rate"] == "0.0000"
    assert by_run["presence_sample"]["mentioned_answer_count"] == 2
    assert by_run["presence_sample"]["analyzed_answer_count"] == 1
    assert by_run["presence_sample"]["coverage_rate"] == "0.5000"
    assert by_run["presence_sample"]["data_status"] == "incomplete"


def test_sentiment_phrase_answers_observation_id_drill(client, session_factory):
    """Answers drill returns 12-digit Observation id + Observation text."""
    seeded = _seed_observation_sentiment_project(session_factory)
    phrases = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_id"],
            "page": 1,
            "page_size": 1,
        },
    ).json()["data"]
    assert phrases["total"] >= 2
    assert len(phrases["items"]) == 1
    phrase = phrases["items"][0]["normalized_phrase"]

    response = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases/answers",
        params={
            "project_id": seeded["project_id"],
            "normalized_phrase": [phrase],
            "run_id": seeded["run_id"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["total"] >= 1
    item = body["data"]["items"][0]
    answer_id = item["answer_id"]
    assert isinstance(answer_id, int)
    assert len(str(answer_id)) == 12
    assert item["answer_text"]
    assert str(item["answer_text"]).startswith("sent-")
    assert item["normalized_phrase"] == phrase
    # run_completed_at 出参必须归一化为 UTC Z（seed 的 Run 均为终态）
    assert item["run_completed_at"] is not None
    assert item["run_completed_at"].endswith("Z"), item["run_completed_at"]


def test_sentiment_filters_include_neutral(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/filters",
        params={"project_id": seeded["project_id"]},
    )
    assert response.status_code == 200, response.text
    filters = response.json()["data"]
    assert {item["value"] for item in filters["sentiments"]} == {
        "positive",
        "negative",
        "neutral",
    }


def test_sentiment_cloud_default_includes_neutral(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={"project_id": seeded["project_id"], "run_id": seeded["run_id"]},
    )
    assert response.status_code == 200, response.text
    cloud = response.json()["data"]
    sentiments = {item["sentiment"] for item in cloud["items"]}
    assert "neutral" in sentiments
    # 默认不筛选时返回三种情感方向
    assert sentiments == {"positive", "negative", "neutral"}


def test_sentiment_neutral_filter_accepted_and_mixed_rejected(client, session_factory):
    seeded = _seed_observation_sentiment_project(session_factory)

    response = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_id"],
            "sentiment": "neutral",
        },
    )
    assert response.status_code == 200, response.text
    items = response.json()["data"]["items"]
    assert items and all(item["sentiment"] == "neutral" for item in items)

    bad = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "run_id": seeded["run_id"],
            "sentiment": "mixed",
        },
    )
    assert bad.status_code == 400
    assert "sentiment" in bad.json()["message"]


def test_sentiment_phrase_answers_nullable_confidence(client, session_factory):
    """下钻 confidence：Provider 行为 null，LLM 行仍为 decimal 字符串。"""
    seeded = _seed_observation_sentiment_project(session_factory)
    for normalized, expected_confidence in (
        ("归一neutral", None),
        ("归一positive", "0.9000"),
    ):
        response = client.get(
            "/api/geo-monitoring/brand-sentiment/phrases/answers",
            params={
                "project_id": seeded["project_id"],
                "normalized_phrase": [normalized],
                "run_id": seeded["run_id"],
            },
        )
        assert response.status_code == 200, response.text
        item = response.json()["data"]["items"][0]
        assert item["normalized_phrase"] == normalized
        if expected_confidence is None:
            assert item["confidence"] is None
        else:
            assert item["confidence"] == expected_confidence


def _sentiment_by_brand_for_multi_observation() -> dict[str, BrandSentimentPhrasesLLMOutput]:
    """多 Observation 测试用：目标/竞品各返回与种子文本匹配的短语。"""
    return {
        "杭州宋城": BrandSentimentPhrasesLLMOutput(
            items=[
                BrandSentimentPhraseLLMItem(
                    sentiment="positive",
                    raw_phrase="体验很好",
                    normalized_phrase="体验很好",
                    evidence_text="杭州宋城体验很好",
                    confidence=0.91,
                )
            ]
        ),
        "竞品乐园": BrandSentimentPhrasesLLMOutput(
            items=[
                BrandSentimentPhraseLLMItem(
                    sentiment="negative",
                    raw_phrase="服务很差",
                    normalized_phrase="服务很差",
                    evidence_text="竞品乐园服务很差",
                    confidence=0.88,
                )
            ]
        ),
    }


class _ConcurrentSentimentLLM(SentimentFakeLLM):
    """统计情感调用并发峰值；调用内可注入固定延迟制造调度窗口。"""

    def __init__(self, *, delay_ticks: int = 1, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.delay_ticks = delay_ticks
        self.active_calls = 0
        self.max_active_calls = 0

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.active_calls += 1
        self.max_active_calls = max(self.max_active_calls, self.active_calls)
        try:
            for _ in range(self.delay_ticks):
                await asyncio.sleep(0)
            return await super().generate_structured(request)
        finally:
            self.active_calls -= 1


def _seed_multi_observation_sentiment_run(db, *, observation_count: int = 4) -> dict:
    """同一 run 下多个 Observation，每个均提及目标与竞品品牌（2 个 job/条）。"""
    seeded = _seed_fact_sentiment_observation(db)
    prompt_set_id = db.get(MonitorRun, seeded["run_id"]).prompt_set_id
    for index in range(1, observation_count):
        prompt = Prompt(
            prompt_set_id=prompt_set_id,
            prompt_code=f"sf{index + 1}",
            prompt_text="文旅推荐",
            contains_brand=False,
            enabled=True,
            sort_order=index,
        )
        db.add(prompt)
        db.flush()
        text = f"第{index}条回答：杭州宋城体验很好，竞品乐园服务很差。"
        observation = Observation(
            id=next_segment_id(),
            project_id=seeded["project_id"],
            run_id=seeded["run_id"],
            prompt_id=prompt.id,
            platform_code="sent_fact",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=text,
            normalized_text=text,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        db.flush()
        for scope in seeded["scopes_by_brand"].values():
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    run_brand_scope_id=scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                    rank_no=1,
                    rank_source="local",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
    db.commit()
    return seeded


def test_sentiment_jobs_run_concurrently(session_factory):
    """多个 ObservationBrand 的情感 job 必须受控并行执行。"""
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_multi_observation_sentiment_run(db, observation_count=4)

        with session_factory() as db:
            llm = _ConcurrentSentimentLLM(delay_ticks=4, sentiment_by_brand=_sentiment_by_brand_for_multi_observation())
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["extracted_count"] == 8
            assert summary["failed_count"] == 0
            assert llm.max_active_calls >= 2, "情感 job 必须跨品牌并行执行"
    finally:
        shutdown_id_generator()


def test_sentiment_job_materialization_has_bounded_select_count(session_factory):
    """情感 job 物化读查询有固定上界，不随 Observation 数线性增长。"""
    import asyncio
    from contextlib import contextmanager

    from sqlalchemy import event

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_multi_observation_sentiment_run(db, observation_count=4)

        with session_factory() as db:
            engine = db.get_bind()
            counter = SimpleNamespace(count=0)

            def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
                sql = str(statement).lstrip().lower()
                if sql.startswith(("select", "with")):
                    counter.count += 1

            event.listen(engine, "before_cursor_execute", _before)
            try:
                llm = SentimentFakeLLM(sentiment_by_brand=_sentiment_by_brand_for_multi_observation())
                _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            finally:
                event.remove(engine, "before_cursor_execute", _before)

            # 契约：物化读查询固定上界（不随 Observation 数线性增长）+
            # 每 job 写前 execution token 校验（fencing，审核 P1-1：接管发生在
            # LLM await 期间时旧 worker 不得覆盖新执行的情感事实）。8 个 job
            # = 8 次单行 PK 锁读；物化部分仍为固定 ~8。
            job_count = 4 * 2  # 4 条 Observation × 目标/竞品 2 brand/job
            assert counter.count <= 8 + job_count, (
                f"情感 job 物化读查询过多: {counter.count}"
            )
    finally:
        shutdown_id_generator()


def test_sentiment_jobs_do_not_share_database_session(session_factory):
    """并发情感 job 的 LLM await 期间不得持有任何 DB 事务。"""
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_multi_observation_sentiment_run(db, observation_count=4)

        with session_factory() as db:
            llm = SentimentFakeLLM(assert_db_idle=db, sentiment_by_brand=_sentiment_by_brand_for_multi_observation())
            # 先制造一次读，确保若未结束事务则 in_transaction 为真
            db.execute(select(ObservationBrand).limit(1)).scalars().first()
            assert db.in_transaction()
            _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert llm.calls
            assert llm.llm_saw_open_transaction is False
    finally:
        shutdown_id_generator()


def test_sentiment_concurrency_one_runs_serially(session_factory, monkeypatch):
    """ANALYSIS_LLM_MAX_CONCURRENCY=1 时情感 job 严格串行。"""
    init_segment_ids(session_factory)
    monkeypatch.setenv("ANALYSIS_LLM_MAX_CONCURRENCY", "1")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        with session_factory() as db:
            seeded = _seed_multi_observation_sentiment_run(db, observation_count=4)

        with session_factory() as db:
            llm = _ConcurrentSentimentLLM(delay_ticks=2, sentiment_by_brand=_sentiment_by_brand_for_multi_observation())
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["extracted_count"] == 8
            assert llm.max_active_calls == 1
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


def test_sentiment_jobs_keep_logical_llm_call_count(session_factory):
    """并行化不改变情感 job 的逻辑 LLM 调用次数（每品牌 job 一次）。"""
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_multi_observation_sentiment_run(db, observation_count=4)

        with session_factory() as db:
            llm = SentimentFakeLLM(sentiment_by_brand=_sentiment_by_brand_for_multi_observation())
            summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
            assert summary["extracted_count"] == 8
            assert summary["failed_count"] == 0
            assert len(llm.calls) == 8
    finally:
        shutdown_id_generator()
