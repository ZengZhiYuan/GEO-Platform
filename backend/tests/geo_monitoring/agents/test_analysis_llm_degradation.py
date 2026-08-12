"""分析链路在 Agent LLM 失败/未配置时仍落库事实洞察与执行记录的测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
    UnconfiguredAgentLLMClient,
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
    summarize_analysis_llm_failures,
)
from tests.geo_monitoring.analysis_lifecycle_support import (
    run_claimed_analysis as run_analysis,
)
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run


class ThrowingLLMClient:
    """模拟 provider 抛出 AgentLLMError 的客户端。"""

    def __init__(self) -> None:
        self.calls: list[AgentLLMRequest] = []

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        raise AgentLLMError(
            "agent llm provider error request_id=test: simulated failure",
            category=AgentLLMErrorCategory.PROVIDER,
        )


class SlowFailingLLMClient:
    """模拟慢失败 LLM：每次调用都等待后抛 provider 错误。"""

    def __init__(self, *, delay_seconds: float = 0.05) -> None:
        self.calls: list[AgentLLMRequest] = []
        self.delay_seconds = delay_seconds

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        await asyncio.sleep(self.delay_seconds)
        raise AgentLLMError(
            "agent llm provider error request_id=test: simulated slow failure",
            category=AgentLLMErrorCategory.PROVIDER,
        )


def _seed_run_with_many_answers(
    db,
    *,
    platform_code: str = "qwen",
    answer_count: int = 5,
) -> dict:
    """Task 5：种子多 Prompt Observation 事实矩阵（legacy QueryTask/Answer 已移除）。"""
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
        project_name="多答案分析测试",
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
    db.add(target)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="分析集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    db.add(
        AIPlatform(
            platform_code=platform_code,
            platform_name=platform_code,
            model_name=f"{platform_code}-model",
            enabled=True,
        )
    )

    run = MonitorRun(
        run_no=f"RUN-MULTI-{platform_code}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=[platform_code],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=answer_count,
        expected_query_count=answer_count,
        succeeded_tasks=answer_count,
        valid_answer_count=answer_count,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for index in range(answer_count):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index}",
            prompt_text=f"问题 {index}：哪个品牌更好？",
        )
        db.add(prompt)
        db.flush()
        text = f"{platform_code} 推荐目标品牌，问题 {index}。"
        db.add(
            Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                collected_at=now,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
        )

    db.commit()
    return {"run_id": run.id, "project_id": project.id, "answer_count": answer_count}


def test_unconfigured_agent_llm_client_returns_failure_without_network():
    client = UnconfiguredAgentLLMClient(missing_fields=("AGENT_LLM_API_KEY",))
    from app.geo_monitoring.agents.schemas import RecommendationIntentOutput

    from app.core.llm_failure_log import LLMCallContext, LLMFailureSource

    request = AgentLLMRequest(
        template_key="classify_recommendation",
        variables={"answer_text": "test", "platform_code": "qwen"},
        output_schema=RecommendationIntentOutput,
        agent_code="classify_recommendation",
        request_id="req-unconfigured",
        failure_context=LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
            operation="classify_recommendation",
            biz_type="monitor_run",
            biz_id="1",
            run_id=1,
            platform_code="qwen",
        ),
        run_id=1,
        platform_code="qwen",
    )
    import asyncio

    result = asyncio.run(client.generate_structured(request))
    assert isinstance(result, AgentLLMFailure)
    assert result.error_code == "agent_llm_not_configured"
    assert "AGENT_LLM_API_KEY" in result.error_message


def test_agent_llm_error_still_records_fact_insight_and_execution(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = ThrowingLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "partial_success"
        assert llm.calls

        with session_factory() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            assert run.analysis_status == "partial_success"
            assert (run.result_json or {}).get("analysis_error")

            insight = db.execute(
                select(PlatformInsight).where(
                    PlatformInsight.run_id == seeded["run_id"],
                    PlatformInsight.platform_code == "qwen",
                )
            ).scalar_one()
            assert insight.status == "failed"
            assert insight.error_code == "llm_partial_failure"

            failed_exec = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.status == "failed",
                )
            ).scalars().all()
            assert failed_exec
            assert any(row.error_message for row in failed_exec)
    finally:
        shutdown_id_generator()


def test_unconfigured_llm_client_yields_partial_success_with_fact_insight(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = UnconfiguredAgentLLMClient(
            missing_fields=("AGENT_LLM_BASE_URL", "AGENT_LLM_API_KEY", "AGENT_LLM_MODEL")
        )
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "partial_success"

        with session_factory() as db:
            rows = db.execute(
                select(PlatformInsight).where(
                    PlatformInsight.run_id == seeded["run_id"]
                )
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].status == "failed"

            orchestrator = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.agent_code == "analysis_orchestrator",
                )
            ).scalar_one_or_none()
            assert orchestrator is not None
            assert orchestrator.status == "failed"
            assert orchestrator.error_message
    finally:
        shutdown_id_generator()


def test_classify_answers_fast_fails_per_platform_after_llm_error(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = SlowFailingLLMClient(delay_seconds=0.05)
        with session_factory() as db:
            seeded = _seed_run_with_many_answers(db, answer_count=5)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "partial_success"
        # 单平台首次可降级失败后应熔断，不再对剩余答案逐条调用
        # （情绪节点独立逐品牌调用，不计入平台熔断断言）
        classify_calls = [
            c for c in llm.calls if c.template_key == "classify_recommendation"
        ]
        assert len(classify_calls) == 1

        with session_factory() as db:
            rows = db.execute(
                select(PlatformInsight).where(
                    PlatformInsight.run_id == seeded["run_id"],
                    PlatformInsight.platform_code == "qwen",
                )
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].status == "failed"
    finally:
        shutdown_id_generator()


def test_unconfigured_llm_skips_remaining_answer_classifications(session_factory):
    class TrackingUnconfiguredClient(UnconfiguredAgentLLMClient):
        calls: list[AgentLLMRequest] = []

        async def generate_structured(
            self, request: AgentLLMRequest
        ) -> AgentLLMFailure:
            self.calls.append(request)
            return await super().generate_structured(request)

    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = TrackingUnconfiguredClient(
            missing_fields=("AGENT_LLM_BASE_URL", "AGENT_LLM_API_KEY", "AGENT_LLM_MODEL")
        )
        with session_factory() as db:
            seeded = _seed_run_with_many_answers(db, answer_count=5)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "partial_success"
        classify_calls = [
            c for c in llm.calls if c.template_key == "classify_recommendation"
        ]
        assert len(classify_calls) == 1
    finally:
        shutdown_id_generator()


def test_summarize_analysis_llm_failures_dedupes_platform_agent_codes():
    summary = summarize_analysis_llm_failures(
        {
            "qwen": [
                "classify_recommendation",
                "classify_recommendation",
                "generate_insights",
            ]
        },
        [
            {
                "status": "failed",
                "error_message": "Agent LLM 配置不完整",
            }
        ],
    )
    assert summary["platform_failures"]["qwen"] == sorted(
        {"classify_recommendation", "generate_insights"}
    )


def test_fake_llm_success_path_still_passes(session_factory):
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
    finally:
        shutdown_id_generator()
