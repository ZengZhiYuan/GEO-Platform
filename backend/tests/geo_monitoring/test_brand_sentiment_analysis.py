"""品牌情绪分析：匹配、提取链路、指标与 API。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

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
    InsightSummaryOutput,
    RecommendationIntent,
    RecommendationIntentOutput,
    RiskAssessmentOutput,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    Brand,
    BrandAlias,
    BrandSentimentExtraction,
    BrandSentimentPhrase,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationSentimentPhrase,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.analysis import MetricSnapshot, run_analysis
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


def _risk_payload() -> dict[str, Any]:
    return {
        "level": "low",
        "topics": ["visibility"],
        "summary": "风险可控。",
    }


def _insight_payload() -> dict[str, Any]:
    return {
        "platform_summary": "表现稳定。",
        "key_gaps": ["可见度可提升"],
        "suggestions": [
            {
                "priority": "P1",
                "title": "加强内容",
                "detail": "补充权威信源。",
            }
        ],
    }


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
        if platform_code in self.fail_platforms and request.template_key in {
            "classify_recommendation",
            "assess_risk",
            "generate_insights",
        }:
            return AgentLLMFailure(
                error_code="provider_error",
                error_message="platform llm failed",
                prompt_version="1.0.0",
                input_metadata={"platform_code": platform_code},
                raw_text=None,
                repair_attempted=False,
            )

        if request.template_key == "classify_recommendation":
            parsed: Any = RecommendationIntentOutput(
                intent=RecommendationIntent.RECOMMEND,
                confidence=0.85,
                evidence="明确推荐目标品牌。",
            )
        elif request.template_key == "assess_risk":
            parsed = RiskAssessmentOutput.model_validate(_risk_payload())
        elif request.template_key == "generate_insights":
            parsed = InsightSummaryOutput.model_validate(_insight_payload())
        elif request.template_key == "classify_domain_source_types":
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


def _seed_sentiment_run(
    db,
    *,
    platforms: tuple[str, ...] = ("qwen",),
    prompt_text: str = "宋城演艺怎么样？",
    prompt_type: str = "brand_sentiment",
    answer_text: str = "这场演出的视觉冲击力极强，舞台效果很震撼，但价格偏高。",
    brand_name: str = "宋城演艺",
    alias_name: str | None = "千古情",
    alias_enabled: bool = True,
    run_no: str = "RUN-SENTIMENT-1",
    completed_at: datetime | None = None,
    contains_brand_snapshot: bool = True,
) -> dict[str, Any]:
    project = MonitorProject(
        project_name="情绪分析测试",
        status="active",
        official_domain="example.com",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name=brand_name,
        brand_type="target",
        status="active",
    )
    db.add(target)
    db.flush()
    if alias_name is not None:
        db.add(
            BrandAlias(
                brand_id=target.id,
                alias_name=alias_name,
                match_mode="contains",
                enabled=alias_enabled,
            )
        )

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="情绪集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="s1",
        prompt_text=prompt_text,
        prompt_type=prompt_type,
        contains_brand=contains_brand_snapshot,
    )
    db.add(prompt)
    db.flush()

    for code in platforms:
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == code)
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
            )

    finished = completed_at or datetime(2026, 7, 20, 12, 0, 0)
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        completed_at=finished,
        finished_at=finished,
    )
    db.add(run)
    db.flush()

    answer_ids: list[int] = []
    for platform_code in platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"sentiment-{run.id}-{platform_code}",
            status="success",
            completed_at=finished,
            finished_at=finished,
            request_json={"contains_brand": contains_brand_snapshot},
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code=platform_code,
            prompt_id=prompt.id,
            raw_text=answer_text,
            normalized_text=answer_text,
            model_name=f"{platform_code}-model",
            collected_at=finished,
        )
        db.add(answer)
        db.flush()
        answer_ids.append(answer.id)
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=target.id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
            )
        )

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "prompt_id": prompt.id,
        "platforms": platforms,
        "answer_ids": answer_ids,
        "completed_at": finished,
    }


def test_false_run_snapshot_skips_without_runtime_prompt_matching(session_factory):
    """Prompt 文本含品牌但 Run 快照为 false：不调用情感 LLM，写 skipped。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="宋城演艺怎么样？",
            alias_name=None,
            contains_brand_snapshot=False,
        )

    llm = SentimentFakeLLM()
    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "completed"
    assert not any(
        c.template_key == "extract_brand_sentiment_phrases" for c in llm.calls
    )
    with session_factory() as db:
        extractions = list(
            db.execute(
                select(BrandSentimentExtraction).where(
                    BrandSentimentExtraction.run_id == seeded["run_id"]
                )
            )
            .scalars()
            .all()
        )
        assert len(extractions) == 1
        assert extractions[0].status == "skipped"
        assert extractions[0].matched_alias is None
        assert extractions[0].positive_phrase_count == 0
        assert extractions[0].negative_phrase_count == 0
        assert extractions[0].error_message == "query_task_contains_brand_false"
        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.run_id == seeded["run_id"]
                )
            )
            .scalars()
            .all()
        )
        assert phrases == []


def test_true_run_snapshot_survives_later_target_alias_change(session_factory):
    """Run 快照为 true 后禁用/删除别名，仍应按快照进入情感 LLM。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="杭州千古情值不值得去？",
            brand_name="宋城演艺",
            alias_name="千古情",
            alias_enabled=True,
            contains_brand_snapshot=True,
        )
        alias = db.execute(
            select(BrandAlias).where(BrandAlias.brand_id == seeded["target_brand_id"])
        ).scalar_one()
        alias.enabled = False
        db.commit()

    llm = SentimentFakeLLM()
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    assert any(
        c.template_key == "extract_brand_sentiment_phrases" for c in llm.calls
    )
    with session_factory() as db:
        extraction = db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.run_id == seeded["run_id"]
            )
        ).scalar_one()
        assert extraction.status == "success"
        assert extraction.matched_alias is None


def test_missing_contains_brand_snapshot_fails_analysis_without_text_fallback(
    session_factory,
):
    """缺失 contains_brand 快照时分析入口失败，且不得文本回退。"""
    import pytest

    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="宋城演艺怎么样？",
            alias_name=None,
            contains_brand_snapshot=True,
        )
        for task in db.execute(
            select(QueryTask).where(QueryTask.run_id == seeded["run_id"])
        ).scalars():
            task.request_json = None
        db.commit()

    llm = SentimentFakeLLM()
    with session_factory() as db:
        with pytest.raises(ValueError) as exc:
            run_analysis(db, seeded["run_id"], llm_client=llm)
        message = str(exc.value)
        assert "contains_brand" in message
        assert "修复" in message or "历史" in message
    assert not any(
        c.template_key == "extract_brand_sentiment_phrases" for c in llm.calls
    )


def test_prompt_hit_brand_name_extracts_phrases(session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="宋城演艺怎么样？",
            alias_name=None,
        )
        answer_id = seeded["answer_ids"][0]

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强，舞台效果很震撼",
                confidence=0.92,
            ),
            BrandSentimentPhraseLLMItem(
                sentiment="negative",
                raw_phrase="价格偏高",
                normalized_phrase="价格偏高",
                evidence_text="但价格偏高",
                confidence=0.88,
            ),
            # 同回答重复归一短语应去重
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力很强",
                normalized_phrase="视觉冲击力强",
                evidence_text="舞台效果很震撼",
                confidence=0.80,
            ),
        ]
    )
    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "completed"
    assert any(c.template_key == "extract_brand_sentiment_phrases" for c in llm.calls)

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "completed"
        extractions = list(
            db.execute(
                select(BrandSentimentExtraction).where(
                    BrandSentimentExtraction.run_id == seeded["run_id"]
                )
            )
            .scalars()
            .all()
        )
        assert len(extractions) == 1
        assert extractions[0].status == "success"
        assert extractions[0].positive_phrase_count == 1
        assert extractions[0].negative_phrase_count == 1
        assert extractions[0].matched_alias is None

        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )
        assert len(phrases) == 2
        sentiments = {(p.sentiment, p.normalized_phrase) for p in phrases}
        assert sentiments == {
            ("positive", "视觉冲击力强"),
            ("negative", "价格偏高"),
        }

        pos = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_sentiment_positive_rate",
                MetricSnapshot.platform_code == "qwen",
            )
        ).scalar_one()
        neg = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_sentiment_negative_rate",
                MetricSnapshot.platform_code == "qwen",
            )
        ).scalar_one()
        assert pos.denominator == Decimal("1")
        assert pos.numerator == Decimal("1")
        assert neg.numerator == Decimal("1")
        assert pos.metric_json["evaluable_answer_count"] == 1
        assert pos.metric_json["positive_answer_count"] == 1
        assert pos.metric_json["negative_answer_count"] == 1


def test_prompt_hit_enabled_alias_enters_analysis(session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="杭州千古情值不值得去？",
            brand_name="宋城演艺",
            alias_name="千古情",
            alias_enabled=True,
        )

    llm = SentimentFakeLLM()
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        extraction = db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.run_id == seeded["run_id"]
            )
        ).scalar_one()
        assert extraction.status == "success"
        assert extraction.matched_alias is None


def test_false_snapshot_skips_even_when_prompt_text_misses_brand(session_factory):
    """快照为 false 时跳过；稳定错误码为 query_task_contains_brand_false。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="周边有什么好玩的？",
            alias_name=None,
            contains_brand_snapshot=False,
        )

    llm = SentimentFakeLLM()
    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "completed"
    assert not any(
        c.template_key == "extract_brand_sentiment_phrases" for c in llm.calls
    )
    with session_factory() as db:
        extractions = list(
            db.execute(
                select(BrandSentimentExtraction).where(
                    BrandSentimentExtraction.run_id == seeded["run_id"]
                )
            )
            .scalars()
            .all()
        )
        assert len(extractions) == 1
        assert extractions[0].status == "skipped"
        assert extractions[0].matched_alias is None
        assert extractions[0].positive_phrase_count == 0
        assert extractions[0].negative_phrase_count == 0
        assert extractions[0].error_message == "query_task_contains_brand_false"
        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.run_id == seeded["run_id"]
                )
            )
            .scalars()
            .all()
        )
        assert phrases == []


@pytest.mark.skip(reason="obsolete BrandSentimentExtraction/Answer seed after Task 15 Observation cutover; see Observation regressions test_sentiment_six_outcomes_share_fixed_denominator_observation / test_sentiment_phrases_read_observation_facts / test_sentiment_running_and_incompatible_excluded_observation")
def test_rerun_exception_clears_previous_phrases(session_factory, client):
    """先成功再异常重跑时必须清空旧短语，避免词云/趋势污染。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            alias_name=None,
            completed_at=datetime(2026, 7, 23, 12, 0, 0),
        )
        answer_id = seeded["answer_ids"][0]

    success_llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强",
                confidence=0.92,
            )
        ]
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=success_llm)

    with session_factory() as db:
        assert (
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )

    raise_llm = SentimentFakeLLM(sentiment_by_answer={answer_id: "raise"})
    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=raise_llm)

    assert result["analysis_status"] == "completed"
    with session_factory() as db:
        extraction = db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.answer_id == answer_id
            )
        ).scalar_one()
        assert extraction.status == "failed"
        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )
        assert phrases == []
        pos = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_sentiment_positive_rate",
                MetricSnapshot.platform_code == "qwen",
            )
        ).scalar_one()
        assert pos.numerator == Decimal("0")
        assert pos.denominator == Decimal("0")
        assert pos.metric_json["positive_answer_count"] == 0
        assert pos.metric_json["extraction_failed_count"] == 1

    phrases_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={"project_id": seeded["project_id"], "sentiment": "positive"},
    )
    assert phrases_resp.status_code == 200
    assert phrases_resp.json()["data"]["items"] == []

    trend_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-23T00:00:00",
            "end_at": "2026-07-23T23:59:59",
        },
    )
    assert trend_resp.status_code == 200
    items = trend_resp.json()["data"]["items"]
    assert items
    assert all(
        set(item.keys()) == {"date", "positive_rate", "negative_rate"} for item in items
    )
    assert all(item["positive_rate"] is None for item in items)
    assert all(item["negative_rate"] is None for item in items)


def test_invalid_evidence_text_fails_extraction(session_factory):
    """evidence_text 不在回答原文中时，该回答 extraction 记 failed 且不落短语。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(db, alias_name=None)
        answer_id = seeded["answer_ids"][0]

    llm = SentimentFakeLLM(
        sentiment_by_answer={
            answer_id: BrandSentimentPhrasesLLMOutput(
                items=[
                    BrandSentimentPhraseLLMItem(
                        sentiment="positive",
                        raw_phrase="体验极佳",
                        normalized_phrase="体验极佳",
                        evidence_text="这段文字完全不在回答里",
                        confidence=0.95,
                    )
                ]
            )
        }
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        extraction = db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.answer_id == answer_id
            )
        ).scalar_one()
        assert extraction.status == "failed"
        assert "evidence" in (extraction.error_message or "").lower()
        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )
        assert phrases == []


def test_empty_items_success_counts_denominator_only(session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(db, alias_name=None)
        answer_id = seeded["answer_ids"][0]

    llm = SentimentFakeLLM(
        sentiment_by_answer={
            answer_id: BrandSentimentPhrasesLLMOutput(items=[]),
        }
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        extraction = db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.answer_id == answer_id
            )
        ).scalar_one()
        assert extraction.status == "success"
        assert extraction.positive_phrase_count == 0
        assert extraction.negative_phrase_count == 0
        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )
        assert phrases == []
        pos = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_sentiment_positive_rate",
                MetricSnapshot.platform_code == "qwen",
            )
        ).scalar_one()
        assert pos.denominator == Decimal("1")
        assert pos.numerator == Decimal("0")
        assert pos.metric_value == Decimal("0")


def test_llm_failure_records_failed_without_changing_run_status(session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(db, alias_name=None)
        answer_id = seeded["answer_ids"][0]

    llm = SentimentFakeLLM(sentiment_by_answer={answer_id: "fail"})
    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "completed"
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "completed"
        extraction = db.execute(
            select(BrandSentimentExtraction).where(
                BrandSentimentExtraction.answer_id == answer_id
            )
        ).scalar_one()
        assert extraction.status == "failed"
        assert extraction.error_message
        phrases = list(
            db.execute(
                select(BrandSentimentPhrase).where(
                    BrandSentimentPhrase.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )
        assert phrases == []
        pos = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_sentiment_positive_rate",
                MetricSnapshot.platform_code == "qwen",
            )
        ).scalar_one_or_none()
        # 失败不计入分母；无成功提取时仍可写快照并标明 failed count
        assert pos is not None
        assert pos.denominator == Decimal("0")
        assert pos.metric_json["extraction_failed_count"] == 1
        assert pos.metric_value is None


def test_disabled_alias_with_false_snapshot_skips(session_factory):
    """Run 创建时别名已禁用对应快照 false，不进入情感提取。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            prompt_text="杭州千古情怎么样",
            brand_name="宋城演艺",
            alias_name="千古情",
            alias_enabled=False,
            contains_brand_snapshot=False,
        )

    llm = SentimentFakeLLM()
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    assert not any(
        c.template_key == "extract_brand_sentiment_phrases" for c in llm.calls
    )


@pytest.mark.skip(reason="obsolete BrandSentimentExtraction/Answer seed after Task 15 Observation cutover; see Observation regressions test_sentiment_six_outcomes_share_fixed_denominator_observation / test_sentiment_phrases_read_observation_facts / test_sentiment_running_and_incompatible_excluded_observation")
def test_trend_api_daily_latest_and_platform_aggregate(client, session_factory):
    day1 = datetime(2026, 7, 20, 10, 0, 0)
    day1_later = datetime(2026, 7, 20, 18, 0, 0)
    day2 = datetime(2026, 7, 21, 12, 0, 0)

    with session_factory() as db:
        first = _seed_sentiment_run(
            db,
            platforms=("qwen", "deepseek"),
            run_no="RUN-S-DAY1-A",
            completed_at=day1,
            alias_name=None,
        )
        project_id = first["project_id"]
        # 同日更晚的 run 应覆盖 day1
        later = _seed_sentiment_run_reuse_project(
            db,
            project_id=project_id,
            brand_id=first["target_brand_id"],
            platforms=("qwen", "deepseek"),
            run_no="RUN-S-DAY1-B",
            completed_at=day1_later,
            prompt_text="宋城演艺口碑如何",
        )
        day2_seed = _seed_sentiment_run_reuse_project(
            db,
            project_id=project_id,
            brand_id=first["target_brand_id"],
            platforms=("qwen", "deepseek"),
            run_no="RUN-S-DAY2",
            completed_at=day2,
            prompt_text="宋城演艺值得去吗",
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="体验很好",
                normalized_phrase="体验很好",
                evidence_text="整体体验很好",
                confidence=0.9,
            )
        ]
    )
    with session_factory() as db:
        # 旧 run 也分析，但趋势应取同日最新
        run_analysis(db, first["run_id"], llm_client=llm)
        run_analysis(db, later["run_id"], llm_client=llm)
        run_analysis(db, day2_seed["run_id"], llm_client=llm)

    response = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": project_id,
            "start_at": "2026-07-20T00:00:00",
            "end_at": "2026-07-21T23:59:59",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert "data_scope" in body["data"]
    items = body["data"]["items"]
    assert [item["date"] for item in items] == ["2026-07-20", "2026-07-21"]
    for item in items:
        assert set(item.keys()) == {"date", "positive_rate", "negative_rate"}
        assert item["positive_rate"] == "1.000000"
        assert item["negative_rate"] == "0.000000"


@pytest.mark.skip(reason="obsolete BrandSentimentExtraction/Answer seed after Task 15 Observation cutover; see Observation regressions test_sentiment_six_outcomes_share_fixed_denominator_observation / test_sentiment_phrases_read_observation_facts / test_sentiment_running_and_incompatible_excluded_observation")
def test_phrases_and_answers_api(client, session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            platforms=("qwen",),
            alias_name=None,
            completed_at=datetime(2026, 7, 22, 12, 0, 0),
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强",
                confidence=0.92,
            ),
            BrandSentimentPhraseLLMItem(
                sentiment="negative",
                raw_phrase="价格偏高",
                normalized_phrase="价格偏高",
                evidence_text="但价格偏高",
                confidence=0.88,
            ),
        ]
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    phrases_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "sentiment": "positive",
            "keyword": "视觉",
            "page": 1,
            "page_size": 20,
        },
    )
    assert phrases_resp.status_code == 200
    payload = phrases_resp.json()["data"]
    assert payload["page"] == 1
    assert payload["page_size"] == 20
    assert payload["total"] == 1
    assert "data_scope" in payload
    phrases = payload["items"]
    assert len(phrases) == 1
    assert phrases[0]["normalized_phrase"] == "视觉冲击力强"
    assert phrases[0]["answer_count"] == 1
    assert phrases[0]["answer_ids"] == [seeded["answer_ids"][0]]
    assert phrases[0]["sentiment"] == "positive"

    answers_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases/视觉冲击力强/answers",
        params={
            "project_id": seeded["project_id"],
            "sentiment": "positive",
        },
    )
    assert answers_resp.status_code == 200
    answers = answers_resp.json()["data"]["items"]
    assert len(answers) == 1
    assert answers[0]["normalized_phrase"] == "视觉冲击力强"
    assert answers[0]["answer_id"] == seeded["answer_ids"][0]
    assert "视觉冲击力" in answers[0]["answer_text"]
    assert answers[0]["prompt_id"] == seeded["prompt_id"]

    filters_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/filters",
        params={"project_id": seeded["project_id"]},
    )
    assert filters_resp.status_code == 200
    filters = filters_resp.json()["data"]
    assert "sentiments" in filters
    assert {s["value"] for s in filters["sentiments"]} == {"positive", "negative"}


@pytest.mark.skip(reason="obsolete BrandSentimentExtraction/Answer seed after Task 15 Observation cutover; see Observation regressions test_sentiment_six_outcomes_share_fixed_denominator_observation / test_sentiment_phrases_read_observation_facts / test_sentiment_running_and_incompatible_excluded_observation")
def test_phrases_api_pagination(client, session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            platforms=("qwen",),
            alias_name=None,
            completed_at=datetime(2026, 7, 26, 12, 0, 0),
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强",
                confidence=0.92,
            ),
            BrandSentimentPhraseLLMItem(
                sentiment="negative",
                raw_phrase="价格偏高",
                normalized_phrase="价格偏高",
                evidence_text="但价格偏高",
                confidence=0.88,
            ),
        ]
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    page1 = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={"project_id": seeded["project_id"], "page": 1, "page_size": 1},
    ).json()["data"]
    page2 = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={"project_id": seeded["project_id"], "page": 2, "page_size": 1},
    ).json()["data"]

    assert page1["total"] == 2
    assert page2["total"] == 2
    assert len(page1["items"]) == 1
    assert len(page2["items"]) == 1
    assert page1["items"][0]["normalized_phrase"] != page2["items"][0]["normalized_phrase"]
    assert "answer_ids" in page1["items"][0]


def _seed_sentiment_run_reuse_project(
    db,
    *,
    project_id: int,
    brand_id: int,
    platforms: tuple[str, ...],
    run_no: str,
    completed_at: datetime,
    prompt_text: str,
    contains_brand_snapshot: bool = True,
) -> dict[str, Any]:
    prompt_set = db.execute(
        select(PromptSet).where(
            PromptSet.project_id == project_id,
            PromptSet.status == "active",
        )
    ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code=f"code-{run_no}",
        prompt_text=prompt_text,
        prompt_type="brand_sentiment",
        contains_brand=contains_brand_snapshot,
    )
    db.add(prompt)
    db.flush()

    run = MonitorRun(
        run_no=run_no,
        project_id=project_id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()

    answer_ids: list[int] = []
    for platform_code in platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"sentiment-{run.id}-{platform_code}",
            status="success",
            completed_at=completed_at,
            finished_at=completed_at,
            request_json={"contains_brand": contains_brand_snapshot},
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code=platform_code,
            prompt_id=prompt.id,
            raw_text="整体体验很好",
            normalized_text="整体体验很好",
            model_name=f"{platform_code}-model",
            collected_at=completed_at,
        )
        db.add(answer)
        db.flush()
        answer_ids.append(answer.id)
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=brand_id,
                is_mentioned=True,
                mention_count=1,
                first_position=0,
            )
        )
    db.commit()
    return {
        "run_id": run.id,
        "project_id": project_id,
        "prompt_id": prompt.id,
        "answer_ids": answer_ids,
    }


def _seed_competitor_sentiment_rows(
    db,
    *,
    project_id: int,
    run_id: int,
    prompt_set_id: int | None = None,
    platform_code: str = "qwen",
) -> dict[str, int]:
    """人工写入竞品 brand 的独立回答 + extraction/phrase，用于验证读模型隔离。"""
    competitor = Brand(
        project_id=project_id,
        brand_name="竞品情绪污染",
        brand_type="competitor",
        status="active",
    )
    db.add(competitor)
    db.flush()

    if prompt_set_id is None:
        prompt_set_id = db.execute(
            select(PromptSet.id).where(
                PromptSet.project_id == project_id,
                PromptSet.is_deleted.is_(False),
            )
        ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set_id,
        prompt_code=f"competitor-pollute-{competitor.id}",
        prompt_text="竞品污染提示词",
        prompt_type="brand_sentiment",
        contains_brand=False,
    )
    db.add(prompt)
    db.flush()

    task = QueryTask(
        run_id=run_id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        idempotency_key=f"sentiment-competitor-{run_id}-{platform_code}",
        status="success",
        completed_at=datetime(2026, 7, 24, 12, 0, 0),
        finished_at=datetime(2026, 7, 24, 12, 0, 0),
        request_json={"contains_brand": True},
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code=platform_code,
        prompt_id=prompt.id,
        raw_text="竞品回答污染文本",
        normalized_text="竞品回答污染文本",
        model_name=f"{platform_code}-model",
        collected_at=datetime(2026, 7, 24, 12, 0, 0),
    )
    db.add(answer)
    db.flush()

    db.add(
        BrandSentimentExtraction(
            project_id=project_id,
            run_id=run_id,
            answer_id=answer.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            brand_id=competitor.id,
            status="success",
            matched_alias=None,
            positive_phrase_count=1,
            negative_phrase_count=0,
            error_message=None,
        )
    )
    db.add(
        BrandSentimentPhrase(
            project_id=project_id,
            run_id=run_id,
            answer_id=answer.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            brand_id=competitor.id,
            sentiment="positive",
            raw_phrase="竞品污染短语",
            normalized_phrase="竞品污染短语",
            evidence_text="竞品回答污染文本",
            confidence=Decimal("0.9900"),
        )
    )
    db.commit()
    return {"competitor_brand_id": competitor.id, "answer_id": answer.id}


@pytest.mark.skip(reason="obsolete BrandSentimentExtraction/Answer seed after Task 15 Observation cutover; see Observation regressions test_sentiment_six_outcomes_share_fixed_denominator_observation / test_sentiment_phrases_read_observation_facts / test_sentiment_running_and_incompatible_excluded_observation")
def test_brand_sentiment_trend_filters_to_current_target_brand(client, session_factory):
    """趋势分子/分母只计入当前目标品牌记录，忽略同 Run 竞品 extraction/phrase。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            alias_name=None,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强",
                confidence=0.92,
            )
        ]
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
        _seed_competitor_sentiment_rows(
            db,
            project_id=seeded["project_id"],
            run_id=seeded["run_id"],
        )

    trend_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-24T00:00:00",
            "end_at": "2026-07-24T23:59:59",
        },
    )
    assert trend_resp.status_code == 200
    body = trend_resp.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) == 1
    assert set(items[0].keys()) == {"date", "positive_rate", "negative_rate"}
    assert items[0]["positive_rate"] == "1.000000"
    assert items[0]["negative_rate"] == "0.000000"


@pytest.mark.skip(reason="obsolete BrandSentimentExtraction/Answer seed after Task 15 Observation cutover; see Observation regressions test_sentiment_six_outcomes_share_fixed_denominator_observation / test_sentiment_phrases_read_observation_facts / test_sentiment_running_and_incompatible_excluded_observation")
def test_brand_sentiment_phrase_read_models_filters_to_current_target_brand(
    client, session_factory
):
    """词云与短语下钻不返回竞品 brand 的情感明细。"""
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            alias_name=None,
            completed_at=datetime(2026, 7, 25, 12, 0, 0),
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强",
                confidence=0.92,
            )
        ]
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
        _seed_competitor_sentiment_rows(
            db,
            project_id=seeded["project_id"],
            run_id=seeded["run_id"],
        )

    phrases_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "sentiment": "positive",
        },
    )
    assert phrases_resp.status_code == 200
    phrases = phrases_resp.json()["data"]["items"]
    norms = {item["normalized_phrase"] for item in phrases}
    assert "竞品污染短语" not in norms
    assert "视觉冲击力强" in norms

    answers_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases/竞品污染短语/answers",
        params={
            "project_id": seeded["project_id"],
            "sentiment": "positive",
        },
    )
    assert answers_resp.status_code == 200
    assert answers_resp.json()["data"]["items"] == []
    assert answers_resp.json()["data"]["total"] == 0


def _seed_fact_sentiment_observation(db) -> dict[str, Any]:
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
        collection_source="official",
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
        analysis_version=CURRENT_NORMALIZATION_VERSION,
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
        analysis_version=CURRENT_NORMALIZATION_VERSION,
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
                    select(ObservationSentimentPhrase).where(
                        ObservationSentimentPhrase.observation_brand_id.in_(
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
                    select(ObservationSentimentPhrase).where(
                        ObservationSentimentPhrase.observation_brand_id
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
                    select(ObservationSentimentPhrase).where(
                        ObservationSentimentPhrase.observation_brand_id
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
    ObservationSentimentPhrase as _Phrase_bs,
    RunBrandScope as _RBS_bs,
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
            brand_scope_version="bs-v1",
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
                        analysis_version=_CNV_bs,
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
                analysis_version=_CNV_bs,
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
                    analysis_version=_CNV_bs,
                )
            )
            # phrases for cloud API
            if outcome in {"positive", "negative", "mixed"}:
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
                            confidence=_Decimal_bs("0.9"),
                            extraction_version=_CNV_bs,
                        )
                    )

        # running run must stay invisible
        running = MonitorRun(
            run_no="T15-SENT-RUNNING",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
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
            brand_scope_version="bs-v1",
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
    # mixed counts toward both presence rates
    assert data["sentiment_positive_presence_rate"] == "0.4000"
    assert data["sentiment_negative_presence_rate"] == "0.4000"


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
            "start_at": "2026-07-16T00:00:00",
            "end_at": "2026-07-16T23:59:59",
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


def test_sentiment_trend_daily_presence_observation(client, session_factory):
    """Trend series must expose daily presence rates from Metric Engine."""
    seeded = _seed_observation_sentiment_project(session_factory)
    response = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": seeded["project_id"],
            "start_at": "2026-07-16T00:00:00",
            "end_at": "2026-07-16T23:59:59",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    items = body["data"]["items"]
    assert len(items) >= 1
    day = next(item for item in items if item["date"] == "2026-07-16")
    assert day["positive_rate"] == "0.4000"
    assert day["negative_rate"] == "0.4000"
    run_ids = set((body["data"].get("data_scope") or {}).get("run_ids") or [])
    assert seeded["run_id"] in run_ids
    assert seeded["running_run_id"] not in run_ids
    assert seeded["incompatible_run_id"] not in run_ids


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
        f"/api/geo-monitoring/brand-sentiment/phrases/{phrase}/answers",
        params={
            "project_id": seeded["project_id"],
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
