"""保留的分析阶段 LLM 降级语义测试。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
    UnconfiguredAgentLLMClient,
)
from app.geo_monitoring.agents.schemas import DomainSourceTypeLLMOutput
from app.geo_monitoring.services.analysis import run_analysis, summarize_analysis_llm_failures


class ThrowingLLMClient:
    """保留公共测试夹具：模拟 provider 直接抛出错误。"""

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


def _domain_request() -> AgentLLMRequest:
    return AgentLLMRequest(
        template_key="classify_domain_source_types",
        variables={"items_json": "[]"},
        output_schema=DomainSourceTypeLLMOutput,
        agent_code="classify_domain_source_types",
        request_id="req-unconfigured",
        failure_context=LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
            operation="classify_domain_source_types",
            biz_type="monitor_run",
            biz_id="1",
            run_id=1,
        ),
        run_id=1,
    )


def test_unconfigured_agent_llm_client_returns_failure_without_network():
    client = UnconfiguredAgentLLMClient(missing_fields=("AGENT_LLM_API_KEY",))

    result = asyncio.run(client.generate_structured(_domain_request()))

    assert result.error_code == "agent_llm_not_configured"
    assert result.input_metadata["agent_code"] == "classify_domain_source_types"


def test_brand_sentiment_llm_failure_does_not_create_platform_insight(session_factory):
    """品牌情绪是独立可降级能力，失败不生成旧洞察也不降级 Run。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.agents.test_graph import _seed_run
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db)
        with session_factory() as db:
            result = run_analysis(
                db,
                seeded["run_id"],
                llm_client=UnconfiguredAgentLLMClient(
                    missing_fields=("AGENT_LLM_API_KEY",)
                ),
            )

        assert result["analysis_status"] == "completed"
        with session_factory() as db:
            assert db.execute(
                select(PlatformInsight).where(PlatformInsight.run_id == seeded["run_id"])
            ).scalars().all() == []
    finally:
        shutdown_id_generator()


def test_summarize_analysis_llm_failures_keeps_retained_agent_codes():
    summary = summarize_analysis_llm_failures(
        {"qwen": ["source_domain_classifier", "source_domain_classifier"]},
        [{"status": "failed", "error_message": "分类服务不可用"}],
    )

    assert summary["failed_agents"] == ["source_domain_classifier"]
    assert summary["platform_failures"] == {"qwen": ["source_domain_classifier"]}
    assert summary["message"] == "分类服务不可用"
