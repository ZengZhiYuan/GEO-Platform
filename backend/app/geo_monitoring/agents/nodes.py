"""LangGraph 分析节点实现。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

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
)
from app.geo_monitoring.analysis.metrics import (
    compute_platform_metrics,
    filter_valid_answers,
)
from app.geo_monitoring.analysis.provider_rankings import (
    build_brand_mentions,
    rank_source_for,
)
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.observation_models import CURRENT_NORMALIZATION_VERSION
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    load_run_context,
    serialize_state,
    summarize_analysis_llm_failures,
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


# 将 Observation 事实行转换为分析用 AnswerInput DTO
def _answer_input_from_row(
    answer: Any,
    task_status: str = "success",
    *,
    collection_source: str = "official",
) -> AnswerInput:
    # Task 5：contains_brand 直接读取 Observation 事实列（快照语义由采集期冻结）。
    return AnswerInput(
        answer_id=answer.id,
        prompt_id=answer.prompt_id,
        platform_code=answer.platform_code,
        task_status=task_status,
        normalized_text=answer.normalized_text or "",
        contains_brand=bool(answer.contains_brand),
        brand_mentions=build_brand_mentions(answer),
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
    # normalize 只 flush 不提交；后续 sentiment 节点会先 rollback 再以全新
    # 事务查询 ObservationBrand。不在此提交会把归一化事实一并回滚，导致
    # 情感提取全部 skip、geo_brand_sentiment_phrase 为空（run 12143 实证）。
    db.commit()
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
            # ObservationBrand.sentiment_label），此处仅做推荐意图分类。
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
    """对已提及品牌的 Observation 提取情绪短语（ObservationBrand 级情感事实）。

    失败只写 ObservationAnalysisState=failed，不写入 platform_failures，
    不改变主 run 状态。
    """
    if state.get("analysis_status") == "skipped":
        return {}

    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )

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
    insight_version = run.normalization_version or CURRENT_NORMALIZATION_VERSION

    for platform_code in state["platform_codes"]:
        metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
        if not metrics_dict:
            continue
        failures = platform_failures.get(platform_code) or []
        if failures:
            partial_platforms += 1
        else:
            completed_platforms += 1

        insights = (state.get("platform_insights") or {}).get(platform_code) or {}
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

    for record in state.get("execution_records") or []:
        _upsert_execution(db, **record)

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
