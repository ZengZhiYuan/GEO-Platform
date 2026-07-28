"""分析链路在 Agent LLM 失败/未配置时仍落库确定性指标的测试。"""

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
    Answer,
    AnswerBrandResult,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    MetricSnapshot,
    PlatformAnalysis,
    PromptCompetitiveness,
    SourceStat,
    run_analysis,
    summarize_analysis_llm_failures,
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
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"multi-{run.id}-{index}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        text = f"{platform_code} 推荐目标品牌，问题 {index}。"
        answer = Answer(
            task_id=task.id,
            platform_code=platform_code,
            prompt_id=prompt.id,
            raw_text=text,
            normalized_text=text,
            model_name=f"{platform_code}-model",
        )
        db.add(answer)
        db.flush()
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
    return {"run_id": run.id, "project_id": project.id, "answer_count": answer_count}


def test_unconfigured_agent_llm_client_returns_failure_without_network():
    client = UnconfiguredAgentLLMClient(missing_fields=("AGENT_LLM_API_KEY",))
    from app.geo_monitoring.agents.schemas import RecommendationIntentOutput

    request = AgentLLMRequest(
        template_key="classify_recommendation",
        variables={"answer_text": "test", "platform_code": "qwen"},
        output_schema=RecommendationIntentOutput,
        agent_code="classify_recommendation",
        request_id="req-unconfigured",
    )
    import asyncio

    result = asyncio.run(client.generate_structured(request))
    assert isinstance(result, AgentLLMFailure)
    assert result.error_code == "agent_llm_not_configured"
    assert "AGENT_LLM_API_KEY" in result.error_message


def test_agent_llm_error_still_persists_deterministic_metrics(session_factory):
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

        platform_rows = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"]
            )
        ).scalars().all()
        assert len(platform_rows) == 1
        assert platform_rows[0].status == "partial_success"
        assert platform_rows[0].valid_answer_count == 1

        metric_rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        assert metric_rows

        source_rows = db.execute(
            select(SourceStat).where(SourceStat.run_id == seeded["run_id"])
        ).scalars().all()
        assert source_rows

        prompt_rows = db.execute(
            select(PromptCompetitiveness).where(
                PromptCompetitiveness.run_id == seeded["run_id"]
            )
        ).scalars().all()
        assert prompt_rows

        failed_exec = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.status == "failed",
            )
        ).scalars().all()
        assert failed_exec
        assert any(row.error_message for row in failed_exec)


def test_unconfigured_llm_client_yields_partial_success_with_metrics(session_factory):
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
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"]
            )
        ).scalars().all()
        assert len(rows) == 1

        orchestrator = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        ).scalar_one_or_none()
        assert orchestrator is not None
        assert orchestrator.status == "failed"
        assert orchestrator.error_message


def test_classify_answers_fast_fails_per_platform_after_degradable_llm_error(
    session_factory,
):
    llm = SlowFailingLLMClient(delay_seconds=0.05)
    with session_factory() as db:
        seeded = _seed_run_with_many_answers(db, answer_count=5)

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "partial_success"
    # 单平台首次可降级失败后应熔断，不再对剩余答案逐条调用
    assert len(llm.calls) == 1

    with session_factory() as db:
        rows = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"]
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].valid_answer_count == 5


def test_unconfigured_llm_skips_remaining_answer_classifications(session_factory):
    class TrackingUnconfiguredClient(UnconfiguredAgentLLMClient):
        calls: list[AgentLLMRequest] = []

        async def generate_structured(
            self, request: AgentLLMRequest
        ) -> AgentLLMFailure:
            self.calls.append(request)
            return await super().generate_structured(request)

    llm = TrackingUnconfiguredClient(
        missing_fields=("AGENT_LLM_BASE_URL", "AGENT_LLM_API_KEY", "AGENT_LLM_MODEL")
    )
    with session_factory() as db:
        seeded = _seed_run_with_many_answers(db, answer_count=5)

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "partial_success"
    assert len(llm.calls) == 1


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
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "completed"
