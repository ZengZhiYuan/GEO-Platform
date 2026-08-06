"""LangGraph 分析 Agent 编排测试。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401 — register ORM
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    DomainSourceTypeLLMItem,
    DomainSourceTypeLLMOutput,
    InsightSummaryOutput,
    RecommendationIntent,
    RecommendationIntentOutput,
    RiskAssessmentOutput,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    run_analysis,
    serialize_state,
)


def _insight_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "platform_summary": "平台表现稳定。",
        "key_gaps": ["竞品提及更高"],
        "suggestions": [
            {
                "priority": "P1",
                "title": "加强引用",
                "detail": "增加官方来源曝光。",
            }
        ],
    }
    payload.update(overrides)
    return payload


def _risk_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "level": "low",
        "topics": ["可见度"],
        "summary": "整体风险可控。",
    }
    payload.update(overrides)
    return payload


class FakeLLMClient:
    def __init__(
        self,
        *,
        fail_platforms: set[str] | None = None,
        with_sentiment_phrases: bool = False,
    ) -> None:
        self.calls: list[AgentLLMRequest] = []
        self.fail_platforms = fail_platforms or set()
        self.with_sentiment_phrases = with_sentiment_phrases

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        platform_code = request.variables.get("platform_code") or ""
        if platform_code in self.fail_platforms:
            return AgentLLMFailure(
                error_code="provider_error",
                error_message="platform llm failed",
                prompt_version="1.0.0",
                input_metadata={"platform_code": platform_code},
                raw_text=None,
                repair_attempted=False,
            )

        if request.template_key == "classify_recommendation":
            parsed = RecommendationIntentOutput(
                intent=RecommendationIntent.RECOMMEND,
                confidence=0.85,
                evidence="明确推荐目标品牌。",
            )
        elif request.template_key == "assess_risk":
            parsed = RiskAssessmentOutput.model_validate(_risk_payload())
        elif request.template_key == "generate_insights":
            parsed = InsightSummaryOutput.model_validate(_insight_payload())
        elif request.template_key == "classify_domain_source_types":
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
            from app.geo_monitoring.agents.schemas import (
                BrandSentimentLabel,
                BrandSentimentPhraseLLMItem,
                BrandSentimentPhrasesLLMOutput,
            )

            if self.with_sentiment_phrases:
                answer_text = request.variables.get("answer_text") or ""
                # 短语需指向该品牌：证据片段必须同时是 answer_text 子串且含品牌名
                brand_name = request.variables.get("brand_name") or ""
                phrase_text = f"推荐{brand_name}" if brand_name else "推荐目标品牌"
                if brand_name and brand_name in answer_text:
                    start = answer_text.index(brand_name)
                    evidence = answer_text[max(0, start - 2) : start + len(brand_name) + 2]
                else:
                    evidence = answer_text[:20]
                parsed = BrandSentimentPhrasesLLMOutput(
                    items=[
                        BrandSentimentPhraseLLMItem(
                            sentiment=BrandSentimentLabel.POSITIVE,
                            raw_phrase=phrase_text,
                            normalized_phrase=phrase_text,
                            evidence_text=evidence,
                            confidence=0.9,
                        )
                    ]
                )
            else:
                parsed = BrandSentimentPhrasesLLMOutput(items=[])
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


def _seed_run(
    db,
    *,
    platforms: tuple[str, ...] = ("qwen", "deepseek"),
    with_valid_answers: bool = True,
    empty_answer_text: bool = False,
    contains_brand: bool = False,
) -> dict[str, Any]:
    """Task 5：种子 Observation 事实矩阵（legacy QueryTask/Answer 行已移除）。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    ensure_fact_tables(db)
    project = MonitorProject(
        project_name="分析测试",
        status="active",
        official_domain="example.com",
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
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="分析集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="a1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-ANALYSIS-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms) if with_valid_answers else 0,
        valid_answer_count=len(platforms) if with_valid_answers and not empty_answer_text else 0,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        if not with_valid_answers:
            continue
        text = "" if empty_answer_text else f"{platform_code} 推荐目标品牌，优于竞品B。"
        db.add(
            Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=contains_brand,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                collected_at=now,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
        )

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "platforms": platforms,
    }


def test_no_valid_answers_skips_llm_and_records_skipped(session_factory):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, with_valid_answers=False)

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "skipped"
    assert result["skip_reason"] == "no_valid_answers"
    assert llm.calls == []

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "skipped"
        skipped = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.status == "skipped",
            )
        ).scalars().all()
        assert len(skipped) == 1
        assert skipped[0].agent_code == "analysis_orchestrator"
        assert "no_valid_answers" in (skipped[0].error_message or "")


def test_single_platform_llm_failure_yields_partial_success(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient(fail_platforms={"deepseek"})
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "partial_success"
        assert llm.calls
        assert any(
            call.variables.get("platform_code") == "qwen" for call in llm.calls
        )
        assert not any(
            call.variables.get("platform_code") == "deepseek" and call.template_key == "generate_insights"
            for call in llm.calls
            if isinstance(
                llm.calls,
                list,
            )
        )

        with session_factory() as db:
            from app.geo_monitoring.observation_models import PlatformInsight

            rows = db.execute(
                select(PlatformInsight).where(
                    PlatformInsight.run_id == seeded["run_id"]
                )
            ).scalars().all()
            statuses = {row.platform_code: row.status for row in rows}
            assert statuses["qwen"] == "success"
            assert statuses["deepseek"] == "failed"
    finally:
        shutdown_id_generator()


def test_analysis_llm_requests_disable_thinking(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        request_extra_bodies = {
            call.template_key: call.extra_body
            for call in llm.calls
            if call.template_key
            in {"classify_recommendation", "assess_risk", "generate_insights"}
        }
        assert request_extra_bodies == {
            "classify_recommendation": {"enable_thinking": False},
            "assess_risk": {"enable_thinking": False},
            "generate_insights": {"enable_thinking": False},
        }
    finally:
        shutdown_id_generator()


def test_rerun_is_idempotent_and_preserves_execution_history(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            first = run_analysis(db, seeded["run_id"], llm_client=llm)
        first_call_count = len(llm.calls)

        with session_factory() as db:
            second = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert first["analysis_status"] == "completed"
        assert second["analysis_status"] == "completed"
        assert len(llm.calls) == first_call_count * 2

        with session_factory() as db:
            execution = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.agent_code == "classify_recommendation",
                    AgentExecution.platform_code == "qwen",
                )
            ).scalar_one()
            history = (execution.input_snapshot or {}).get("execution_history") or []
            assert len(history) >= 1
    finally:
        shutdown_id_generator()


def test_graph_state_is_json_serializable(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(
                db,
                seeded["run_id"],
                llm_client=llm,
                include_state=True,
            )

        state = result["state"]
        serialized = serialize_state(state)
        json.dumps(serialized)
        assert "run_id" in serialized
        assert isinstance(serialized["answers"], list)
    finally:
        shutdown_id_generator()


def test_calculate_metrics_uses_deterministic_functions_not_llm(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        with session_factory() as db:
            from app.geo_monitoring.observation_models import PlatformInsight

            rows = db.execute(
                select(PlatformInsight).where(
                    PlatformInsight.run_id == seeded["run_id"],
                    PlatformInsight.platform_code == "qwen",
                )
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].status == "success"
            assert rows[0].content_json is not None

        insight_calls = [c for c in llm.calls if c.template_key == "generate_insights"]
        # 情感由 provider sentiment 决定，不再调用 classify_sentiment LLM
        sentiment_calls = [c for c in llm.calls if c.template_key == "classify_sentiment"]
        assert sentiment_calls == []
        assert insight_calls
        assert result["analysis_status"] == "completed"
    finally:
        shutdown_id_generator()


CANONICAL_KPI_KEYS = {
    "mention_rate",
    "top_n_rate",
    "topn_rate",
    "sov",
    "share_of_voice",
    "rank_score",
    "average_rank",
    "avg_rank",
    "mention_count",
    "rank_no",
    "brand_mention_rate",
    "brand_mention_count",
    "brand_visibility",
    "valid_answer_count",
}


def _collect_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        keys.update(value.keys())
        for nested in value.values():
            keys.update(_collect_keys(nested))
    elif isinstance(value, list):
        for item in value:
            keys.update(_collect_keys(item))
    return keys


def _seed_fact_schema_insight_run(db) -> dict[str, Any]:
    """Task 5：_seed_run 已直接种子 Observation 事实，无需额外包装。"""
    return _seed_run(db, platforms=("qwen",), contains_brand=True)


def test_platform_insight_payload_excludes_canonical_kpi_keys(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_fact_schema_insight_run(db)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert result["analysis_status"] == "completed"

        with session_factory() as db:
            insights = list(
                db.execute(
                    select(PlatformInsight).where(
                        PlatformInsight.run_id == seeded["run_id"]
                    )
                )
                .scalars()
                .all()
            )
            assert len(insights) == 1
            row = insights[0]
            assert row.insight_code == "platform_summary"
            assert row.status == "success"
            assert row.content_json is not None
            overlap = _collect_keys(row.content_json) & CANONICAL_KPI_KEYS
            assert not overlap

            # Task 6：legacy 快照 ORM 已物理删除，分析写入结构上不可能落旧表。
            assert not hasattr(analysis_module, "PlatformAnalysis")
            assert not hasattr(analysis_module, "MetricSnapshot")
    finally:
        shutdown_id_generator()


def _seed_sentiment_observation_run(db) -> dict[str, Any]:
    """含采集期 citation 的种子 run：normalize 需将 classifier_version 升级到 1。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        Observation,
        ObservationCitation,
    )

    seeded = _seed_run(db, platforms=("qwen",), contains_brand=True)
    obs = db.execute(
        select(Observation).where(Observation.run_id == seeded["run_id"])
    ).scalar_one()
    db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=obs.id,
            citation_no=1,
            title="示例来源",
            url="https://example.com/a",
            domain="example.com",
            normalized_url="https://example.com/a",
            normalized_domain="example.com",
            is_citation=True,
            classifier_version=None,  # 采集期原始行
        )
    )
    db.commit()
    return seeded


def test_analysis_graph_preserves_normalized_brand_facts(session_factory):
    """sentiment 节点执行后，load_run_data 阶段 normalize 的品牌/引用事实必须仍在。

    回归：extract_brand_sentiment 曾对共享 session 执行 db.rollback()，把
    normalize 未提交的 ObservationBrand / analysis_state / citation 归一化
    一并回滚，导致新 schema Run 全链路丢失品牌与情感数据。
    """
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        Observation,
        ObservationAnalysisState,
        ObservationBrand,
        ObservationCitation,
    )
    from app.geo_monitoring.services.domain_source_types import (
        CURRENT_CITATION_CLASSIFIER_VERSION,
    )
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_sentiment_observation_run(db)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert result["analysis_status"] == "completed"

        with session_factory() as db:
            obs = db.execute(
                select(Observation).where(Observation.run_id == seeded["run_id"])
            ).scalar_one()
            brand_rows = list(
                db.execute(
                    select(ObservationBrand).where(
                        ObservationBrand.observation_id == obs.id
                    )
                )
                .scalars()
                .all()
            )
            assert len(brand_rows) == 2, (
                "normalize 的 ObservationBrand 被 sentiment 节点 rollback 回滚"
            )
            states = db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.observation_id == obs.id
                )
            ).scalars().all()
            codes = {
                (state.analyzer_code, state.status, state.observation_brand_id)
                for state in states
            }
            assert ("brand", "success", None) in codes
            assert ("citation", "success", None) in codes
            citation = db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == obs.id
                )
            ).scalar_one()
            assert citation.classifier_version == CURRENT_CITATION_CLASSIFIER_VERSION
    finally:
        shutdown_id_generator()


def test_analysis_graph_persists_sentiment_phrases(session_factory):
    """已提及品牌的 sentiment 短语必须在 graph 全流程后落库。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        BrandSentimentPhrase,
        Observation,
        ObservationAnalysisState,
        ObservationBrand,
    )
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient(with_sentiment_phrases=True)
        with session_factory() as db:
            seeded = _seed_sentiment_observation_run(db)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert result["analysis_status"] == "completed"

        with session_factory() as db:
            obs = db.execute(
                select(Observation).where(Observation.run_id == seeded["run_id"])
            ).scalar_one()
            brand_rows = list(
                db.execute(
                    select(ObservationBrand).where(
                        ObservationBrand.observation_id == obs.id
                    )
                )
                .scalars()
                .all()
            )
            assert brand_rows, "ObservationBrand 必须在 sentiment 节点后可读"
            phrases = list(
                db.execute(select(BrandSentimentPhrase)).scalars().all()
            )
            assert phrases, "sentiment 短语必须落库"
            sentiment_states = [
                state
                for state in db.execute(
                    select(ObservationAnalysisState).where(
                        ObservationAnalysisState.observation_id == obs.id
                    )
                ).scalars().all()
                if state.analyzer_code == "sentiment"
            ]
            assert sentiment_states, "sentiment AnalysisState 必须存在"
            assert all(
                state.status == "success" for state in sentiment_states
            )
            assert any(
                brand.sentiment_label == "positive"
                for brand in brand_rows
            )
    finally:
        shutdown_id_generator()
