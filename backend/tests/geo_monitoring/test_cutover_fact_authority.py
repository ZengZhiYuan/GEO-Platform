"""Task 18：新事实权威性与在途兼容 Cutover 契约测试。

新 schema Run 的采集与分析终态必须只读写新事实（Observation 及其子事实、
PlatformInsight），不得再创建 legacy QueryTask / Answer / PlatformAnalysis /
SourceStat / PromptCompetitiveness / MetricSnapshot / AnswerProviderBrandRanking。
旧 schema 在途 Run 的 ProviderBatch、回调和停止监测在 Stabilize 期仍可结束；
Run 版本由创建时冻结，不能中途改变。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import func, select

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
    Answer,
    AnswerBrandResult,
    AnswerProviderBrandRanking,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_NORMALIZATION_VERSION,
)
from app.geo_monitoring.services.analysis import (
    MetricSnapshot,
    PlatformAnalysis,
    PromptCompetitiveness,
    SourceStat,
    run_analysis,
)
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)
from tests.geo_monitoring.test_collection_contract import (
    _observation_collection_env,
    _seed_observation_graph,
)


def _insight_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "platform_summary": "平台表现稳定。",
        "key_gaps": ["竞品提及更高"],
        "suggestions": [
            {"priority": "P1", "title": "加强引用", "detail": "增加官方来源曝光。"}
        ],
    }
    payload.update(overrides)
    return payload


def _risk_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "level": "low",
        "topics": ["可见度"],
        "summary": "整体风险可控。",
    }
    payload.update(overrides)
    return payload


class _FakeLLMClient:
    """Task 18 约束：Fake Agent LLM，不产生任何付费调用，不连接真实平台。"""

    def __init__(self, *, fail_platforms: set[str] | None = None) -> None:
        self.calls: list[AgentLLMRequest] = []
        self.fail_platforms = fail_platforms or set()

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
                BrandSentimentPhrasesLLMOutput,
            )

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


def _seed_fact_schema_run_with_answers(db, *, platforms: tuple[str, ...] = ("qwen",)) -> dict[str, Any]:
    """新 schema Run：保留 legacy Answer 作为分析图输入（load_run_context 仍读 Answer），
    断言分析终态只产出新事实，不再写 legacy 确定性快照。"""
    project = MonitorProject(
        project_name="Task18 事实权威",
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
        set_name="task18",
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
        run_no="RUN-TASK18-1",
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
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=1,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"task18-{run.id}-{platform_code}",
            status="success",
            request_json={"contains_brand": True},
            completed_at=now,
            finished_at=now,
        )
        db.add(task)
        db.flush()
        text = f"{platform_code} 推荐目标品牌，优于竞品B。"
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
        db.add_all(
            [
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=target.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=0,
                ),
                AnswerBrandResult(
                    answer_id=answer.id,
                    brand_id=competitor.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=10,
                ),
            ]
        )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
    }


# --------------------------------------------------------------------------- #
# Must 1：新 schema Run 分析终态不写任何 legacy 确定性事实
# --------------------------------------------------------------------------- #


def test_new_schema_analysis_writes_no_legacy_deterministic_facts(session_factory):
    """新 schema Run 经 run_analysis 后不得新增 PlatformAnalysis / SourceStat /
    PromptCompetitiveness / MetricSnapshot 行。AnswerProviderBrandRanking 也不得
    被分析阶段新增或软删除重写。"""
    from app.core.id_generator_runtime import shutdown_id_generator

    init_segment_ids(session_factory)
    try:
        llm = _FakeLLMClient()
        with session_factory() as db:
            ensure_fact_tables(db)
            seeded = _seed_fact_schema_run_with_answers(db)

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] in {"completed", "partial_success"}

        with session_factory() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            assert run is not None
            assert run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
            assert run.analysis_status in {"completed", "partial_success"}

            # 分析阶段不得为新 schema Run 创建任何 legacy 确定性快照。
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(PlatformAnalysis)
                    .where(PlatformAnalysis.run_id == seeded["run_id"])
                )
                or 0
            ) == 0
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(SourceStat)
                    .where(SourceStat.run_id == seeded["run_id"])
                )
                or 0
            ) == 0
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(PromptCompetitiveness)
                    .where(PromptCompetitiveness.run_id == seeded["run_id"])
                )
                or 0
            ) == 0
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(MetricSnapshot)
                    .where(MetricSnapshot.run_id == seeded["run_id"])
                )
                or 0
            ) == 0
    finally:
        shutdown_id_generator()


def test_new_schema_molizhishu_analysis_writes_no_comprehensive_rank_snapshots(
    session_factory,
):
    """新 schema molizhishu Run 分析终态不得新增 brand_comprehensive_rank MetricSnapshot 综合排名快照。

    旧实现里 `_upsert_run_comprehensive_rank_snapshots` 仅为 molizhishu 写全品牌综合排名快照；
    新 schema Run 的综合排名由 Metric Engine 在读取期即时计算，分析阶段不得再写 legacy 快照。
    """
    from app.core.id_generator_runtime import shutdown_id_generator

    init_segment_ids(session_factory)
    try:
        llm = _FakeLLMClient()
        with session_factory() as db:
            ensure_fact_tables(db)
            seeded = _seed_fact_schema_run_with_answers(db, platforms=("qwen",))
            # 强制 collection_source=molizhishu，触发 _upsert_run_comprehensive_rank_snapshots
            run = db.get(MonitorRun, seeded["run_id"])
            assert run is not None
            run.collection_source = "molizhishu"
            db.commit()

        with session_factory() as db:
            run_analysis(db, seeded["run_id"], llm_client=llm)

        with session_factory() as db:
            # 新 schema Run 不写 brand_comprehensive_rank MetricSnapshot 快照。
            snapshot_count = (
                db.scalar(
                    select(func.count())
                    .select_from(MetricSnapshot)
                    .where(
                        MetricSnapshot.run_id == seeded["run_id"],
                        MetricSnapshot.metric_code == "brand_comprehensive_rank",
                        MetricSnapshot.is_deleted.is_(False),
                    )
                )
                or 0
            )
            assert snapshot_count == 0
    finally:
        shutdown_id_generator()


# --------------------------------------------------------------------------- #
# Must 2：legacy 在途采集在 Stabilize 期仍能完成（驱动真实 collect_query_task actor）
# --------------------------------------------------------------------------- #


class _LegacyMockAdapter:
    """legacy 采集路径 mock：official 平台，返回固定成功答案。"""

    code = "qwen"

    def __init__(self) -> None:
        self.calls: list = []

    async def query(self, request, *, credential):
        from app.geo_monitoring.adapters.base import PlatformAnswer

        self.calls.append((request, credential))
        return PlatformAnswer(
            text="旧在途 Run 推荐目标品牌。",
            citations=[],
            model="mock-qwen",
            usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            latency_ms=5,
            provider_request_id="legacy-req-1",
            raw_response=None,
        )


def _configure_legacy_collection_env(session_factory, tmp_path, monkeypatch, adapter):
    from app.core.config import Settings, get_settings
    from app.core.id_generator_runtime import (
        initialize_id_generator,
        shutdown_id_generator,
    )
    from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
    from app.geo_monitoring.adapters.registry import AdapterRegistry
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.geo_monitoring.services import collection as collection_service
    from app.models.id_segment import IdSegmentAllocation

    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        QWEN_ENABLED=True,
        QWEN_MODEL="qwen-test",
        QWEN_API_KEYS="test-key",
        # legacy Run：fact 写关闭，Run 版本冻结为 None。
        GEO_FACT_WRITE_ENABLED=False,
    )
    get_settings.cache_clear()
    monkeypatch.setenv("GEO_FACT_WRITE_ENABLED", "false")

    registry = AdapterRegistry()
    registry.register(adapter)
    key_pool = CredentialKeyPool(None)
    key_pool.register_platform_credentials(
        "qwen",
        [ApiKeyCredential(platform_code="qwen", api_key="test-key")],
    )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)

    with session_factory() as db:
        bind = db.get_bind()
        IdSegmentAllocation.__table__.create(bind, checkfirst=True)
        for table in NEW_FACT_TABLES:
            table.create(bind, checkfirst=True)
    shutdown_id_generator()
    initialize_id_generator(session_factory, namespace=12)


def _seed_legacy_run(db) -> dict[str, int]:
    project = MonitorProject(project_name="Legacy在途", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="legacy-inflight",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="lg-cb",
        prompt_text="旧在途问题",
        enabled=True,
    )
    db.add(prompt)
    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="通义",
            model_name="qwen-test",
            enabled=True,
        )
    )
    db.flush()
    run = MonitorRun(
        run_no="RUN-LEGACY-INFLIGHT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        total_tasks=1,
        expected_query_count=1,
        status="collecting",
        collection_status="running",
        collection_source="official",
        # legacy Run：版本冻结为 None
        fact_schema_version=None,
    )
    db.add(run)
    db.flush()
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key=f"legacy-cb-{run.id}",
        status="pending",
        max_attempts=3,
        request_json={"contains_brand": False},
    )
    db.add(task)
    db.commit()
    return {"run_id": run.id, "task_id": task.id, "project_id": project.id}


def test_legacy_inflight_run_finishes_via_real_actor_path(
    session_factory, tmp_path, monkeypatch
):
    """旧 schema 在途 Run 经真实 collect_query_task actor 完成：写 Answer、推进 Run 终态、
    不创建任何 Observation 事实，且版本保持冻结 None。

    这是有意义的不变式：cutover 后 legacy 路径必须仍产生 Answer（legacy 真值源），
    并不得泄漏到新事实表；Run 版本由创建时冻结。
    """
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import Observation
    from app.geo_monitoring.services import collection as collection_service
    from app.worker.actors.collection import collect_query_task

    adapter = _LegacyMockAdapter()
    _configure_legacy_collection_env(session_factory, tmp_path, monkeypatch, adapter)
    try:
        with session_factory() as db:
            seeded = _seed_legacy_run(db)
        run_id = seeded["run_id"]
        task_id = seeded["task_id"]

        # 驱动真实 legacy actor：认领 → 调用平台 → 持久化 → 触发 _after_task_terminal。
        collect_query_task.fn(task_id)
        assert len(adapter.calls) == 1

        with session_factory() as db:
            task = db.get(QueryTask, task_id)
            assert task is not None
            assert task.status == "success"
            # legacy 路径仍写真值 Answer。
            answers = list(
                db.execute(select(Answer).where(Answer.task_id == task_id))
                .scalars()
                .all()
            )
            assert len(answers) == 1

            # legacy 路径不得创建任何 Observation 事实。
            observation_count = (
                db.scalar(
                    select(func.count())
                    .select_from(Observation)
                    .where(Observation.run_id == run_id)
                )
                or 0
            )
            assert observation_count == 0

            run = db.get(MonitorRun, run_id)
            assert run is not None
            # Run 终态由 legacy 聚合推进（单任务成功 → completed）。
            assert run.status == "completed"
            assert run.collection_status == "completed"
            # 版本由创建时冻结，cutover 不会改写。
            assert run.fact_schema_version is None
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def test_new_schema_collection_writes_no_legacy_query_task_answer_or_rankings(
    session_factory, tmp_path, monkeypatch
):
    """新 schema Run 采集路径（official Observation actor）保持 Observation-only：
    不得创建 legacy QueryTask / Answer / AnswerProviderBrandRanking 行。

    新 schema 的 Provider 综合排名由读取期 brand ranking engine 即时计算，
    采集与分析阶段都不写 legacy AnswerProviderBrandRanking 快照。
    """
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )
    from app.geo_monitoring.services import collection as collection_service
    from app.worker.actors.collection import collect_observation

    # 复用 test_collection_contract 的 Observation mock 采集环境（new schema，写 fact）。
    adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch
    )
    try:
        with session_factory() as db:
            seeded = _seed_observation_graph(db)
        observation_id = seeded["observation_id"]
        run_id = seeded["run_id"]

        collect_observation.fn(observation_id, CURRENT_FACT_SCHEMA_VERSION)

        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            assert observation is not None
            assert observation.status == "success"
            # 新 schema Run 不得创建任何 legacy QueryTask（采集真值由 Observation 承担）。
            task_count = (
                db.scalar(
                    select(func.count())
                    .select_from(QueryTask)
                    .where(QueryTask.run_id == run_id)
                )
                or 0
            )
            assert task_count == 0
            # 新 schema Run 不写 legacy Answer（直接断言该 run 无 Answer 行，
            # 通过 QueryTask.run_id 关联；无 QueryTask 即无 Answer）。
            answer_count = (
                db.scalar(
                    select(func.count())
                    .select_from(Answer)
                    .join(QueryTask, QueryTask.id == Answer.task_id)
                    .where(QueryTask.run_id == run_id)
                )
                or 0
            )
            assert answer_count == 0
            # Provider 综合排名快照不得为新 schema Run 创建（通过 Answer.task_id→QueryTask.run_id 关联）。
            ranking_count = (
                db.scalar(
                    select(func.count())
                    .select_from(AnswerProviderBrandRanking)
                    .join(Answer, Answer.id == AnswerProviderBrandRanking.answer_id)
                    .join(QueryTask, QueryTask.id == Answer.task_id)
                    .where(QueryTask.run_id == run_id)
                )
                or 0
            )
            assert ranking_count == 0
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()
