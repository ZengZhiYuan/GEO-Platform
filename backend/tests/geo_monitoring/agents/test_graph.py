"""监测分析图的保留能力与已废止洞察链路测试。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    BrandSentimentPhrasesLLMOutput,
    DomainSourceTypeLLMItem,
    DomainSourceTypeLLMOutput,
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


class FakeLLMClient:
    """仅实现仍被分析阶段使用的 LLM 模板。"""

    def __init__(self, *, assert_db_idle: Any | None = None) -> None:
        self.calls: list[AgentLLMRequest] = []
        self.assert_db_idle = assert_db_idle
        self.llm_saw_open_transaction = False

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        if self.assert_db_idle is not None and self.assert_db_idle.in_transaction():
            self.llm_saw_open_transaction = True
        if request.template_key == "classify_domain_source_types":
            parsed = DomainSourceTypeLLMOutput(
                items=[
                    DomainSourceTypeLLMItem(
                        domain=item["domain"], source_type="enterprise_official"
                    )
                    for item in json.loads(request.variables.get("items_json") or "[]")
                ]
            )
        elif request.template_key == "extract_brand_sentiment_phrases":
            parsed = BrandSentimentPhrasesLLMOutput(items=[])
        else:
            raise AssertionError(f"unexpected template: {request.template_key}")
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="1.0.0",
            input_metadata={
                "agent_code": request.agent_code,
                "template_key": request.template_key,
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
    collection_source: str = "official",
    provider_keyword_evaluations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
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
    for platform_code in platforms:
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"{platform_code}-model",
                enabled=True,
            )
        )
    db.flush()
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
        collection_source=collection_source,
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
                    provider_keyword_evaluations_json=provider_keyword_evaluations,
                )
            )
    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
        "platforms": platforms,
    }


def test_analysis_does_not_call_or_persist_retired_insight_tasks(session_factory):
    """新分析不再运行旧推荐分类、风险评估和平台洞察任务。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db)
        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        retired_codes = {
            "classify_recommendation",
            "assess_risk",
            "generate_insights",
        }
        assert retired_codes.isdisjoint({call.template_key for call in llm.calls})
        with session_factory() as db:
            rows = db.execute(
                select(PlatformInsight).where(PlatformInsight.run_id == seeded["run_id"])
            ).scalars().all()
        assert rows == []
    finally:
        shutdown_id_generator()


def test_no_valid_answers_skips_llm_and_records_skipped(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, with_valid_answers=False)
        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result == {
            "run_id": seeded["run_id"],
            "analysis_status": "skipped",
            "skip_reason": "no_valid_answers",
        }
        assert llm.calls == []
        with session_factory() as db:
            execution = db.execute(
                select(AgentExecution).where(
                    AgentExecution.run_id == seeded["run_id"],
                    AgentExecution.agent_code == "analysis_orchestrator",
                )
            ).scalar_one()
        assert execution.status == "skipped"
    finally:
        shutdown_id_generator()


def test_analysis_state_is_json_serializable_and_contains_no_platform_insight(
    session_factory,
):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db)
        with session_factory() as db:
            result = run_analysis(
                db, seeded["run_id"], llm_client=llm, include_state=True
            )

        state = serialize_state(result["state"])
        json.dumps(state)
        assert state["run_id"] == seeded["run_id"]
        assert "platform_insights" not in state
        assert "platform_metrics" not in state
        assert "classifications" not in state
    finally:
        shutdown_id_generator()


def test_brand_sentiment_llm_awaits_outside_database_transaction(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import Observation
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db)
        with session_factory() as db:
            llm = FakeLLMClient(assert_db_idle=db)
            db.execute(select(Observation).limit(1)).scalars().first()
            assert db.in_transaction()
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        assert llm.llm_saw_open_transaction is False
    finally:
        shutdown_id_generator()


def test_analysis_runtime_records_only_retained_stages(session_factory):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db)
        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=FakeLLMClient())
        assert result["analysis_status"] == "completed"
        with session_factory() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            runtime = (run.result_json or {}).get("analysis_runtime") or {}

        assert set(runtime["stage_durations_ms"]) >= {
            "load_run_data",
            "extract_brand_sentiment",
            "persist_results",
        }
        assert "classify_answers" not in runtime["stage_durations_ms"]
        assert "generate_insights" not in runtime["stage_durations_ms"]
        # official：sentiment LLM 调用数等于品牌级 job 数
        assert runtime["llm_call_counts"] == runtime["sentiment_llm_call_count"]
        assert runtime["sentiment_llm_call_count"] == runtime["sentiment_job_count"]
    finally:
        shutdown_id_generator()


def test_molizhishu_analysis_provider_sentiment_zero_sentiment_llm(session_factory):
    """molizhishu：graph 运行时 sentiment job 数大于零但 sentiment LLM 数为零。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=[{
                    "keyword": "推荐目标品牌",
                    "nature": "positive",
                    "context": "推荐目标品牌",
                }],
            )
        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] == "completed"
        sentiment_calls = [
            c for c in llm.calls if c.template_key == "extract_brand_sentiment_phrases"
        ]
        assert sentiment_calls == []
        with session_factory() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            runtime = (run.result_json or {}).get("analysis_runtime") or {}

        assert runtime["sentiment_job_count"] > 0
        assert runtime["sentiment_llm_call_count"] == 0
        assert runtime["llm_call_counts"] == 0
    finally:
        shutdown_id_generator()
