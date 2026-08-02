"""LangGraph 分析节点实现。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.timezone import now_store
from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    SCHEMA_VERSION,
    InsightSummaryOutput,
    RecommendationIntent,
    RecommendationIntentOutput,
    RiskAssessmentOutput,
)
from app.geo_monitoring.analysis.brands import BrandProfile
from app.geo_monitoring.analysis.dto import (
    AnswerInput,
    BrandMentionInput,
    CitationInput,
    PlatformMetricsOutput,
    RankCompetitivenessMetric,
)
from app.geo_monitoring.analysis.metrics import (
    compute_platform_metrics,
    compute_rate,
    filter_valid_answers,
)
from app.geo_monitoring.analysis.scopes import (
    ALL_VALID_METRIC_SCOPE,
    BRAND_METRIC_SCOPE,
    CALCULATION_VERSION,
    ProviderAnswerScope,
    metric_snapshot_json,
    read_contains_brand_snapshot,
)
from app.geo_monitoring.analysis.provider_rankings import (
    build_brand_mentions,
    rank_source_for,
)
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import Answer, AnswerCitation, MonitorRun, QueryTask
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_NORMALIZATION_VERSION,
)
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    MetricSnapshot,
    PlatformAnalysis,
    PromptCompetitiveness,
    SourceStat,
    load_run_context,
    serialize_state,
    summarize_analysis_llm_failures,
)
from app.geo_monitoring.services.provider_brand_analysis import (
    aggregate_all_observed_brand_rankings,
)

AnalysisState = dict[str, Any]

# PlatformInsight.content_json 不得携带确定性 KPI 键（亦禁止作为 Metric fallback）
CANONICAL_KPI_KEYS = frozenset(
    {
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
        "brand_first_count",
        "brand_first_rate",
        "data_completeness_rate",
        "metrics",
    }
)
PLATFORM_INSIGHT_CODE = "platform_summary"


class LLMClientProtocol(Protocol):
    # LLM 结构化输出生成接口
    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        ...


def _is_fact_schema_run(run: MonitorRun) -> bool:
    return run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION


def _strip_canonical_kpi_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_canonical_kpi_keys(nested)
            for key, nested in value.items()
            if key not in CANONICAL_KPI_KEYS
        }
    if isinstance(value, list):
        return [_strip_canonical_kpi_keys(item) for item in value]
    return value


def insight_payload_without_metrics(insights: dict[str, Any]) -> dict[str, Any]:
    """只保留 LLM 洞察字段，剥离确定性 KPI。"""
    payload = {
        "risk": insights.get("risk"),
        "insights": insights.get("insights"),
    }
    return _strip_canonical_kpi_keys(payload)


# 返回当前数据表存储时间
def _store_now() -> datetime:
    return now_store()


# 将 None 的 Decimal 转为零值
def _decimal(value: Decimal | None) -> Decimal:
    return value if value is not None else Decimal("0")


_FAST_FAIL_ERROR_CODES = frozenset(
    {
        "timeout",
        "rate_limited",
        "network",
        "provider",
        "provider_error",
        "agent_llm_not_configured",
    }
)


def _disable_thinking_extra_body() -> dict[str, bool]:
    return {"enable_thinking": False}


def _is_fast_fail_failure(result: AgentLLMFailure) -> bool:
    return result.error_code in _FAST_FAIL_ERROR_CODES


def _append_platform_failure(
    platform_failures: dict[str, list[str]],
    platform_code: str,
    agent_code: str,
) -> None:
    codes = platform_failures.setdefault(platform_code, [])
    if agent_code not in codes:
        codes.append(agent_code)


async def _safe_generate_structured(
    llm_client: LLMClientProtocol,
    request: AgentLLMRequest,
) -> AgentLLMResult | AgentLLMFailure:
    try:
        return await llm_client.generate_structured(request)
    except AgentLLMError as exc:
        return AgentLLMFailure(
            error_code=exc.category.value,
            error_message=str(exc),
            prompt_version="0.0.0",
            input_metadata={
                "agent_code": request.agent_code,
                "template_key": request.template_key,
                "request_id": request.request_id,
            },
            raw_text=None,
            repair_attempted=False,
        )


# 将 ORM 回答行转换为分析用 AnswerInput DTO
def _answer_input_from_row(
    answer: Any,
    task_status: str = "success",
    *,
    collection_source: str = "official",
) -> AnswerInput:
    # Task 5：严格读取 QueryTask.request_json.contains_brand 快照。
    # 历史数据缺失/非严格 bool 一律 ValueError，强制修复。
    contains_brand = read_contains_brand_snapshot(
        answer.task.request_json if answer.task is not None else None
    )
    return AnswerInput(
        answer_id=answer.id,
        prompt_id=answer.prompt_id,
        platform_code=answer.platform_code,
        task_status=task_status,
        normalized_text=answer.normalized_text or "",
        contains_brand=contains_brand,
        brand_mentions=build_brand_mentions(answer, collection_source=collection_source),
        citations=tuple(
            CitationInput(
                citation_no=citation.citation_no,
                url=citation.url,
                domain=citation.domain,
                title=citation.title,
                source_type=citation.source_type,
            )
            for citation in answer.citations
            if citation.is_citation
        ),
        agent_recommendation=None,
        rank_source=rank_source_for(collection_source),
    )


# 将 PlatformMetricsOutput 序列化为可写入状态的字典
def _metrics_to_dict(metrics: PlatformMetricsOutput) -> dict[str, Any]:
    return serialize_state({"metrics": metrics})["metrics"]


# 生成供 LLM 阅读的平台指标摘要文本
def _metrics_summary(metrics: PlatformMetricsOutput) -> str:
    visibility = metrics.brand_visibility.rate
    citation = metrics.citation_rate.rate
    recommendation = metrics.recommendation.combined_rate
    return (
        f"valid_answers={metrics.valid_answer_count}; "
        f"brand_visibility={visibility}; "
        f"citation_rate={citation}; "
        f"recommendation_rate={recommendation}; "
        f"competitor_gap={metrics.competitor_advantage_gap}"
    )


# 将 Agent 推荐意图输出映射为布尔值或 None
def _recommendation_bool(output: RecommendationIntentOutput) -> bool | None:
    if output.intent in {RecommendationIntent.STRONG_RECOMMEND, RecommendationIntent.RECOMMEND}:
        return True
    if output.intent == RecommendationIntent.NOT_RECOMMEND:
        return False
    return None


# 从数据库加载监测运行上下文并初始化分析状态
def load_run_data(state: AnalysisState, *, db: Session) -> AnalysisState:
    run_id = state["run_id"]
    # Task 7：新 schema Run 在加载指标输入前写入品牌/引用归一化事实（不切换读取器）
    from app.geo_monitoring.services.fact_normalization import (
        normalize_run_observation_facts,
    )

    normalize_run_observation_facts(db, run_id)
    context = load_run_context(db, run_id)
    collection_source = context["run"].collection_source
    answers = [
        _answer_input_from_row(answer, collection_source=collection_source)
        for answer in context["answers"]
    ]
    valid_answers = filter_valid_answers(answers)

    next_state: AnalysisState = {
        "run_id": run_id,
        "project_id": context["run"].project_id,
        "prompt_set_version": context["prompt_set_version"],
        "platform_codes": list(context["platform_codes"]),
        "target_brand_id": context["target_brand_id"],
        "target_brand_name": context["target_brand_name"],
        "target_aliases": list(context["target_aliases"]),
        "competitor_brand_ids": list(context["competitor_brand_ids"]),
        "brand_names": context["brand_names"],
        "official_domain": context["official_domain"],
        "rank_source": rank_source_for(collection_source),
        "answers": [serialize_state({"answer": answer})["answer"] for answer in answers],
        "valid_answer_count": len(valid_answers),
        "classifications": {},
        "platform_insights": {},
        "platform_failures": {},
        "execution_records": [],
    }
    if state.get("source_classifier_summary"):
        next_state["source_classifier_summary"] = state["source_classifier_summary"]
    failed_platforms = set(state.get("source_classifier_failed_platforms") or [])
    for platform_code in failed_platforms:
        next_state["platform_failures"].setdefault(platform_code, []).append(
            "source_domain_classifier"
        )

    if not valid_answers:
        next_state["analysis_status"] = "skipped"
        next_state["skip_reason"] = "no_valid_answers"
    return next_state


# 按平台计算确定性指标并写入状态
def calculate_metrics(state: AnalysisState) -> AnalysisState:
    if state.get("analysis_status") == "skipped":
        return {}

    answers = [_deserialize_answer(item) for item in state["answers"]]
    brands = tuple(
        BrandProfile(
            brand_id=brand_id,
            brand_name=state["brand_names"][brand_id],
            category="competitor"
            if brand_id in state["competitor_brand_ids"]
            else "target",
        )
        for brand_id in sorted(state["brand_names"])
    )

    platform_metrics: dict[str, dict[str, Any]] = {}
    for platform_code in state["platform_codes"]:
        metrics = compute_platform_metrics(
            answers,
            platform_code=platform_code,
            target_brand_id=state["target_brand_id"],
            target_brand_name=state["target_brand_name"],
            target_aliases=tuple(state["target_aliases"]),
            competitor_brand_ids=tuple(state["competitor_brand_ids"]),
            brand_names=state["brand_names"],
            official_domain=state["official_domain"],
            brands=brands,
            decay_factor=settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
        )
        platform_metrics[platform_code] = _metrics_to_dict(metrics)

    return {"platform_metrics": platform_metrics}


# 在 LLM 节点之前尽早落库确定性指标，保证 worker/LLM 中断时 dashboard 仍有数据
def persist_deterministic_metrics(state: AnalysisState, *, db: Session) -> AnalysisState:
    """calculate_metrics 后、LLM 调用前先 upsert 确定性分析结果。

    只写由 SQL/Python 确定性计算得到的 PlatformAnalysis / SourceStat /
    PromptCompetitiveness / MetricSnapshot，洞察字段（improvement_json/
    summary_json 的 risk/insights）留空，待 LLM 节点完成后再由 persist_results
    补充并覆盖 status。这样即使 classify/generate_insights 抛异常或 worker
    中断，geo_platform_analysis 也已非空，dashboard 不会返回 analysis: null。

    新 schema Run 不再写入 PlatformAnalysis / SourceStat / PromptCompetitiveness /
    MetricSnapshot（确定性快照改由 Metric Engine 在读取期即时计算）；legacy Run
    仍提前落库这些确定性表。
    """
    if state.get("analysis_status") == "skipped":
        return {}

    run_id = state["run_id"]
    project_id = state["project_id"]
    prompt_set_version = state["prompt_set_version"]
    run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one()
    fact_schema = _is_fact_schema_run(run)
    for platform_code in state["platform_codes"]:
        metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
        if not metrics_dict:
            continue
        metrics = _deserialize_platform_metrics(metrics_dict)
        if fact_schema:
            # 新 schema Run：确定性指标不落 legacy 快照，由 Metric Engine 读取期计算。
            continue
        _upsert_platform_analysis(
            db,
            run_id=run_id,
            platform_code=platform_code,
            metrics=metrics,
            insights={},
            status="running",
        )
        _upsert_source_stats(db, run_id=run_id, metrics=metrics)
        _upsert_prompt_competitiveness(db, run_id=run_id, metrics=metrics)
        _upsert_metric_snapshots(
            db,
            run_id=run_id,
            project_id=project_id,
            prompt_set_version=prompt_set_version,
            metrics=metrics,
        )
    db.commit()
    return {}


# 调用 LLM 对每条有效回答进行情感与推荐意图分类
def classify_answers(state: AnalysisState, *, llm_client: LLMClientProtocol) -> AnalysisState:
    if state.get("analysis_status") == "skipped":
        return {}

    # 异步遍历有效回答，逐条调用分类 Agent
    async def _run() -> tuple[dict[str, Any], dict[str, list[str]], list[dict[str, Any]]]:
        answers = [_deserialize_answer(item) for item in state["answers"]]
        valid_answers = filter_valid_answers(answers)
        answer_updates: dict[int, AnswerInput] = {
            answer.answer_id: answer for answer in answers
        }
        classifications: dict[str, dict[str, Any]] = {}
        # 合并上游已记录的失败（如 load_run_data 写入的 source_domain_classifier 降级），
        # 避免本节点用空字典覆盖 state，导致仅信源分类失败时最终 Run 误判 completed。
        platform_failures: dict[str, list[str]] = {
            platform_code: list(codes)
            for platform_code, codes in (state.get("platform_failures") or {}).items()
        }
        execution_records: list[dict[str, Any]] = []
        platform_skip_llm: set[str] = set()

        for answer in valid_answers:
            platform_code = answer.platform_code
            answer_key = str(answer.answer_id)
            platform_failures.setdefault(platform_code, [])
            if platform_code in platform_skip_llm:
                classifications[answer_key] = {}
                continue

            answer_labels: dict[str, Any] = {}
            current = answer_updates[answer.answer_id]

            # 情感由采集期 provider sentiment 决定（写入目标品牌
            # AnswerBrandResult.sentiment），此处仅做推荐意图分类。
            for template_key, agent_code, schema, variables in (
                (
                    "classify_recommendation",
                    "classify_recommendation",
                    RecommendationIntentOutput,
                    {"answer_text": answer.normalized_text, "platform_code": platform_code},
                ),
            ):
                if platform_code in platform_skip_llm:
                    break

                request = AgentLLMRequest(
                    template_key=template_key,
                    variables=variables,
                    output_schema=schema,
                    agent_code=agent_code,
                    request_id=f"run-{state['run_id']}-{platform_code}-{answer.answer_id}-{agent_code}",
                    extra_body=_disable_thinking_extra_body(),
                )
                result = await _safe_generate_structured(llm_client, request)
                record = _execution_record_from_result(
                    run_id=state["run_id"],
                    platform_code=platform_code,
                    agent_code=agent_code,
                    request=request,
                    result=result,
                )
                execution_records.append(record)
                if isinstance(result, AgentLLMFailure):
                    _append_platform_failure(platform_failures, platform_code, agent_code)
                    if _is_fast_fail_failure(result):
                        platform_skip_llm.add(platform_code)
                        break
                    continue
                answer_labels["recommendation"] = result.parsed.model_dump()
                current = replace(
                    current,
                    agent_recommendation=_recommendation_bool(result.parsed),
                )
                answer_updates[answer.answer_id] = current

            classifications[answer_key] = answer_labels

        updated_answers = [
            serialize_state({"answer": answer_updates[_deserialize_answer(item).answer_id]})[
                "answer"
            ]
            for item in state["answers"]
        ]

        return classifications, platform_failures, execution_records, updated_answers

    classifications, platform_failures, execution_records, updated_answers = asyncio.run(
        _run()
    )

    # 分类完成后用更新后的回答重新计算指标
    metrics_update = calculate_metrics({**state, "answers": updated_answers})
    return {
        "answers": updated_answers,
        "classifications": classifications,
        "platform_failures": platform_failures,
        "execution_records": state.get("execution_records", []) + execution_records,
        **metrics_update,
    }


# 基于平台指标调用 LLM 生成风险评估与改进洞察
def generate_insights(state: AnalysisState, *, llm_client: LLMClientProtocol) -> AnalysisState:
    if state.get("analysis_status") == "skipped":
        return {}

    # 异步逐平台调用风险与洞察 Agent
    async def _run() -> tuple[dict[str, Any], dict[str, list[str]], list[dict[str, Any]]]:
        platform_insights: dict[str, Any] = {}
        platform_failures = dict(state.get("platform_failures") or {})
        execution_records: list[dict[str, Any]] = []

        for platform_code in state["platform_codes"]:
            metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
            if not metrics_dict:
                continue
            if platform_failures.get(platform_code):
                continue

            metrics = _deserialize_platform_metrics(metrics_dict)
            summary = _metrics_summary(metrics)
            platform_failures.setdefault(platform_code, [])

            for template_key, agent_code, schema in (
                ("assess_risk", "assess_risk", RiskAssessmentOutput),
                ("generate_insights", "generate_insights", InsightSummaryOutput),
            ):
                request = AgentLLMRequest(
                    template_key=template_key,
                    variables={
                        "metrics_summary": summary,
                        "platform_code": platform_code,
                    },
                    output_schema=schema,
                    agent_code=agent_code,
                    request_id=f"run-{state['run_id']}-{platform_code}-{agent_code}",
                    extra_body=_disable_thinking_extra_body(),
                )
                result = await _safe_generate_structured(llm_client, request)
                execution_records.append(
                    _execution_record_from_result(
                        run_id=state["run_id"],
                        platform_code=platform_code,
                        agent_code=agent_code,
                        request=request,
                        result=result,
                    )
                )
                if isinstance(result, AgentLLMFailure):
                    _append_platform_failure(platform_failures, platform_code, agent_code)
                    if _is_fast_fail_failure(result):
                        break
                    continue
                if agent_code == "assess_risk":
                    platform_insights.setdefault(platform_code, {})["risk"] = (
                        result.parsed.model_dump()
                    )
                else:
                    platform_insights.setdefault(platform_code, {})["insights"] = (
                        result.parsed.model_dump()
                    )

        return platform_insights, platform_failures, execution_records

    platform_insights, platform_failures, execution_records = asyncio.run(_run())
    return {
        "platform_insights": platform_insights,
        "platform_failures": platform_failures,
        "execution_records": state.get("execution_records", []) + execution_records,
    }


def extract_brand_sentiment(
    state: AnalysisState,
    *,
    db: Session,
    llm_client: LLMClientProtocol,
) -> AnalysisState:
    """对 Prompt 命中目标品牌/别名的回答提取情绪短语。

    失败只写 extraction=failed，不写入 platform_failures，不改变主 run 状态。
    新 schema Run 写入 ObservationBrand 级情感事实；legacy 仍写旧 extraction 表。
    """
    if state.get("analysis_status") == "skipped":
        return {}

    from app.geo_monitoring.services.brand_sentiment import (
        extract_brand_sentiment_for_run,
        extract_observation_brand_sentiments_for_run,
    )

    run = db.execute(
        select(MonitorRun).where(MonitorRun.id == state["run_id"])
    ).scalar_one()
    if _is_fact_schema_run(run):
        summary = asyncio.run(
            extract_observation_brand_sentiments_for_run(
                db,
                run_id=state["run_id"],
                llm_client=llm_client,
                brand_names=state.get("brand_names") or {},
                target_brand_id=state.get("target_brand_id"),
                target_aliases=tuple(state.get("target_aliases") or ()),
                competitor_brand_ids=tuple(state.get("competitor_brand_ids") or ()),
            )
        )
        return {"brand_sentiment_summary": summary}

    valid_answers = [
        item
        for item in (state.get("answers") or [])
        if (item.get("normalized_text") or "").strip()
    ]
    summary = asyncio.run(
        extract_brand_sentiment_for_run(
            db,
            run_id=state["run_id"],
            project_id=state["project_id"],
            brand_id=state["target_brand_id"],
            brand_name=state["target_brand_name"],
            aliases=tuple(state.get("target_aliases") or ()),
            platform_codes=list(state.get("platform_codes") or []),
            prompt_set_version=state["prompt_set_version"],
            answers=valid_answers,
            llm_client=llm_client,
        )
    )
    return {"brand_sentiment_summary": summary}


# 将分析结果持久化到数据库并更新运行状态
def _orchestrator_started_at(run: MonitorRun) -> datetime | None:
    """读取 begin_run_analysis 写入的真实开始时间（store naive），缺失返回 None。"""
    runtime = (run.result_json or {}).get("analysis_runtime") or {}
    raw = runtime.get("started_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def persist_results(state: AnalysisState, *, db: Session) -> AnalysisState:
    run_id = state["run_id"]
    now = _store_now()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one()
    # 沿用 begin_run_analysis 认领时记录的真实开始时间，保证单次分析耗时可审计
    started = _orchestrator_started_at(run) or now

    if state.get("analysis_status") == "skipped":
        _upsert_execution(
            db,
            run_id=run_id,
            platform_code=None,
            agent_code="analysis_orchestrator",
            status="skipped",
            error_message=state.get("skip_reason") or "skipped",
            started_at=started,
            finished_at=now,
            input_snapshot={"reason": state.get("skip_reason")},
        )
        run.analysis_status = "skipped"
        db.commit()
        return {"analysis_status": "skipped", "skip_reason": state.get("skip_reason")}

    platform_failures = state.get("platform_failures") or {}
    completed_platforms = 0
    partial_platforms = 0
    fact_schema = _is_fact_schema_run(run)
    insight_version = run.normalization_version or CURRENT_NORMALIZATION_VERSION

    for platform_code in state["platform_codes"]:
        metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
        if not metrics_dict:
            continue
        metrics = _deserialize_platform_metrics(metrics_dict)
        failures = platform_failures.get(platform_code) or []
        if failures:
            status = "partial_success"
            partial_platforms += 1
        else:
            status = "completed"
            completed_platforms += 1

        insights = (state.get("platform_insights") or {}).get(platform_code) or {}
        if fact_schema:
            insight_status = "success" if not failures else "failed"
            observation_repo.upsert_platform_insight(
                db,
                run_id=run_id,
                platform_code=platform_code,
                insight_code=PLATFORM_INSIGHT_CODE,
                analysis_version=insight_version,
                status=insight_status,
                content_json=insight_payload_without_metrics(insights),
                error_code="llm_partial_failure" if failures else None,
                error_message=",".join(failures) if failures else None,
            )
        else:
            _upsert_platform_analysis(
                db,
                run_id=run_id,
                platform_code=platform_code,
                metrics=metrics,
                insights=insights,
                status=status,
            )
            # 新 schema Run 的确定性指标由 Metric Engine 读取期即时计算；
            # SourceStat / PromptCompetitiveness / MetricSnapshot 仅 legacy Run 落库。
            _upsert_source_stats(db, run_id=run_id, metrics=metrics)
            _upsert_prompt_competitiveness(db, run_id=run_id, metrics=metrics)
            _upsert_metric_snapshots(
                db,
                run_id=run_id,
                project_id=state["project_id"],
                prompt_set_version=state["prompt_set_version"],
                metrics=metrics,
            )

    for record in state.get("execution_records") or []:
        _upsert_execution(db, **record)

    # Run 级全品牌综合排名快照：平台循环结束后、最终 commit 前调用一次。
    # Provider 排名计算不依赖 LLM，partial_success 但存在有效 Answer 时仍需保存。
    # 新 schema Run 的综合排名由 Metric Engine 读取期即时计算，分析阶段不再写 legacy 快照。
    if not fact_schema:
        _upsert_run_comprehensive_rank_snapshots(
            db,
            run=run,
            target_brand_id=state.get("target_brand_id"),
            competitor_brand_ids=list(state.get("competitor_brand_ids") or []),
        )

    if partial_platforms and completed_platforms:
        analysis_status = "partial_success"
    elif partial_platforms and not completed_platforms:
        analysis_status = "partial_success"
    else:
        analysis_status = "completed"

    has_llm_failures = any(platform_failures.values())
    if has_llm_failures:
        analysis_error = summarize_analysis_llm_failures(
            platform_failures,
            state.get("execution_records"),
        )
        result_json = dict(run.result_json or {})
        result_json["analysis_error"] = analysis_error
        run.result_json = result_json
        orchestrator_message = analysis_error.get("message") or "Agent LLM 部分或全部失败"
        _upsert_execution(
            db,
            run_id=run_id,
            platform_code=None,
            agent_code="analysis_orchestrator",
            status="failed",
            error_message=orchestrator_message,
            started_at=started,
            finished_at=now,
            input_snapshot={
                "platform_failures": platform_failures,
                "analysis_error": analysis_error,
            },
        )
    else:
        # 成功路径：把 begin_run_analysis 预写的 orchestrator(running) 收尾为终态。
        # AgentExecution.status 枚举为 pending/running/success/failed/skipped
        # （ck_geo_agent_execution_status），run 的 completed 对应 orchestrator 的 success；
        # partial_success 必伴随 LLM 失败，已由上方 has_llm_failures 分支收尾为 failed。
        _upsert_execution(
            db,
            run_id=run_id,
            platform_code=None,
            agent_code="analysis_orchestrator",
            status="success",
            started_at=started,
            finished_at=now,
        )

    run.analysis_status = analysis_status
    db.commit()
    return {"analysis_status": analysis_status}


# 从状态字典反序列化为 AnswerInput
def _deserialize_answer(payload: dict[str, Any]) -> AnswerInput:
    return AnswerInput(
        answer_id=payload["answer_id"],
        prompt_id=payload["prompt_id"],
        platform_code=payload["platform_code"],
        task_status=payload["task_status"],
        normalized_text=payload["normalized_text"],
        # 序列化态允许缺失（旧版本运行时状态恢复容错），生产路径由 _answer_input_from_row 严格写入
        contains_brand=payload.get("contains_brand", False),
        brand_mentions=tuple(
            BrandMentionInput(**mention) for mention in payload.get("brand_mentions", [])
        ),
        citations=tuple(
            CitationInput(**citation) for citation in payload.get("citations", [])
        ),
        agent_recommendation=payload.get("agent_recommendation"),
        rank_source=payload.get("rank_source", "local"),
    )


# 从状态字典反序列化为 PlatformMetricsOutput
def _deserialize_platform_metrics(payload: dict[str, Any]) -> PlatformMetricsOutput:
    from app.geo_monitoring.analysis.dto import (
        BrandMetricsRow,
        CompetitorRow,
        PromptCompetitivenessRow,
        RankCompetitivenessMetric,
        RateMetric,
        RecommendationMetric,
        SourceStatRow,
    )

    # 辅助：反序列化 RateMetric 子结构
    def _rate(data: dict[str, Any]) -> RateMetric:
        return RateMetric(
            numerator=int(data["numerator"]),
            denominator=int(data["denominator"]),
            rate=Decimal(data["rate"]) if data.get("rate") is not None else None,
        )

    # 辅助：反序列化 RankCompetitivenessMetric 子结构
    def _rank_metric(data: dict[str, Any] | None) -> RankCompetitivenessMetric:
        if not isinstance(data, dict):
            return RankCompetitivenessMetric(
                rank_value_sum=Decimal("0"),
                observation_count=0,
                denominator=0,
                coverage_rate=None,
                score=None,
                decay_factor=settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
            )
        return RankCompetitivenessMetric(
            rank_value_sum=Decimal(str(data.get("rank_value_sum") or "0")),
            observation_count=int(data.get("observation_count") or 0),
            denominator=int(data.get("denominator") or 0),
            coverage_rate=Decimal(str(data["coverage_rate"]))
            if data.get("coverage_rate") is not None
            else None,
            score=Decimal(str(data["score"]))
            if data.get("score") is not None
            else None,
            decay_factor=Decimal(str(data.get("decay_factor")))
            if data.get("decay_factor") is not None
            else settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
        )

    recommendation = payload["recommendation"]
    empty_rate = {"numerator": 0, "denominator": 0, "rate": None}
    return PlatformMetricsOutput(
        platform_code=payload["platform_code"],
        valid_answer_count=int(payload["valid_answer_count"]),
        # 旧版本序列化态可能不含这两个字段，使用 .get(..., 0) 容错（仅状态恢复路径）
        brand_metric_answer_count=int(payload.get("brand_metric_answer_count", 0)),
        excluded_brand_answer_count=int(payload.get("excluded_brand_answer_count", 0)),
        brand_visibility=_rate(payload["brand_visibility"]),
        brand_top1_mention_rate=_rate(payload["brand_top1_mention_rate"]),
        brand_top3_mention_rate=_rate(payload["brand_top3_mention_rate"]),
        brand_top10_mention_rate=_rate(
            payload.get("brand_top10_mention_rate") or empty_rate
        ),
        citation_rate=_rate(payload["citation_rate"]),
        recommendation=RecommendationMetric(
            numerator=int(recommendation["numerator"]),
            denominator=int(recommendation["denominator"]),
            rate=Decimal(recommendation["rate"])
            if recommendation.get("rate") is not None
            else None,
            rule_numerator=int(recommendation["rule_numerator"]),
            rule_rate=Decimal(recommendation["rule_rate"])
            if recommendation.get("rule_rate") is not None
            else None,
            agent_numerator=int(recommendation["agent_numerator"]),
            agent_rate=Decimal(recommendation["agent_rate"])
            if recommendation.get("agent_rate") is not None
            else None,
            combined_numerator=int(recommendation["combined_numerator"]),
            combined_rate=Decimal(recommendation["combined_rate"])
            if recommendation.get("combined_rate") is not None
            else None,
        ),
        source_coverage=_rate(payload["source_coverage"]),
        competitor_advantage_gap=Decimal(payload["competitor_advantage_gap"])
        if payload.get("competitor_advantage_gap") is not None
        else None,
        top_competitors=tuple(
            CompetitorRow(
                brand_id=row["brand_id"],
                brand_name=row["brand_name"],
                mention_answer_count=row["mention_answer_count"],
                visibility_rate=Decimal(row["visibility_rate"])
                if row.get("visibility_rate") is not None
                else None,
            )
            for row in payload.get("top_competitors", [])
        ),
        source_stats=tuple(
            SourceStatRow(
                platform_code=row["platform_code"],
                domain=row["domain"],
                citation_count=row["citation_count"],
                answer_coverage_count=row["answer_coverage_count"],
                share_rate=Decimal(row["share_rate"])
                if row.get("share_rate") is not None
                else None,
                rank_no=row["rank_no"],
            )
            for row in payload.get("source_stats", [])
        ),
        prompt_competitiveness_rows=tuple(
            PromptCompetitivenessRow(
                prompt_id=row["prompt_id"],
                platform_code=row["platform_code"],
                target_rank=row.get("target_rank"),
                target_first=row.get("target_first"),
                competitiveness_score=Decimal(row["competitiveness_score"])
                if row.get("competitiveness_score") is not None
                else None,
                competitors_json=tuple(row.get("competitors_json") or []),
                position_label=row.get("position_label"),
            )
            for row in payload.get("prompt_competitiveness_rows", [])
        ),
        brand_metrics=tuple(
            BrandMetricsRow(
                brand_id=row["brand_id"],
                brand_name=row["brand_name"],
                brand_category=row["brand_category"],
                mention_count=row["mention_count"],
                mention_conversation_count=row["mention_conversation_count"],
                mention_rate=_rate(row["mention_rate"]),
                mention_rate_percent=Decimal(row["mention_rate_percent"])
                if row.get("mention_rate_percent") is not None
                else None,
                brand_top1_mention_rate=_rate(
                    row.get("brand_top1_mention_rate") or empty_rate
                ),
                brand_top3_mention_rate=_rate(
                    row.get("brand_top3_mention_rate") or empty_rate
                ),
                brand_top10_mention_rate=_rate(
                    row.get("brand_top10_mention_rate") or empty_rate
                ),
                average_mention_rank=Decimal(row["average_mention_rank"])
                if row.get("average_mention_rank") is not None
                else None,
                rank_competitiveness=_rank_metric(row.get("rank_competitiveness")),
                share_of_voice=Decimal(row["share_of_voice"])
                if row.get("share_of_voice") is not None
                else None,
                positive_neutral_sentiment_percent=Decimal(
                    row["positive_neutral_sentiment_percent"]
                )
                if row.get("positive_neutral_sentiment_percent") is not None
                else None,
                brand_score=Decimal(row["brand_score"])
                if row.get("brand_score") is not None
                else None,
                include_in_avg_rank_display=row["include_in_avg_rank_display"],
            )
            for row in payload.get("brand_metrics", [])
        ),
        average_mention_rank=Decimal(payload["average_mention_rank"])
        if payload.get("average_mention_rank") is not None
        else None,
        rank_competitiveness=_rank_metric(payload.get("rank_competitiveness")),
        share_of_voice=Decimal(payload["share_of_voice"])
        if payload.get("share_of_voice") is not None
        else None,
        brand_mention_total_count=int(payload.get("brand_mention_total_count") or 0),
        positive_rate=_rate(payload.get("positive_rate") or empty_rate),
        neutral_rate=_rate(payload.get("neutral_rate") or empty_rate),
        negative_rate=_rate(payload.get("negative_rate") or empty_rate),
    )


# 将 LLM 调用结果转换为 Agent 执行记录字典
def _execution_record_from_result(
    *,
    run_id: int,
    platform_code: str | None,
    agent_code: str,
    request: AgentLLMRequest,
    result: AgentLLMResult | AgentLLMFailure,
) -> dict[str, Any]:
    now = _store_now()
    if isinstance(result, AgentLLMFailure):
        return {
            "run_id": run_id,
            "platform_code": platform_code,
            "agent_code": agent_code,
            "status": "failed",
            "schema_version": SCHEMA_VERSION,
            "input_snapshot": {
                "template_key": request.template_key,
                "request_id": request.request_id,
                "variables": request.variables,
            },
            "output_json": None,
            "model_name": None,
            "prompt_version": result.prompt_version,
            "prompt_tokens": None,
            "completion_tokens": None,
            "error_message": result.error_message,
            "started_at": now,
            "finished_at": now,
        }

    return {
        "run_id": run_id,
        "platform_code": platform_code,
        "agent_code": agent_code,
        "status": "success",
        "schema_version": SCHEMA_VERSION,
        "input_snapshot": result.input_metadata,
        "output_json": result.parsed.model_dump(),
        "model_name": result.model,
        "prompt_version": result.prompt_version,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "error_message": None,
        "started_at": now,
        "finished_at": now,
    }


# 插入或更新 Agent 执行审计记录（保留历史快照）
def _upsert_execution(db: Session, **fields: Any) -> None:
    existing = db.execute(
        select(AgentExecution).where(
            AgentExecution.run_id == fields["run_id"],
            AgentExecution.agent_code == fields["agent_code"],
            AgentExecution.schema_version == fields.get("schema_version", SCHEMA_VERSION),
            AgentExecution.platform_code.is_(None)
            if fields.get("platform_code") is None
            else AgentExecution.platform_code == fields["platform_code"],
            AgentExecution.is_deleted.is_(False),
        )
    ).scalar_one_or_none()

    if existing is None:
        db.add(AgentExecution(**fields))
        db.flush()
        return

    history = list((existing.input_snapshot or {}).get("execution_history") or [])
    history.append(
        {
            "status": existing.status,
            "output_json": existing.output_json,
            "prompt_version": existing.prompt_version,
            "finished_at": existing.finished_at.isoformat()
            if existing.finished_at
            else None,
        }
    )
    merged_snapshot = dict(fields.get("input_snapshot") or {})
    merged_snapshot["execution_history"] = history
    existing.status = fields["status"]
    existing.input_snapshot = merged_snapshot
    existing.output_json = fields.get("output_json")
    existing.model_name = fields.get("model_name")
    existing.prompt_version = fields.get("prompt_version")
    existing.prompt_tokens = fields.get("prompt_tokens")
    existing.completion_tokens = fields.get("completion_tokens")
    existing.error_message = fields.get("error_message")
    existing.started_at = fields.get("started_at")
    existing.finished_at = fields.get("finished_at")


# 插入或更新平台级分析汇总记录
def _upsert_platform_analysis(
    db: Session,
    *,
    run_id: int,
    platform_code: str,
    metrics: PlatformMetricsOutput,
    insights: dict[str, Any],
    status: str,
) -> None:
    existing = db.execute(
        select(PlatformAnalysis).where(
            PlatformAnalysis.run_id == run_id,
            PlatformAnalysis.platform_code == platform_code,
            PlatformAnalysis.is_deleted.is_(False),
        )
    ).scalar_one_or_none()

    target_first_count = metrics.brand_top1_mention_rate.numerator
    brand_first_among_mentions_rate = compute_rate(
        target_first_count,
        metrics.brand_visibility.numerator,
    )
    # Task 5：在 metrics 子字典中注入版本与样本池元数据，
    # 与三个计数一起落入 PlatformAnalysis.summary_json["metrics"]。
    # 注：序列化后注入而非扩展 DTO，避免污染 PlatformMetricsOutput 字段集合。
    metrics_dict = serialize_state({"metrics": metrics})["metrics"]
    metrics_dict["calculation_version"] = CALCULATION_VERSION
    metrics_dict["metric_scope"] = BRAND_METRIC_SCOPE
    payload = {
        "run_id": run_id,
        "platform_code": platform_code,
        "valid_answer_count": metrics.valid_answer_count,
        "data_completeness_rate": _decimal(metrics.brand_visibility.rate),
        "brand_mention_count": metrics.brand_visibility.numerator,
        "brand_mention_rate": _decimal(metrics.brand_visibility.rate),
        "brand_first_count": target_first_count,
        "brand_first_rate": _decimal(metrics.brand_top1_mention_rate.rate),
        "brand_first_among_mentions_rate": _decimal(brand_first_among_mentions_rate),
        "top_competitors": serialize_state({"rows": metrics.top_competitors})["rows"],
        "top_sources": serialize_state({"rows": metrics.source_stats})["rows"],
        "prompt_competitiveness_summary": serialize_state(
            {"rows": metrics.prompt_competitiveness_rows}
        )["rows"],
        "improvement_json": insights.get("insights"),
        "summary_json": {
            "risk": insights.get("risk"),
            "metrics": metrics_dict,
        },
        "status": status,
    }

    if existing is None:
        db.add(PlatformAnalysis(**payload))
    else:
        for key, value in payload.items():
            setattr(existing, key, value)


# 按平台从 citation 聚合 domain -> 众数 site_name（无非空则不入表，调用方回退 domain）
def _site_name_by_domain_for_platform(
    db: Session, *, run_id: int, platform_code: str
) -> dict[str, str]:
    rows = db.execute(
        select(AnswerCitation.domain, AnswerCitation.url, AnswerCitation.site_name)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run_id,
            Answer.platform_code == platform_code,
            AnswerCitation.is_deleted.is_(False),
            AnswerCitation.is_citation.is_(True),
            Answer.is_deleted.is_(False),
            QueryTask.is_deleted.is_(False),
        )
    ).all()
    counts: dict[str, dict[str, int]] = {}
    for domain, url, site_name in rows:
        resolved = normalize_domain(domain)
        if not resolved and url:
            try:
                resolved = normalize_domain(urlparse(url.strip()).hostname)
            except ValueError:
                resolved = None
        if not resolved:
            continue
        name = (site_name or "").strip()
        if not name:
            continue
        counts.setdefault(resolved, {})
        counts[resolved][name] = counts[resolved].get(name, 0) + 1
    return {
        domain: max(bucket.items(), key=lambda item: item[1])[0]
        for domain, bucket in counts.items()
    }


def _source_type_by_domain_for_platform(
    db: Session, *, run_id: int, platform_code: str
) -> dict[str, str | None]:
    rows = db.execute(
        select(AnswerCitation.domain, AnswerCitation.url, AnswerCitation.source_type)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run_id,
            Answer.platform_code == platform_code,
            AnswerCitation.is_deleted.is_(False),
            AnswerCitation.is_citation.is_(True),
            Answer.is_deleted.is_(False),
            QueryTask.is_deleted.is_(False),
        )
    ).all()
    counts: dict[str, dict[str | None, int]] = {}
    for domain, url, source_type in rows:
        resolved = normalize_domain(domain)
        if not resolved and url:
            try:
                resolved = normalize_domain(urlparse(url.strip()).hostname)
            except ValueError:
                resolved = None
        if not resolved:
            continue
        counts.setdefault(resolved, {})
        counts[resolved][source_type] = counts[resolved].get(source_type, 0) + 1
    return {
        domain: max(bucket.items(), key=lambda item: item[1])[0]
        for domain, bucket in counts.items()
    }


# 插入或更新各引用域名的来源统计记录
def _upsert_source_stats(
    db: Session, *, run_id: int, metrics: PlatformMetricsOutput
) -> None:
    name_by_domain = _site_name_by_domain_for_platform(
        db, run_id=run_id, platform_code=metrics.platform_code
    )
    source_type_by_domain = _source_type_by_domain_for_platform(
        db, run_id=run_id, platform_code=metrics.platform_code
    )
    for row in metrics.source_stats:
        existing = db.execute(
            select(SourceStat).where(
                SourceStat.run_id == run_id,
                SourceStat.domain == row.domain,
                SourceStat.platform_code == metrics.platform_code,
                SourceStat.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        payload = {
            "run_id": run_id,
            "platform_code": metrics.platform_code,
            "domain": row.domain,
            "source_name": name_by_domain.get(row.domain, row.domain),
            "source_type": source_type_by_domain.get(row.domain),
            "citation_count": row.citation_count,
            "brand_related_count": row.answer_coverage_count,
            "share_rate": _decimal(row.share_rate),
            "rank_no": row.rank_no,
        }
        if existing is None:
            db.add(SourceStat(**payload))
        else:
            for key, value in payload.items():
                setattr(existing, key, value)


# 插入或更新各 Prompt 的竞争力分析记录
def _upsert_prompt_competitiveness(
    db: Session, *, run_id: int, metrics: PlatformMetricsOutput
) -> None:
    for row in metrics.prompt_competitiveness_rows:
        existing = db.execute(
            select(PromptCompetitiveness).where(
                PromptCompetitiveness.run_id == run_id,
                PromptCompetitiveness.prompt_id == row.prompt_id,
                PromptCompetitiveness.platform_code == row.platform_code,
                PromptCompetitiveness.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        payload = {
            "run_id": run_id,
            "prompt_id": row.prompt_id,
            "platform_code": row.platform_code,
            "target_mentioned": row.target_rank is not None,
            "target_rank": row.target_rank,
            "target_first": row.target_first,
            "competitors_json": list(row.competitors_json),
            "position_label": row.position_label,
            "competitiveness_score": row.competitiveness_score,
            "evidence_json": None,
        }
        if existing is None:
            db.add(PromptCompetitiveness(**payload))
        else:
            for key, value in payload.items():
                setattr(existing, key, value)


# 按维度查找指标快照（含软删行，避免唯一索引冲突）
def _find_metric_snapshot_for_upsert(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    metric_code: str,
    platform_code: str | None,
    prompt_id: int | None,
    brand_id: int | None = None,
) -> MetricSnapshot | None:
    conditions = [
        MetricSnapshot.project_id == project_id,
        MetricSnapshot.run_id == run_id,
        MetricSnapshot.metric_code == metric_code,
    ]
    # platform_code 为 None 时必须显式 IS NULL；== None 在 SQL 端不可靠
    if platform_code is None:
        conditions.append(MetricSnapshot.platform_code.is_(None))
    else:
        conditions.append(MetricSnapshot.platform_code == platform_code)
    if prompt_id is None:
        conditions.append(MetricSnapshot.prompt_id.is_(None))
    else:
        conditions.append(MetricSnapshot.prompt_id == prompt_id)
    if brand_id is None:
        conditions.append(MetricSnapshot.brand_id.is_(None))
    else:
        conditions.append(MetricSnapshot.brand_id == brand_id)

    active = db.execute(
        select(MetricSnapshot).where(*conditions, MetricSnapshot.is_deleted.is_(False))
    ).scalar_one_or_none()
    if active is not None:
        return active

    return db.execute(
        select(MetricSnapshot).where(*conditions, MetricSnapshot.is_deleted.is_(True))
    ).scalar_one_or_none()


# 写入或更新单条指标快照
def _save_metric_snapshot(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    platform_code: str | None,
    prompt_id: int | None,
    metric_code: str,
    payload: dict[str, Any],
    brand_id: int | None = None,
) -> None:
    existing = _find_metric_snapshot_for_upsert(
        db,
        project_id=project_id,
        run_id=run_id,
        metric_code=metric_code,
        platform_code=platform_code,
        prompt_id=prompt_id,
        brand_id=brand_id,
    )
    if existing is None:
        db.add(MetricSnapshot(**payload))
        return

    for key, value in payload.items():
        setattr(existing, key, value)
    existing.is_deleted = False
    existing.deleted_at = None


# 插入或更新平台级与推荐率指标快照
def _upsert_metric_snapshots(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    prompt_set_version: str,
    metrics: PlatformMetricsOutput,
) -> None:
    # Task 5：统一构造样本池计数三件套，所有快照共用。
    counts = {
        "valid_answer_count": metrics.valid_answer_count,
        "brand_metric_answer_count": metrics.brand_metric_answer_count,
        "excluded_brand_answer_count": metrics.excluded_brand_answer_count,
    }

    # RateMetric 类指标：自然品牌池 vs 全量池
    # 自然品牌池指标（denominator 已是 brand_metric_answer_count）：
    organic_rate_rows: dict[str, Any] = {
        "brand_visibility": metrics.brand_visibility,
        "brand_top1_mention_rate": metrics.brand_top1_mention_rate,
        "brand_top3_mention_rate": metrics.brand_top3_mention_rate,
        "brand_top10_mention_rate": metrics.brand_top10_mention_rate,
    }
    # 全量池指标（denominator 是 valid_answer_count）：
    all_valid_rate_rows: dict[str, Any] = {
        "citation_rate": metrics.citation_rate,
        "source_coverage": metrics.source_coverage,
        "positive_rate": metrics.positive_rate,
        "neutral_rate": metrics.neutral_rate,
        "negative_rate": metrics.negative_rate,
    }

    def _rate_payload(
        metric_code: str,
        metric: Any,
        *,
        metric_scope: str,
    ) -> dict[str, Any]:
        return {
            "project_id": project_id,
            "run_id": run_id,
            "platform_code": metrics.platform_code,
            "prompt_id": None,
            "brand_id": None,
            "metric_code": metric_code,
            "numerator": Decimal(metric.numerator),
            "denominator": Decimal(metric.denominator),
            "metric_value": metric.rate,
            "metric_json": metric_snapshot_json(
                metric, metric_scope=metric_scope, counts=counts
            ),
            "prompt_set_version": prompt_set_version,
            "is_comparable": True,
            "completeness_rate": _decimal(metrics.brand_visibility.rate),
        }

    for metric_code, metric in organic_rate_rows.items():
        _save_metric_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_code=metrics.platform_code,
            prompt_id=None,
            metric_code=metric_code,
            payload=_rate_payload(
                metric_code, metric, metric_scope=BRAND_METRIC_SCOPE
            ),
        )
    for metric_code, metric in all_valid_rate_rows.items():
        _save_metric_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_code=metrics.platform_code,
            prompt_id=None,
            metric_code=metric_code,
            payload=_rate_payload(
                metric_code, metric, metric_scope=ALL_VALID_METRIC_SCOPE
            ),
        )

    # 标量指标：平均名次 / SOV 是品牌自然池衍生；brand_mention_total_count 是计数值，
    # 按 brief 其 denominator 应为 brand_metric_answer_count（不是 valid_answer_count）。
    organic_scalar_rows: dict[str, Decimal | None | int] = {
        "average_mention_rank": metrics.average_mention_rank,
        "share_of_voice": metrics.share_of_voice,
        "brand_mention_total_count": metrics.brand_mention_total_count,
    }
    for metric_code, value in organic_scalar_rows.items():
        if metric_code == "brand_mention_total_count":
            numerator = Decimal(int(value))
            # Task 5：count 类指标的 denominator 改为自然品牌样本池大小
            denominator = Decimal(metrics.brand_metric_answer_count)
            metric_value = numerator
        else:
            numerator = None
            denominator = None
            metric_value = _decimal(value) if value is not None else None
        payload = {
            "project_id": project_id,
            "run_id": run_id,
            "platform_code": metrics.platform_code,
            "prompt_id": None,
            "brand_id": None,
            "metric_code": metric_code,
            "numerator": numerator,
            "denominator": denominator,
            "metric_value": metric_value,
            "metric_json": metric_snapshot_json(
                value, metric_scope=BRAND_METRIC_SCOPE, counts=counts
            ),
            "prompt_set_version": prompt_set_version,
            "is_comparable": True,
            "completeness_rate": _decimal(metrics.brand_visibility.rate),
        }
        _save_metric_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_code=metrics.platform_code,
            prompt_id=None,
            metric_code=metric_code,
            payload=payload,
        )

    # 品牌维度 BrandMetricsRow：所有指标均属于自然品牌池
    for row in metrics.brand_metrics:
        brand_metric_rows: dict[str, Any] = {
            "brand_mention_rate": row.mention_rate,
            "brand_top1_mention_rate": row.brand_top1_mention_rate,
            "brand_top3_mention_rate": row.brand_top3_mention_rate,
            "brand_top10_mention_rate": row.brand_top10_mention_rate,
            "average_mention_rank": row.average_mention_rank,
            "share_of_voice": row.share_of_voice,
            "brand_mention_total_count": row.mention_count,
        }
        for metric_code, metric in brand_metric_rows.items():
            if metric_code == "brand_mention_total_count":
                payload = {
                    "project_id": project_id,
                    "run_id": run_id,
                    "platform_code": metrics.platform_code,
                    "prompt_id": None,
                    "brand_id": row.brand_id,
                    "metric_code": metric_code,
                    "numerator": Decimal(metric),
                    # Task 5：count 类 denominator 改为自然品牌样本池大小
                    "denominator": Decimal(metrics.brand_metric_answer_count),
                    "metric_value": Decimal(metric),
                    "metric_json": metric_snapshot_json(
                        metric, metric_scope=BRAND_METRIC_SCOPE, counts=counts
                    ),
                    "prompt_set_version": prompt_set_version,
                    "is_comparable": True,
                    "completeness_rate": _decimal(metrics.brand_visibility.rate),
                }
            elif metric_code == "average_mention_rank":
                payload = {
                    "project_id": project_id,
                    "run_id": run_id,
                    "platform_code": metrics.platform_code,
                    "prompt_id": None,
                    "brand_id": row.brand_id,
                    "metric_code": metric_code,
                    "numerator": None,
                    "denominator": None,
                    "metric_value": metric,
                    "metric_json": metric_snapshot_json(
                        metric, metric_scope=BRAND_METRIC_SCOPE, counts=counts
                    ),
                    "prompt_set_version": prompt_set_version,
                    "is_comparable": True,
                    "completeness_rate": _decimal(metrics.brand_visibility.rate),
                }
            elif metric_code == "share_of_voice":
                payload = {
                    "project_id": project_id,
                    "run_id": run_id,
                    "platform_code": metrics.platform_code,
                    "prompt_id": None,
                    "brand_id": row.brand_id,
                    "metric_code": metric_code,
                    "numerator": None,
                    "denominator": None,
                    "metric_value": metric,
                    "metric_json": metric_snapshot_json(
                        metric, metric_scope=BRAND_METRIC_SCOPE, counts=counts
                    ),
                    "prompt_set_version": prompt_set_version,
                    "is_comparable": True,
                    "completeness_rate": _decimal(metrics.brand_visibility.rate),
                }
            else:
                payload = {
                    "project_id": project_id,
                    "run_id": run_id,
                    "platform_code": metrics.platform_code,
                    "prompt_id": None,
                    "brand_id": row.brand_id,
                    "metric_code": metric_code,
                    "numerator": Decimal(metric.numerator),
                    "denominator": Decimal(metric.denominator),
                    "metric_value": metric.rate,
                    "metric_json": metric_snapshot_json(
                        metric, metric_scope=BRAND_METRIC_SCOPE, counts=counts
                    ),
                    "prompt_set_version": prompt_set_version,
                    "is_comparable": True,
                    "completeness_rate": _decimal(metrics.brand_visibility.rate),
                }
            _save_metric_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                platform_code=metrics.platform_code,
                prompt_id=None,
                metric_code=metric_code,
                payload=payload,
                brand_id=row.brand_id,
            )

    # 排名竞争力得分：平台级 + 品牌维度，复用 geo_metric_snapshot 通用结构
    # metric_snapshot_json 通过 **payload 展开，保证 RankCompetitivenessMetric 的
    # decay_factor / rank_value_sum 等键保持顶层位置（趋势读取契约）。
    def save_rank_score(
        metric: RankCompetitivenessMetric,
        *,
        brand_id: int | None,
    ) -> None:
        payload = {
            "project_id": project_id,
            "run_id": run_id,
            "platform_code": metrics.platform_code,
            "prompt_id": None,
            "brand_id": brand_id,
            "metric_code": "brand_rank_score",
            "numerator": metric.rank_value_sum,
            "denominator": Decimal(metric.denominator),
            "metric_value": metric.score,
            "metric_json": metric_snapshot_json(
                metric, metric_scope=BRAND_METRIC_SCOPE, counts=counts
            ),
            "prompt_set_version": prompt_set_version,
            "is_comparable": True,
            "completeness_rate": _decimal(metrics.brand_visibility.rate),
        }
        _save_metric_snapshot(
            db,
            project_id=project_id,
            run_id=run_id,
            platform_code=metrics.platform_code,
            prompt_id=None,
            metric_code="brand_rank_score",
            payload=payload,
            brand_id=brand_id,
        )

    save_rank_score(metrics.rank_competitiveness, brand_id=None)
    for row in metrics.brand_metrics:
        save_rank_score(row.rank_competitiveness, brand_id=row.brand_id)

    # 推荐率：基于全量有效回答，标记为 all_valid
    recommendation = metrics.recommendation
    payload = {
        "project_id": project_id,
        "run_id": run_id,
        "platform_code": metrics.platform_code,
        "prompt_id": None,
        "brand_id": None,
        "metric_code": "recommendation_combined_rate",
        "numerator": Decimal(recommendation.combined_numerator),
        "denominator": Decimal(recommendation.denominator),
        "metric_value": recommendation.combined_rate,
        "metric_json": metric_snapshot_json(
            recommendation, metric_scope=ALL_VALID_METRIC_SCOPE, counts=counts
        ),
        "prompt_set_version": prompt_set_version,
        "is_comparable": True,
        "completeness_rate": _decimal(metrics.brand_visibility.rate),
    }
    _save_metric_snapshot(
        db,
        project_id=project_id,
        run_id=run_id,
        platform_code=metrics.platform_code,
        prompt_id=None,
        metric_code="recommendation_combined_rate",
        payload=payload,
    )


# Run 级全品牌综合排名快照：molizhishu 采集的 overall + 各单平台 规范结果，落入 geo_metric_snapshot。
# 只在 persist_results 平台循环结束后调用一次；prompt_id 为 NULL，platform_code 维度区分整体(NULL)与各单平台，
# brand_id 维度区分目标/竞品；soft-delete 同 Run 下不再属于目标/竞品、或不再属于当前平台集合的过期行。
def _upsert_run_comprehensive_rank_snapshots(
    db: Session,
    *,
    run: MonitorRun,
    target_brand_id: int,
    competitor_brand_ids: list[int],
    snapshot_at: datetime | None = None,
) -> None:
    # 仅 molizhishu 采集写 all_observed 快照；official / aidso 不写。
    if run.collection_source != "molizhishu":
        return
    # 防御：target 缺失时不写快照，避免误把现有 target/竞品快照当作 stale 软删。
    # load_run_context 已保证 target 必存在；此处仅做边界保护。
    if target_brand_id is None:
        return

    # 活动配置品牌集合 + brand_type 映射（target/competitor）
    brand_type_by_id: dict[int, str] = {target_brand_id: "target"}
    for competitor_id in competitor_brand_ids:
        brand_type_by_id[competitor_id] = "competitor"
    active_brand_ids = set(brand_type_by_id)

    now = snapshot_at or _store_now()
    metric_code = "brand_comprehensive_rank"

    # 解析 Run 平台集合：优先 run.platform_codes 归一化去重；空时回退 Answer 平台集合。
    platform_codes = _resolve_run_platform_codes(db, run)

    # 先写入整体 + 各单平台快照，记录本次实际落库的 (platform_code, brand_id) 集合。
    # comprehensive_rank 为 None（该 scope 无有效 Anser）时该 scope 不写任何行；下面据此统一软删陈旧行。
    written_keys: set[tuple[str | None, int]] = set()

    overall_rows = aggregate_all_observed_brand_rankings(
        db,
        project_id=run.project_id,
        run_id=run.id,
        platform_codes=None,
        start_at=None,
        end_at=None,
        answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
    )
    written_keys |= {
        (None, brand_id)
        for brand_id in _write_comprehensive_rank_scope_snapshots(
            db,
            run=run,
            rows=overall_rows,
            platform_code=None,
            active_brand_ids=active_brand_ids,
            brand_type_by_id=brand_type_by_id,
            metric_code=metric_code,
            now=now,
        )
    }
    # 单平台快照：每个平台 platform_codes=[p] 重新聚合，口径独立于整体与其它平台。
    for code in platform_codes:
        platform_rows = aggregate_all_observed_brand_rankings(
            db,
            project_id=run.project_id,
            run_id=run.id,
            platform_codes=[code],
            start_at=None,
            end_at=None,
            answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
        )
        written_keys |= {
            (code, brand_id)
            for brand_id in _write_comprehensive_rank_scope_snapshots(
                db,
                run=run,
                rows=platform_rows,
                platform_code=code,
                active_brand_ids=active_brand_ids,
                brand_type_by_id=brand_type_by_id,
                metric_code=metric_code,
                now=now,
            )
        }

    # 统一软删：本次未刷新（未落库）的活动快照一律失效，覆盖三类陈旧——
    # 品 brand 不再属于 target/competitor（写时已 skip）；平台已不在当前平台集合（该 scope 未迭代）；
    #   以及某仍选 scope 本次无有效 Anser（comprehensive_rank=None 未写新行）。
    # 整体(NULL) scope 本次有 rank 时已刷新入 written_keys，故不会被误删。
    stale_active = db.execute(
        select(MetricSnapshot).where(
            MetricSnapshot.project_id == run.project_id,
            MetricSnapshot.run_id == run.id,
            MetricSnapshot.metric_code == metric_code,
            MetricSnapshot.is_deleted.is_(False),
        )
    ).scalars().all()
    for row in stale_active:
        if (row.platform_code, row.brand_id) not in written_keys:
            row.is_deleted = True
            row.deleted_at = now


def _resolve_run_platform_codes(db: Session, run: MonitorRun) -> list[str]:
    """解析 Run 平台集合：优先 ``run.platform_codes`` 归一化去重；为空时回退该 Run 的 ``Answer.platform_code`` 去重集合。

    单平台综合排名快照维度由该集合决定；历史 Run 缺失该字段时按设计从 Anser 平台集合回退，保证回填与新代码口径一致。
    """
    codes = [code.strip() for code in (run.platform_codes or []) if code and code.strip()]
    if codes:
        return list(dict.fromkeys(codes))
    rows = db.execute(
        select(Answer.platform_code)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run.id,
            Answer.is_deleted.is_(False),
            Answer.platform_code.is_not(None),
        )
        .distinct()
    ).scalars().all()
    return [code for code in rows if code]


def _write_comprehensive_rank_scope_snapshots(
    db: Session,
    *,
    run: MonitorRun,
    rows: list,
    platform_code: str | None,
    active_brand_ids: set[int],
    brand_type_by_id: dict[int, str],
    metric_code: str,
    now: datetime,
) -> set[int]:
    """按指定平台范围（None=整体，单平台编码=该平台）写入目标/竞品综合排名快照。

    ``cohort_size`` 取该范围全品牌聚合行数；``decay_factor`` 固定使用当前 settings（分析写入时点），多平台历史趋势重算时由 dashboard 从 Run 整体快照读取并显式传入。
    返回本次实际落库的 ``brand_id`` 集合，供调用方据此软删该 scope 下未刷新的陈旧快照。
    """
    cohort_size = len(rows)
    decay_factor_str = str(settings.RANK_COMPETITIVENESS_DECAY_FACTOR)
    written_brand_ids: set[int] = set()
    for row in rows:
        if row.brand_id is None or row.brand_id not in active_brand_ids:
            continue
        # comprehensive_rank 为 None（无有效回答）时跳过；metric_value 需为整数排名
        if row.comprehensive_rank is None:
            continue
        configured_brand_type = brand_type_by_id[row.brand_id]
        metric_json = {
            "brand_name": row.brand_name,
            "brand_type": configured_brand_type,
            "ranking_scope": "all_observed",
            "rank_score": str(row.rank_score) if row.rank_score is not None else None,
            "rank_value_sum": str(row.rank_value_sum),
            "rank_observation_count": row.rank_observation_count,
            "rank_denominator": row.rank_denominator,
            "rank_coverage_rate": str(row.rank_coverage_rate),
            "average_rank": str(row.average_rank) if row.average_rank is not None else None,
            "cohort_size": cohort_size,
            "decay_factor": decay_factor_str,
            "calculation_version": 1,
            "collection_source": run.collection_source,
        }
        payload = {
            "project_id": run.project_id,
            "run_id": run.id,
            "platform_code": platform_code,
            "prompt_id": None,
            "brand_id": row.brand_id,
            "metric_code": metric_code,
            "numerator": None,
            "denominator": None,
            "metric_value": Decimal(row.comprehensive_rank),
            "metric_json": metric_json,
            "prompt_set_version": run.prompt_set_version,
            "is_comparable": True,
            "completeness_rate": _decimal(row.rank_coverage_rate),
            "snapshot_at": now,
        }
        _save_metric_snapshot(
            db,
            project_id=run.project_id,
            run_id=run.id,
            platform_code=platform_code,
            prompt_id=None,
            metric_code=metric_code,
            payload=payload,
            brand_id=row.brand_id,
        )
        written_brand_ids.add(row.brand_id)
    return written_brand_ids
