"""LangGraph 分析 Agent 编排测试。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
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
    AnswerCitation,
    AnswerProviderBrandRanking,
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
    ) -> None:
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
            from app.geo_monitoring.agents.schemas import BrandSentimentPhrasesLLMOutput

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
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for index, platform_code in enumerate(platforms):
        task_status = "success" if with_valid_answers else "failed"
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"analysis-{run.id}-{platform_code}",
            status=task_status,
            # 强制写合法 contains_brand 快照（Task 5：分析侧严格读取）
            request_json={"contains_brand": contains_brand},
            completed_at=now if with_valid_answers else None,
            finished_at=now if with_valid_answers else None,
        )
        db.add(task)
        db.flush()

        if with_valid_answers:
            text = "" if empty_answer_text else f"{platform_code} 推荐目标品牌，优于竞品B。"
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
                        is_mentioned=bool(text),
                        mention_count=1 if text else 0,
                        first_position=0 if text else None,
                    ),
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=competitor.id,
                        is_mentioned="竞品B" in text,
                        mention_count=1 if "竞品B" in text else 0,
                        first_position=10 if "竞品B" in text else None,
                    ),
                ]
            )
            if text:
                db.add(
                    AnswerCitation(
                        answer_id=answer.id,
                        citation_no=1,
                        title="引用",
                        url="https://example.com/article",
                        domain="example.com",
                        source_type="web",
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
        rows = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"]
            )
        ).scalars().all()
        statuses = {row.platform_code: row.status for row in rows}
        assert statuses["qwen"] == "completed"
        assert statuses["deepseek"] == "partial_success"


def test_analysis_llm_requests_disable_thinking(session_factory):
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


def test_metric_snapshots_include_single_recommendation_combined_rate_per_platform(
    session_factory,
):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert result["analysis_status"] == "completed"

        rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "recommendation_combined_rate",
                MetricSnapshot.platform_code == "qwen",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        assert len(rows) == 1


def test_metric_snapshot_upsert_revives_soft_deleted_row(session_factory):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        first = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert first["analysis_status"] == "completed"

    with session_factory() as db:
        row = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "recommendation_combined_rate",
                MetricSnapshot.platform_code == "qwen",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalar_one()
        row.is_deleted = True
        row.deleted_at = datetime.now(timezone.utc)
        db.commit()

    with session_factory() as db:
        second = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert second["analysis_status"] == "completed"

    with session_factory() as db:
        rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "recommendation_combined_rate",
                MetricSnapshot.platform_code == "qwen",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        assert len(rows) == 1


def test_rerun_is_idempotent_and_preserves_execution_history(session_factory):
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
        platform_rows = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"]
            )
        ).scalars().all()
        assert len(platform_rows) == 1
        first_rate = platform_rows[0].brand_mention_rate

        execution = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "classify_recommendation",
                AgentExecution.platform_code == "qwen",
            )
        ).scalar_one()
        history = (execution.input_snapshot or {}).get("execution_history") or []
        assert len(history) >= 1
        assert platform_rows[0].brand_mention_rate == first_rate


def test_graph_state_is_json_serializable(session_factory):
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


def test_calculate_metrics_uses_deterministic_functions_not_llm(session_factory):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    with session_factory() as db:
        row = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"],
                PlatformAnalysis.platform_code == "qwen",
            )
        ).scalar_one()
        assert row.valid_answer_count == 1
        assert row.brand_mention_rate > Decimal("0")
        assert row.summary_json is not None

    insight_calls = [c for c in llm.calls if c.template_key == "generate_insights"]
    # 情感由 provider sentiment 决定，不再调用 classify_sentiment LLM
    sentiment_calls = [c for c in llm.calls if c.template_key == "classify_sentiment"]
    assert sentiment_calls == []
    assert insight_calls
    assert result["analysis_status"] == "completed"


class _CrashingLLMClient:
    """LLM 抛出非 AgentLLMError 的异常，模拟 worker 中途崩溃。"""

    async def generate_structured(self, request: AgentLLMRequest):  # type: ignore[no-untyped-def]
        raise RuntimeError("LLM exploded mid-analysis")


def test_deterministic_metrics_persisted_before_llm_survive_crash(session_factory):
    """LLM 阶段崩溃时，确定性指标已在 LLM 之前落库（test #6）。

    calculate_metrics 后、LLM 节点之前先 upsert PlatformAnalysis/SourceStat/
    PromptCompetitiveness/MetricSnapshot，保证逃逸异常或 worker 中断时
    geo_platform_analysis 非空，dashboard 不再返回 analysis: null。
    """
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        with pytest.raises(RuntimeError):
            run_analysis(db, seeded["run_id"], llm_client=_CrashingLLMClient())

    with session_factory() as db:
        rows = db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == seeded["run_id"]
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].platform_code == "qwen"
        assert rows[0].valid_answer_count == 1
        # 确定性指标已落库（LLM 未参与）
        assert rows[0].brand_mention_count == 1
        # 早落库阶段状态为 running，LLM 崩溃后未被 persist_results 覆盖
        assert rows[0].status == "running"
        # 洞察字段尚未填充（LLM 崩溃）
        assert rows[0].improvement_json is None

        # 指标快照也在 LLM 前落库
        snapshots = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_visibility",
            )
        ).scalars().all()
        assert len(snapshots) == 1


def _seed_molizhishu_run(
    db,
    *,
    competitor_count: int = 1,
    platforms: tuple[str, ...] = ("qwen",),
) -> dict[str, Any]:
    """构造 molizhishu 采集 Run：target + N 个竞品，每答案落地 provider 品牌排名。"""
    project = MonitorProject(
        project_name="综合排名快照测试",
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
    competitors = [
        Brand(
            project_id=project.id,
            brand_name=f"竞品{chr(ord('A') + i)}",
            brand_type="competitor",
            status="active",
        )
        for i in range(competitor_count)
    ]
    db.add_all([target, *competitors])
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
        run_no=f"RUN-SNAPSHOT-{competitor_count}",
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
        collection_source="molizhishu",
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"snapshot-{run.id}-{platform_code}",
            status="success",
            # 强制写合法 contains_brand 快照（Task 5：分析侧严格读取）
            request_json={"contains_brand": False},
            completed_at=now,
            finished_at=now,
        )
        db.add(task)
        db.flush()

        answer = Answer(
            task_id=task.id,
            platform_code=platform_code,
            prompt_id=prompt.id,
            raw_text=f"{platform_code} 推荐目标品牌",
            normalized_text=f"{platform_code} 推荐目标品牌",
            model_name=f"{platform_code}-model",
        )
        db.add(answer)
        db.flush()

        # molizhishu provider 品牌排名：目标 rank=1，竞品 rank=2..N
        rankings = [
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=target.id,
                provider_brand_name=target.brand_name,
                normalized_brand_name=target.brand_name,
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=1,
                effective_rank=1,
                effective_rank_source="all_rankings",
            )
        ]
        for offset, comp in enumerate(competitors):
            rank = offset + 2
            rankings.append(
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=comp.id,
                    provider_brand_name=comp.brand_name,
                    normalized_brand_name=comp.brand_name,
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=True,
                    all_rank=rank,
                    effective_rank=rank,
                    effective_rank_source="all_rankings",
                )
            )
        db.add_all(rankings)

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "competitor_brand_ids": [c.id for c in competitors],
        "platforms": platforms,
    }


def test_molizhishu_run_persists_brand_comprehensive_rank_snapshots(session_factory):
    """molizhishu Run 分析收尾后，每个配置品牌写入整体 + 各平台单平台 brand_comprehensive_rank 快照。"""
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db, competitor_count=1, platforms=("qwen", "deepseek"))

    with session_factory() as db:
        result = run_analysis(db, seeded["run_id"], llm_client=llm)

    assert result["analysis_status"] == "completed"

    with session_factory() as db:
        rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()

        expected_brand_ids = {seeded["target_brand_id"]} | set(
            seeded["competitor_brand_ids"]
        )
        assert {row.brand_id for row in rows} == expected_brand_ids
        assert all(row.prompt_id is None for row in rows)
        assert all(row.metric_value is not None for row in rows)
        scope_by_brand = {}
        for row in rows:
            scope_by_brand.setdefault(row.brand_id, set()).add(row.platform_code)
        for brand_id in expected_brand_ids:
            # 整体(NULL) + qwen + deepseek 三条快照
            assert scope_by_brand[brand_id] == {None, "qwen", "deepseek"}

        # 整体与单平台独立聚合：整体 rank_observation_count=2（两平台各一），
        # 单平台 rank_observation_count=1，明单平台并非从整体过滤得到。
        def _metric_json(brand_id, scope):
            return next(
                r.metric_json
                for r in rows
                if r.brand_id == brand_id and r.platform_code == scope
            )
        target_id = seeded["target_brand_id"]
        assert _metric_json(target_id, None)["rank_observation_count"] == 2
        assert _metric_json(target_id, "qwen")["rank_observation_count"] == 1
        assert _metric_json(target_id, "deepseek")["rank_observation_count"] == 1


def test_molizhishu_reanalysis_comprehensive_rank_is_idempotent(session_factory):
    """同一 Run 强制重分析后不产生重复行，活动快照数量稳定。"""
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db, competitor_count=1, platforms=("qwen", "deepseek"))

    with session_factory() as db:
        first = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert first["analysis_status"] == "completed"

    def _active_count():
        with session_factory() as s:
            return int(
                s.execute(
                    select(func.count()).select_from(MetricSnapshot).where(
                        MetricSnapshot.run_id == seeded["run_id"],
                        MetricSnapshot.metric_code == "brand_comprehensive_rank",
                        MetricSnapshot.is_deleted.is_(False),
                    )
                ).scalar()
            )

    first_active = _active_count()
    with session_factory() as db:
        second = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert second["analysis_status"] == "completed"
    # 重分析幂等，活动快照数量不变
    assert _active_count() == first_active


def test_molizhishu_force_reanalyze_soft_deletes_stale_competitor_snapshot(
    session_factory,
):
    """强制重分析对 brand_comprehensive_rank 快照幂等：被降级为 candidate 的旧竞品快照软删。"""
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db, competitor_count=2)
        demoted_id = seeded["competitor_brand_ids"][0]
        remaining_id = seeded["competitor_brand_ids"][1]
        target_id = seeded["target_brand_id"]

    with session_factory() as db:
        first = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert first["analysis_status"] == "completed"

    # 第一次分析后：目标 + 两个竞品都落快照
    with session_factory() as db:
        rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        assert {row.brand_id for row in rows} == {target_id, demoted_id, remaining_id}

    # 将其中一个竞品降级为 candidate
    with session_factory() as db:
        demoted = db.get(Brand, demoted_id)
        demoted.brand_type = "candidate"
        db.commit()

    # 强制重分析：不应触发唯一索引冲突
    with session_factory() as db:
        second = run_analysis(db, seeded["run_id"], llm_client=llm)
        assert second["analysis_status"] == "completed"

    with session_factory() as db:
        active = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        assert {row.brand_id for row in active} == {target_id, remaining_id}

        # 旧竞品的整体 + 单平台快照仍存在但被软删（无重复行、无唯一索引冲突）
        demoted_rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == seeded["run_id"],
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == demoted_id,
            )
        ).scalars().all()
        # 单平台 Run：整体(NULL) + qwen 两条均被软删
        assert len(demoted_rows) == 2
        assert {row.platform_code for row in demoted_rows} == {None, "qwen"}
        assert all(row.is_deleted is True for row in demoted_rows)


def test_molizhishu_comprehensive_rank_reanalysis_soft_deletes_stale_per_platform_snapshot(
    session_factory,
):
    """Run 平台集合减少后，已不属于当前平台的单平台综合排名快照被软删，整体快照保留。"""
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db, competitor_count=1, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]

    with session_factory() as db:
        first = run_analysis(db, run_id, llm_client=llm)
        assert first["analysis_status"] == "completed"

    # 第一次：整体 + qwen + deepseek 全部写入
    with session_factory() as db:
        active = db.execute(
            select(MetricSnapshot.platform_code).where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == target_id,
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        assert set(active) == {None, "qwen", "deepseek"}

    # Run 平台集合从 [qwen, deepseek] 缩减为 [qwen]
    with session_factory() as db:
        run = db.get(MonitorRun, run_id)
        run.platform_codes = ["qwen"]
        db.commit()

    with session_factory() as db:
        second = run_analysis(db, run_id, llm_client=llm)
        assert second["analysis_status"] == "completed"

    with session_factory() as db:
        active = db.execute(
            select(MetricSnapshot.platform_code).where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == target_id,
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalars().all()
        # 整体(NULL) 不因平台集合变化被误删，仅 deepseek 单平台被清理
        assert set(active) == {None, "qwen"}

        deepseek_rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == target_id,
                MetricSnapshot.platform_code == "deepseek",
            )
        ).scalars().all()
        assert len(deepseek_rows) == 1
        assert deepseek_rows[0].is_deleted is True


def test_molizhishu_comprehensive_rank_reanalysis_soft_deletes_stale_scope_without_valid_answer(
    session_factory,
):
    """重分析后某仍选平台本次无有效 Anser 时，旧单平台快照被软删，单平台趋势不再返回陈旧排名。

    run.platform_codes 仍含 deepseek，但本次 deepseek 无有效 Anser -> 该 scope 全品牌 comprehensive_rank=None，
    不写新行；旧 deepseek 快照必须被软删，否则单平台趋势返回陈旧名次。
    """
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_molizhishu_run(db, competitor_count=1, platforms=("qwen", "deepseek"))
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]

    with session_factory() as db:
        first = run_analysis(db, run_id, llm_client=llm)
        assert first["analysis_status"] == "completed"

    def _active_scopes(brand_id):
        with session_factory() as s:
            rows = s.execute(
                select(MetricSnapshot.platform_code).where(
                    MetricSnapshot.run_id == run_id,
                    MetricSnapshot.metric_code == "brand_comprehensive_rank",
                    MetricSnapshot.brand_id == brand_id,
                    MetricSnapshot.is_deleted.is_(False),
                )
            ).scalars().all()
            return set(rows)

    # 首次：整体 + qwen + deepseek 均写入
    assert _active_scopes(target_id) == {None, "qwen", "deepseek"}

    # 把 deepseek 的 Anser 正文置空 -> deepseek 无有效 Anser，但 run.platform_codes 仍含 deepseek
    with session_factory() as db:
        ans = db.execute(
            select(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(QueryTask.run_id == run_id, QueryTask.platform_code == "deepseek")
        ).scalar_one()
        ans.normalized_text = ""
        ans.raw_text = ""
        db.commit()

    with session_factory() as db:
        run_analysis(db, run_id, llm_client=llm)

    # deepseek 本次无有效 Anser：旧 deepseek 单平台快照被软删；整体与 qwen 仍 active
    assert _active_scopes(target_id) == {None, "qwen"}
    with session_factory() as db:
        deepseek_rows = db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.brand_id == target_id,
                MetricSnapshot.platform_code == "deepseek",
            )
        ).scalars().all()
        assert len(deepseek_rows) == 1
        assert deepseek_rows[0].is_deleted is True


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
    """新 schema Run：保留 Answer 供分析图跑通，同时具备 Observation 事实。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    ensure_fact_tables(db)
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    assert run is not None
    run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
    run.normalization_version = CURRENT_NORMALIZATION_VERSION
    run.metric_version = 1
    run.fact_integrity_status = "pending"
    run.collection_source = "official"

    answer = db.execute(
        select(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(QueryTask.run_id == run.id, QueryTask.platform_code == "qwen")
    ).scalar_one()
    observation = Observation(
        id=next_segment_id(),
        project_id=run.project_id,
        run_id=run.id,
        prompt_id=answer.prompt_id,
        platform_code="qwen",
        status="success",
        is_valid=True,
        contains_brand=True,
        raw_text=answer.normalized_text,
        normalized_text=answer.normalized_text,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.commit()
    return seeded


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

            platform_rows = list(
                db.execute(
                    select(PlatformAnalysis).where(
                        PlatformAnalysis.run_id == seeded["run_id"]
                    )
                )
                .scalars()
                .all()
            )
            assert platform_rows == []
    finally:
        shutdown_id_generator()
