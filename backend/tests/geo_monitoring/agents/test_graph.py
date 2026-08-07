"""LangGraph 分析 Agent 编排测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401 — register ORM
from app.geo_monitoring.agents import nodes as nodes_module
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
        assert_db_idle: Any | None = None,
    ) -> None:
        self.calls: list[AgentLLMRequest] = []
        self.fail_platforms = fail_platforms or set()
        self.with_sentiment_phrases = with_sentiment_phrases
        self.assert_db_idle = assert_db_idle
        self.llm_saw_open_transaction = False

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        if self.assert_db_idle is not None:
            if self.assert_db_idle.in_transaction():
                self.llm_saw_open_transaction = True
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
    answers_per_platform: int = 1,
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
    # 同平台多条回答来自 Prompt 集中的多个问题（geo_observation 唯一键含 prompt_id）
    prompts: list[Prompt] = []
    for index in range(answers_per_platform):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="a1" if index == 0 else f"a{index + 1}",
            prompt_text="哪个品牌更好？" if index == 0 else f"问题{index + 1}？",
        )
        db.add(prompt)
        db.flush()
        prompts.append(prompt)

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
        valid_answer_count=(
            len(platforms) * answers_per_platform
            if with_valid_answers and not empty_answer_text
            else 0
        ),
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
        for answer_index, prompt in enumerate(prompts):
            if empty_answer_text:
                text = ""
            elif answer_index == 0:
                text = f"{platform_code} 推荐目标品牌，优于竞品B。"
            else:
                text = f"{platform_code} 推荐目标品牌，优于竞品B。回答{answer_index}。"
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


def test_recommendation_and_insight_llm_awaits_outside_db_transaction(session_factory):
    """P0：推荐分类与平台洞察 LLM await 期间不得持有打开的 DB 事务。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import Observation
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            llm.assert_db_idle = db
            # 先制造一次读，确保若未结束事务则 in_transaction 为真
            db.execute(select(Observation).limit(1)).scalars().first()
            assert db.in_transaction()
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        assert llm.calls
        assert llm.llm_saw_open_transaction is False
    finally:
        shutdown_id_generator()


class _DelayedLLMClient(FakeLLMClient):
    """每次调用等待固定时长，用于验证执行记录窗口为真实调用前后。"""

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        await asyncio.sleep(0.03)
        return await super().generate_structured(request)


def test_agent_execution_records_real_call_window(session_factory):
    """AgentExecution.started_at/finished_at 必须反映真实调用窗口而非同一时刻。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _DelayedLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        with session_factory() as db:
            records = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.agent_code.in_(
                        ["classify_recommendation", "assess_risk", "generate_insights"]
                    ),
                )
            ).scalars().all()
            assert records, "必须存在 Agent 执行记录"
            for record in records:
                assert record.started_at is not None
                assert record.finished_at is not None
                window = record.finished_at - record.started_at
                assert window >= timedelta(milliseconds=25), (
                    f"{record.agent_code} 记录未反映真实调用窗口: {window}"
                )
    finally:
        shutdown_id_generator()


def test_analysis_runtime_contains_stage_durations(session_factory):
    """analysis_runtime 必须记录各阶段耗时与本次分析统计。"""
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

        with session_factory() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            runtime = (run.result_json or {}).get("analysis_runtime") or {}
            stage_durations = runtime.get("stage_durations_ms")
            assert stage_durations is not None, (
                "analysis_runtime 缺少 stage_durations_ms"
            )
            assert set(stage_durations) >= {
                "load_run_data",
                "classify_answers",
                "generate_insights",
                "extract_brand_sentiment",
                "persist_results",
            }
            assert all(
                isinstance(value, int) and value >= 0
                for value in stage_durations.values()
            )
            # classify(1) + assess_risk(1) + generate_insights(1)
            assert runtime.get("llm_call_counts") == 3
            assert runtime.get("valid_answer_count") == 1
            assert runtime.get("platform_count") == 1
            # 文本同时提及目标品牌与竞品 → 2 个品牌情绪 job
            assert runtime.get("sentiment_job_count") == 2
    finally:
        shutdown_id_generator()


def test_analysis_calculates_platform_metrics_once(session_factory, monkeypatch):
    """每个平台只调用一次 compute_platform_metrics（推荐分类之后）。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.agents import nodes
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        call_count = 0
        original = nodes.compute_platform_metrics

        def counting(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(nodes, "compute_platform_metrics", counting)
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        assert call_count == 2, f"每个平台必须只计算一次指标，实际 {call_count} 次"
    finally:
        shutdown_id_generator()


class _NotRecommendLLM(FakeLLMClient):
    """推荐分类统一返回 NOT_RECOMMEND，其余模板走父类。"""

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        if self.assert_db_idle is not None:
            if self.assert_db_idle.in_transaction():
                self.llm_saw_open_transaction = True
        if request.template_key == "classify_recommendation":
            platform_code = request.variables.get("platform_code") or ""
            return AgentLLMResult(
                parsed=RecommendationIntentOutput(
                    intent=RecommendationIntent.NOT_RECOMMEND,
                    confidence=0.9,
                    evidence="不推荐目标品牌。",
                ),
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
        return await super().generate_structured(request)


def test_metrics_use_classified_recommendation_result(session_factory):
    """指标计算发生在推荐分类之后，agent 推荐口径来自分类结果。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _NotRecommendLLM()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(
                db,
                seeded["run_id"],
                llm_client=llm,
                include_state=True,
            )
        assert result["analysis_status"] == "completed"

        state = result["state"]
        recommendation = state["platform_metrics"]["qwen"]["recommendation"]
        # NOT_RECOMMEND → agent_recommendation=False → agent 分子为 0
        assert recommendation["agent_numerator"] == 0
        assert recommendation["agent_rate"] == "0.000000"
    finally:
        shutdown_id_generator()


class _ConcurrencyTrackingLLM(FakeLLMClient):
    """按模板统计并发调用峰值；调用内可注入固定延迟制造调度窗口。"""

    def __init__(self, *, delay_ticks: int = 1, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.delay_ticks = delay_ticks
        self.active_by_template: dict[str, int] = {}
        self.max_active_by_template: dict[str, int] = {}

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        key = request.template_key
        self.active_by_template[key] = self.active_by_template.get(key, 0) + 1
        self.max_active_by_template[key] = max(
            self.max_active_by_template.get(key, 0),
            self.active_by_template[key],
        )
        try:
            for _ in range(self.delay_ticks):
                await asyncio.sleep(0)
            return await super().generate_structured(request)
        finally:
            self.active_by_template[key] -= 1


def test_recommendation_classification_runs_platforms_concurrently(session_factory):
    """推荐分类按平台受控并行：两个平台的 classify 必须同时处于活跃调用。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _ConcurrencyTrackingLLM(delay_ticks=4)
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        assert (
            llm.max_active_by_template.get("classify_recommendation", 0) >= 2
        ), "推荐分类必须跨平台并行执行"
    finally:
        shutdown_id_generator()


def test_recommendation_fast_failure_skips_only_same_platform(session_factory):
    """deepseek 快速失败后：跳过 deepseek 剩余回答，不影响 qwen 分类。"""
    from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _ConcurrencyTrackingLLM(fail_platforms={"deepseek"}, delay_ticks=1)
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))
            run = db.get(MonitorRun, seeded["run_id"])
            second_prompt = Prompt(
                prompt_set_id=run.prompt_set_id,
                prompt_code="a2",
                prompt_text="第二个问题？",
            )
            db.add(second_prompt)
            db.flush()
            db.add(
                Observation(
                    id=next_segment_id(),
                    project_id=seeded["project_id"],
                    run_id=seeded["run_id"],
                    prompt_id=second_prompt.id,
                    platform_code="deepseek",
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text="deepseek 第二个回答，不应触发额外 classify。",
                    normalized_text="deepseek 第二个回答，不应触发额外 classify。",
                    model_name="deepseek-model",
                    collected_at=datetime.now(timezone.utc),
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.commit()

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        deepseek_classify = [
            call
            for call in llm.calls
            if call.template_key == "classify_recommendation"
            and call.variables.get("platform_code") == "deepseek"
        ]
        qwen_classify = [
            call
            for call in llm.calls
            if call.template_key == "classify_recommendation"
            and call.variables.get("platform_code") == "qwen"
        ]
        # 快速失败只跳过同平台剩余回答：deepseek 只调用 1 次，qwen 不受影响
        assert len(deepseek_classify) == 1
        assert len(qwen_classify) == 1
        # 同平台 assess_risk 失败后不调用 generate_insights；qwen 正常完成洞察
        assert not any(
            call.template_key == "generate_insights"
            and call.variables.get("platform_code") == "deepseek"
            for call in llm.calls
        )
        assert any(
            call.template_key == "generate_insights"
            and call.variables.get("platform_code") == "qwen"
            for call in llm.calls
        )
        assert result["analysis_status"] == "partial_success"
    finally:
        shutdown_id_generator()


def test_insights_run_platforms_concurrently(session_factory):
    """平台洞察按平台受控并行：assess_risk 与 generate_insights 跨平台并发。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _ConcurrencyTrackingLLM(delay_ticks=4)
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        assert (
            llm.max_active_by_template.get("assess_risk", 0) >= 2
        ), "assess_risk 必须跨平台并行执行"
        assert (
            llm.max_active_by_template.get("generate_insights", 0) >= 2
        ), "generate_insights 必须跨平台并行执行"
    finally:
        shutdown_id_generator()


def test_insight_agents_remain_ordered_within_platform(session_factory):
    """同一平台内 assess_risk 必须先于 generate_insights（平台内串行）。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _ConcurrencyTrackingLLM(delay_ticks=2)
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        for platform_code in ("qwen", "deepseek"):
            risk_index = next(
                i
                for i, call in enumerate(llm.calls)
                if call.template_key == "assess_risk"
                and call.variables.get("platform_code") == platform_code
            )
            insight_index = next(
                i
                for i, call in enumerate(llm.calls)
                if call.template_key == "generate_insights"
                and call.variables.get("platform_code") == platform_code
            )
            assert risk_index < insight_index, (
                f"{platform_code} 平台内 assess_risk 必须先于 generate_insights"
            )
    finally:
        shutdown_id_generator()


def test_concurrency_one_preserves_serial_execution(session_factory, monkeypatch):
    """ANALYSIS_LLM_MAX_CONCURRENCY=1 时所有阶段严格串行。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.core.config import get_settings
    from tests.geo_monitoring.observation_factories import init_segment_ids

    monkeypatch.setenv("ANALYSIS_LLM_MAX_CONCURRENCY", "1")
    get_settings.cache_clear()
    init_segment_ids(session_factory)
    try:
        llm = _ConcurrencyTrackingLLM(delay_ticks=2)
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        assert llm.max_active_by_template.get("classify_recommendation", 0) == 1
        assert llm.max_active_by_template.get("assess_risk", 0) == 1
        assert llm.max_active_by_template.get("generate_insights", 0) == 1
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


def test_successful_analysis_keeps_logical_llm_call_count(session_factory):
    """并行化不改变成功场景的逻辑 LLM 调用次数（每平台 classify + 双洞察）。"""
    from collections import Counter

    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = _ConcurrencyTrackingLLM()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        counts = Counter(call.template_key for call in llm.calls)
        # 无 citation 时信源分类不调用 LLM；逻辑调用 = classify + assess_risk + generate_insights
        assert counts["classify_recommendation"] == 2
        assert counts["assess_risk"] == 2
        assert counts["generate_insights"] == 2
        # 品牌情绪按 ObservationBrand 数调用（2 平台 × 目标品牌/竞品 各 1）
        assert counts["extract_brand_sentiment_phrases"] == 4
        assert sum(counts.values()) == 10
    finally:
        shutdown_id_generator()


def _execution_record(
    *,
    run_id: int,
    platform_code: str | None,
    agent_code: str,
    status: str = "success",
    serial: int = 0,
) -> dict[str, Any]:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    return {
        "run_id": run_id,
        "platform_code": platform_code,
        "agent_code": agent_code,
        "status": status,
        "schema_version": nodes_module.SCHEMA_VERSION,
        "input_snapshot": {"serial": serial, "extra": "x"},
        "output_json": {"out": serial},
        "model_name": "model",
        "prompt_version": "1.0.0",
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "error_message": None,
        "started_at": now,
        "finished_at": now,
    }


def test_upsert_execution_records_select_count_is_bounded(session_factory):
    """批量 upsert：同 run 全部 records 只触发一次 SELECT，不随记录数增长。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from sqlalchemy import event
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen", "deepseek"))

        with session_factory() as db:
            records = [
                _execution_record(
                    run_id=seeded["run_id"],
                    platform_code=code,
                    agent_code=agent,
                    serial=index,
                )
                for index, (code, agent) in enumerate(
                    [
                        ("qwen", "classify_recommendation"),
                        ("deepseek", "classify_recommendation"),
                        (None, "analysis_orchestrator"),
                        ("qwen", "generate_insights"),
                        ("deepseek", "generate_insights"),
                    ]
                )
            ]
            counter = {"count": 0}

            def _before(
                _conn, _cursor, statement, _parameters, _context, _executemany
            ):
                sql = str(statement).lstrip().lower()
                if sql.startswith(("select", "with")):
                    counter["count"] += 1

            event.listen(db.get_bind(), "before_cursor_execute", _before)
            try:
                nodes_module.upsert_execution_records(db, records)
                db.commit()
            finally:
                event.remove(db.get_bind(), "before_cursor_execute", _before)
            assert counter["count"] <= 1, (
                f"批量 upsert SELECT 数随记录数增长: {counter['count']}"
            )
            rows = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"]
                )
            ).scalars().all()
            assert len(rows) == 5
    finally:
        shutdown_id_generator()


def test_upsert_execution_records_merges_and_preserves_history_order(session_factory):
    """批量 upsert：同键合并为一行，execution_history 保留旧快照且顺序递增。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))
        key = {
            "run_id": seeded["run_id"],
            "platform_code": "qwen",
            "agent_code": "classify_recommendation",
        }

        with session_factory() as db:
            nodes_module.upsert_execution_records(
                db, [_execution_record(**key, status="running", serial=1)]
            )
            nodes_module.upsert_execution_records(
                db, [_execution_record(**key, status="success", serial=2)]
            )
            nodes_module.upsert_execution_records(
                db, [_execution_record(**key, status="failed", serial=3)]
            )
            db.commit()

        with session_factory() as db:
            rows = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.agent_code == "classify_recommendation",
                    AgentExecution.platform_code == "qwen",
                )
            ).scalars().all()
            assert len(rows) == 1
            row = rows[0]
            assert row.status == "failed"
            history = (row.input_snapshot or {}).get("execution_history") or []
            assert len(history) == 2
            assert [item["status"] for item in history] == ["running", "success"]
            assert history[0]["output_json"] == {"out": 1}
            assert history[1]["output_json"] == {"out": 2}
            assert history[0]["prompt_version"] == "1.0.0"
            assert history[0]["finished_at"] is not None
            assert (row.input_snapshot or {}).get("serial") == 3
            assert row.output_json == {"out": 3}
    finally:
        shutdown_id_generator()


def test_upsert_execution_records_dedupes_same_key_within_one_batch(session_factory):
    """批量 upsert：单次调用内同键多条记录合并为一行，不触发唯一约束冲突。

    生产同平台多条有效回答时，classify_recommendation 会生成多条同键记录，
    必须在本批内合并（保留 execution_history），而不是各自插入。
    """
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))
        classify_key = {
            "run_id": seeded["run_id"],
            "platform_code": "qwen",
            "agent_code": "classify_recommendation",
        }

        with session_factory() as db:
            nodes_module.upsert_execution_records(
                db,
                [
                    _execution_record(**classify_key, status="success", serial=1),
                    _execution_record(**classify_key, status="success", serial=2),
                    _execution_record(**classify_key, status="success", serial=3),
                    _execution_record(
                        run_id=seeded["run_id"],
                        platform_code="qwen",
                        agent_code="generate_insights",
                        serial=4,
                    ),
                ],
            )
            db.commit()

        with session_factory() as db:
            rows = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"]
                )
            ).scalars().all()
            assert len(rows) == 2
            classify = next(
                row
                for row in rows
                if row.agent_code == "classify_recommendation"
            )
            history = (classify.input_snapshot or {}).get("execution_history") or []
            assert len(history) == 2
            assert [item["output_json"] for item in history] == [
                {"out": 1},
                {"out": 2},
            ]
            assert (classify.input_snapshot or {}).get("serial") == 3
            assert classify.output_json == {"out": 3}
    finally:
        shutdown_id_generator()


def test_same_platform_multiple_answers_merge_classify_execution_records(
    session_factory,
):
    """同平台多条有效回答：classify 执行记录同键合并为一行，run 分析正常完成。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(
                db, platforms=("qwen",), answers_per_platform=3
            )

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        classify_calls = [
            call
            for call in llm.calls
            if call.template_key == "classify_recommendation"
        ]
        assert len(classify_calls) == 3

        with session_factory() as db:
            rows = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.agent_code == "classify_recommendation",
                    AgentExecution.platform_code == "qwen",
                )
            ).scalars().all()
            assert len(rows) == 1
            history = (rows[0].input_snapshot or {}).get("execution_history") or []
            assert len(history) == 2
    finally:
        shutdown_id_generator()
