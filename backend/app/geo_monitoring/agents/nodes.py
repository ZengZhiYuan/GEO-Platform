"""LangGraph 分析节点实现。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings, settings
from app.core.timezone import now_store
from app.geo_monitoring.agents.concurrency import gather_bounded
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
    build_run_analysis_failure_context,
    load_run_context,
    read_analysis_runtime,
    serialize_state,
    summarize_analysis_llm_failures,
    write_analysis_runtime,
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


def _stage_duration_ms(start_ns: int) -> int:
    """单调时钟耗时（毫秒），用于 analysis_runtime.stage_durations_ms。"""
    return int((time.perf_counter_ns() - start_ns) / 1_000_000)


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
    stage_started = time.perf_counter_ns()
    run_id = state["run_id"]
    # Task 7：新 schema Run 在加载指标输入前写入品牌/引用归一化事实（不切换读取器）。
    # 归一化直接写品牌/引用事实与 AnalysisState，且与新执行并发写同一批事实表：
    # 纳入写临界区（advisory lock + 锁内 execution token 校验，40P01 有限重试），
    # stale 接管后旧 worker 在归一化前被 fence，不写也不与新执行并发改引用表。
    # normalize 只 flush 不提交，由 guard 统一 commit；后续 sentiment 节点会先
    # rollback 再以全新事务查询 ObservationBrand。不在此提交会把归一化事实一并
    # 回滚，导致情感提取全部 skip、geo_brand_sentiment_phrase 为空（run 12143 实证）。
    from app.geo_monitoring.services.analysis_guard import persist_analysis_write
    from app.geo_monitoring.services.fact_normalization import (
        normalize_run_observation_facts,
    )

    persist_analysis_write(
        db,
        run_id,
        state.get("execution_token"),
        lambda db: normalize_run_observation_facts(db, run_id),
    )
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
        "tenant_id": context["run"].tenant_id,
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
    # LLM await 前结束数据库事务：后续节点只读序列化状态，不访问 ORM 对象
    db.commit()
    next_state["stage_durations_ms"] = {
        "load_run_data": _stage_duration_ms(stage_started)
    }
    return next_state


# LLM 节点入口的前置 token 检查：已被 stale 接管的新执行取代时立即中止，
# 不消耗本已沉没的剩余 LLM 调用（写阶段另有锁内校验兜底接管发生在检查之后的窗口）。
# 检查本身会开启读事务，通过后立即 rollback 关闭——LLM await 期间不得持有 DB 事务
# （此处入口无待提交状态：load_run_data 已 commit、calculate_metrics 纯计算）。
def _require_current_execution_token(db: Session, state: AnalysisState) -> None:
    from app.geo_monitoring.services.analysis_guard import (
        require_execution_token,
    )

    require_execution_token(db, state["run_id"], state.get("execution_token"))
    db.rollback()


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
def classify_answers(
    state: AnalysisState,
    *,
    llm_client: LLMClientProtocol,
    db: Session,
) -> AnalysisState:
    if state.get("analysis_status") == "skipped":
        return {}
    _require_current_execution_token(db, state)

    stage_started = time.perf_counter_ns()

    # 平台级受控并行：平台间并发（上限 ANALYSIS_LLM_MAX_CONCURRENCY）、
    # 平台内严格串行；快速失败只跳过同平台剩余回答；结果按平台顺序合并。
    async def _run() -> tuple[dict[str, Any], dict[str, list[str]], list[dict[str, Any]]]:
        answers = [_deserialize_answer(item) for item in state["answers"]]
        valid_answers = filter_valid_answers(answers)
        answer_updates: dict[int, AnswerInput] = {
            answer.answer_id: answer for answer in answers
        }
        # 合并上游已记录的失败（如 load_run_data 写入的 source_domain_classifier 降级），
        # 避免本节点用空字典覆盖 state，导致仅信源分类失败时最终 Run 误判 completed。
        upstream_failures: dict[str, list[str]] = {
            platform_code: list(codes)
            for platform_code, codes in (state.get("platform_failures") or {}).items()
        }

        # 按平台分组：平台顺序与 state["platform_codes"] 一致，组内保持回答原始顺序
        platform_groups: list[tuple[str, list[AnswerInput]]] = []
        grouped_platforms: set[str] = set()
        for platform_code in state["platform_codes"]:
            if platform_code in grouped_platforms:
                continue
            grouped_platforms.add(platform_code)
            group = [
                answer
                for answer in valid_answers
                if answer.platform_code == platform_code
            ]
            if group:
                platform_groups.append((platform_code, group))

        async def _classify_platform(
            platform_item: tuple[str, list[AnswerInput]],
        ) -> tuple[dict[str, Any], dict[str, list[str]], list[dict[str, Any]]]:
            platform_code, group = platform_item
            classifications: dict[str, dict[str, Any]] = {}
            platform_failures: dict[str, list[str]] = {}
            execution_records: list[dict[str, Any]] = []
            platform_skip_llm = False

            for answer in group:
                answer_key = str(answer.answer_id)
                if platform_skip_llm:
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
                    if platform_skip_llm:
                        break

                    request = AgentLLMRequest(
                        template_key=template_key,
                        variables=variables,
                        output_schema=schema,
                        agent_code=agent_code,
                        request_id=f"run-{state['run_id']}-{platform_code}-{answer.answer_id}-{agent_code}",
                        failure_context=build_run_analysis_failure_context(
                            operation=agent_code,
                            run_id=state["run_id"],
                            project_id=state.get("project_id"),
                            tenant_id=state.get("tenant_id"),
                            platform_code=platform_code,
                        ),
                        run_id=state["run_id"],
                        platform_code=platform_code,
                        extra_body=_disable_thinking_extra_body(),
                    )
                    started_at = _store_now()
                    result = await _safe_generate_structured(llm_client, request)
                    finished_at = _store_now()
                    record = _execution_record_from_result(
                        run_id=state["run_id"],
                        platform_code=platform_code,
                        agent_code=agent_code,
                        request=request,
                        result=result,
                        started_at=started_at,
                        finished_at=finished_at,
                    )
                    execution_records.append(record)
                    if isinstance(result, AgentLLMFailure):
                        _append_platform_failure(
                            platform_failures, platform_code, agent_code
                        )
                        if _is_fast_fail_failure(result):
                            platform_skip_llm = True
                            break
                        continue
                    answer_labels["recommendation"] = result.parsed.model_dump()
                    current = replace(
                        current,
                        agent_recommendation=_recommendation_bool(result.parsed),
                    )
                    answer_updates[answer.answer_id] = current

                classifications[answer_key] = answer_labels

            return classifications, platform_failures, execution_records

        concurrency = get_settings().ANALYSIS_LLM_MAX_CONCURRENCY
        results = await gather_bounded(
            platform_groups,
            _classify_platform,
            limit=concurrency,
        )

        classifications: dict[str, dict[str, Any]] = {}
        platform_failures: dict[str, list[str]] = {
            platform_code: list(codes)
            for platform_code, codes in upstream_failures.items()
        }
        execution_records: list[dict[str, Any]] = []
        for (_, _group), (platform_classifications, platform_failures_part, records) in zip(
            platform_groups, results
        ):
            classifications.update(platform_classifications)
            for platform_code, codes in platform_failures_part.items():
                platform_failures.setdefault(platform_code, []).extend(codes)
            execution_records.extend(records)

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

    # 指标计算已由独立的 calculate_metrics 节点在分类完成后执行一次
    return {
        "answers": updated_answers,
        "classifications": classifications,
        "platform_failures": platform_failures,
        "execution_records": state.get("execution_records", []) + execution_records,
        "stage_durations_ms": {
            **state.get("stage_durations_ms", {}),
            "classify_answers": _stage_duration_ms(stage_started),
        },
    }


# 基于平台指标调用 LLM 生成风险评估与改进洞察
def generate_insights(
    state: AnalysisState,
    *,
    llm_client: LLMClientProtocol,
    db: Session,
) -> AnalysisState:
    if state.get("analysis_status") == "skipped":
        return {}
    _require_current_execution_token(db, state)

    stage_started = time.perf_counter_ns()

    # 平台级受控并行：平台间并发（上限 ANALYSIS_LLM_MAX_CONCURRENCY）、
    # 平台内 assess_risk → generate_insights 严格串行；上游失败的平台跳过；
    # 结果按平台顺序合并。
    async def _run() -> tuple[dict[str, Any], dict[str, list[str]], list[dict[str, Any]]]:
        platform_failures = dict(state.get("platform_failures") or {})

        async def _insights_for_platform(
            platform_code: str,
        ) -> tuple[dict[str, Any], dict[str, list[str]], list[dict[str, Any]]]:
            metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
            if not metrics_dict:
                return {}, {}, []
            if platform_failures.get(platform_code):
                return {}, {}, []

            platform_insights: dict[str, Any] = {}
            local_failures: dict[str, list[str]] = {}
            execution_records: list[dict[str, Any]] = []
            metrics = _deserialize_platform_metrics(metrics_dict)
            summary = _metrics_summary(metrics)
            local_failures.setdefault(platform_code, [])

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
                    failure_context=build_run_analysis_failure_context(
                        operation=agent_code,
                        run_id=state["run_id"],
                        project_id=state.get("project_id"),
                        tenant_id=state.get("tenant_id"),
                        platform_code=platform_code,
                    ),
                    run_id=state["run_id"],
                    platform_code=platform_code,
                    extra_body=_disable_thinking_extra_body(),
                )
                started_at = _store_now()
                result = await _safe_generate_structured(llm_client, request)
                finished_at = _store_now()
                execution_records.append(
                    _execution_record_from_result(
                        run_id=state["run_id"],
                        platform_code=platform_code,
                        agent_code=agent_code,
                        request=request,
                        result=result,
                        started_at=started_at,
                        finished_at=finished_at,
                    )
                )
                if isinstance(result, AgentLLMFailure):
                    _append_platform_failure(
                        local_failures, platform_code, agent_code
                    )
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

            return platform_insights, local_failures, execution_records

        concurrency = get_settings().ANALYSIS_LLM_MAX_CONCURRENCY
        results = await gather_bounded(
            list(state["platform_codes"]),
            _insights_for_platform,
            limit=concurrency,
        )

        platform_insights: dict[str, Any] = {}
        merged_failures = dict(platform_failures)
        execution_records: list[dict[str, Any]] = []
        for platform_code, (insights, local_failures, records) in zip(
            state["platform_codes"], results
        ):
            platform_insights.update(insights)
            for failure_platform, codes in local_failures.items():
                merged_failures.setdefault(failure_platform, []).extend(codes)
            execution_records.extend(records)

        return platform_insights, merged_failures, execution_records

    platform_insights, platform_failures, execution_records = asyncio.run(_run())
    return {
        "platform_insights": platform_insights,
        "platform_failures": platform_failures,
        "execution_records": state.get("execution_records", []) + execution_records,
        "stage_durations_ms": {
            **state.get("stage_durations_ms", {}),
            "generate_insights": _stage_duration_ms(stage_started),
        },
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
    _require_current_execution_token(db, state)

    stage_started = time.perf_counter_ns()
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
            # 每个 LLM 后短写事务的 fencing token：接管发生在 await 期间时
            # 旧 worker 的短语/标签/状态写入被 fence（brand_sentiment.py）
            execution_token=state.get("execution_token"),
        )
    )
    # 品牌情绪 job 数 = 实际发起 LLM 的品牌级任务（成功 + 失败）
    sentiment_job_count = summary["extracted_count"] + summary["failed_count"]
    return {
        "brand_sentiment_summary": summary,
        "sentiment_job_count": sentiment_job_count,
        "stage_durations_ms": {
            **state.get("stage_durations_ms", {}),
            "extract_brand_sentiment": _stage_duration_ms(stage_started),
        },
    }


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


def _write_analysis_runtime_stats(
    run: MonitorRun,
    state: AnalysisState,
    *,
    stage_durations_ms: dict[str, int],
) -> None:
    """把本次分析的分阶段耗时与统计写入 run.result_json.analysis_runtime。"""
    runtime = read_analysis_runtime(run)
    runtime["stage_durations_ms"] = stage_durations_ms
    runtime["llm_call_counts"] = len(state.get("execution_records") or [])
    runtime["valid_answer_count"] = int(state.get("valid_answer_count") or 0)
    runtime["platform_count"] = len(state.get("platform_codes") or [])
    runtime["sentiment_job_count"] = int(state.get("sentiment_job_count") or 0)
    write_analysis_runtime(run, runtime)


def persist_results(state: AnalysisState, *, db: Session) -> AnalysisState:
    """把分析结果持久化到数据库并更新运行状态。

    计算（状态推导）与写入拆分：写事务在 PostgreSQL advisory lock（按 run_id
    命名空间）+ execution token fencing 内执行（见 services/analysis_guard.py），
    stale 接管后旧 worker 被 fence（AnalysisExecutionFenced），不得覆盖新执行的
    PlatformInsight / AgentExecution / run 状态；DeadlockDetected（40P01）仅
    重试本短写事务，不重试整轮分析或 LLM 调用。
    """
    from app.geo_monitoring.services.analysis_guard import persist_analysis_write

    stage_started = time.perf_counter_ns()
    run_id = state["run_id"]
    execution_token = state.get("execution_token")
    now = _store_now()
    skip_reason = state.get("skip_reason") if state.get("analysis_status") == "skipped" else None

    platform_failures = state.get("platform_failures") or {}
    completed_platforms = 0
    partial_platforms = 0
    for platform_code in state["platform_codes"]:
        metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
        if not metrics_dict:
            continue
        failures = platform_failures.get(platform_code) or []
        if failures:
            partial_platforms += 1
        else:
            completed_platforms += 1
    if skip_reason is not None:
        analysis_status = "skipped"
    elif partial_platforms and completed_platforms:
        analysis_status = "partial_success"
    elif partial_platforms and not completed_platforms:
        analysis_status = "partial_success"
    else:
        analysis_status = "completed"

    def _write(db: Session) -> None:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == run_id)
        ).scalar_one()
        # 沿用 begin_run_analysis 认领时记录的真实开始时间，保证单次分析耗时可审计
        started = _orchestrator_started_at(run) or now

        if analysis_status == "skipped":
            _upsert_execution(
                db,
                run_id=run_id,
                platform_code=None,
                agent_code="analysis_orchestrator",
                status="skipped",
                error_message=skip_reason or "skipped",
                started_at=started,
                finished_at=now,
                input_snapshot={"reason": skip_reason},
            )
            _write_analysis_runtime_stats(
                run,
                state,
                stage_durations_ms={
                    **state.get("stage_durations_ms", {}),
                    "persist_results": _stage_duration_ms(stage_started),
                },
            )
            run.analysis_status = "skipped"
            return

        insight_version = run.normalization_version or CURRENT_NORMALIZATION_VERSION
        for platform_code in state["platform_codes"]:
            metrics_dict = (state.get("platform_metrics") or {}).get(platform_code)
            if not metrics_dict:
                continue
            failures = platform_failures.get(platform_code) or []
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

        upsert_execution_records(db, state.get("execution_records") or [])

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

        _write_analysis_runtime_stats(
            run,
            state,
            stage_durations_ms={
                **state.get("stage_durations_ms", {}),
                "persist_results": _stage_duration_ms(stage_started),
            },
        )
        run.analysis_status = analysis_status

    persist_analysis_write(db, run_id, execution_token, _write)
    if skip_reason is not None:
        return {"analysis_status": "skipped", "skip_reason": skip_reason}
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
    started_at: datetime,
    finished_at: datetime,
) -> dict[str, Any]:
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
            "started_at": started_at,
            "finished_at": finished_at,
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
        "started_at": started_at,
        "finished_at": finished_at,
    }


# 把新快照合并进现有执行记录行，保留旧快照到 execution_history（内容与顺序递增）
def _merge_execution_record(existing: AgentExecution, fields: Mapping[str, Any]) -> None:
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


def _execution_key(fields: Mapping[str, Any]) -> tuple[int, str, str, str | None]:
    return (
        fields["run_id"],
        fields["agent_code"],
        fields.get("schema_version", SCHEMA_VERSION),
        fields.get("platform_code"),
    )


# 插入或更新 Agent 执行审计记录（保留历史快照；单行调用方继续使用）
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
    _merge_execution_record(existing, fields)


def upsert_execution_records(
    db: Session, records: Sequence[Mapping[str, Any]]
) -> None:
    """按唯一键批量 upsert AgentExecution 执行记录。

    同 run 的全部 records 只查询一次现有行（候选键全覆盖），内存中按键合并，
    保留 execution_history 内容与顺序；最后统一 flush，供 persist_results 批量落库。
    """
    if not records:
        return
    run_ids = {record["run_id"] for record in records}
    agent_codes = {record["agent_code"] for record in records}
    schema_versions = {
        record.get("schema_version", SCHEMA_VERSION) for record in records
    }
    existing_by_key: dict[tuple[int, str, str, str | None], AgentExecution] = {}
    for row in db.execute(
        select(AgentExecution).where(
            AgentExecution.run_id.in_(list(run_ids) or [-1]),
            AgentExecution.agent_code.in_(list(agent_codes) or [-1]),
            AgentExecution.schema_version.in_(list(schema_versions) or [-1]),
            AgentExecution.is_deleted.is_(False),
        )
    ).scalars().all():
        existing_by_key[_execution_key(
            {
                "run_id": row.run_id,
                "agent_code": row.agent_code,
                "schema_version": row.schema_version,
                "platform_code": row.platform_code,
            }
        )] = row
    for fields in records:
        key = _execution_key(fields)
        existing = existing_by_key.get(key)
        if existing is None:
            pending = AgentExecution(**fields)
            db.add(pending)
            # 本批内同键后续记录合并进 pending 对象（同平台多回答的
            # classify_recommendation 等场景），避免同一次 flush 出现重复唯一键
            existing_by_key[key] = pending
            continue
        _merge_execution_record(existing, fields)
    db.flush()
