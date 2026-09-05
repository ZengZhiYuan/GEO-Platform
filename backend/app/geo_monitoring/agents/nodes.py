"""LangGraph 分析节点实现。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_monitoring.agents.schemas import SCHEMA_VERSION
from app.geo_monitoring.analysis.dto import AnswerInput, CitationInput
from app.geo_monitoring.analysis.metrics import filter_valid_answers
from app.geo_monitoring.analysis.provider_rankings import (
    build_brand_mentions,
    rank_source_for,
)
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    load_run_context,
    read_analysis_runtime,
    summarize_analysis_llm_failures,
    write_analysis_runtime,
)

AnalysisState = dict[str, Any]


def _store_now() -> datetime:
    """返回当前数据表存储时间。"""
    return now_store()


def _stage_duration_ms(start_ns: int) -> int:
    """单调时钟耗时（毫秒），用于 analysis_runtime.stage_durations_ms。"""
    return int((time.perf_counter_ns() - start_ns) / 1_000_000)


def _answer_input_from_row(
    answer: Any,
    task_status: str = "success",
    *,
    collection_source: str = "official",
) -> AnswerInput:
    """将 Observation 事实行转换为仅用于有效回答计数的 DTO。"""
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
        rank_source=rank_source_for(collection_source),
    )


def load_run_data(state: AnalysisState, *, db: Session) -> AnalysisState:
    """归一化监测事实并加载品牌情绪提取所需的运行上下文。"""
    stage_started = time.perf_counter_ns()
    run_id = state["run_id"]
    from app.geo_monitoring.services.analysis_guard import persist_analysis_write
    from app.geo_monitoring.services.fact_normalization import (
        normalize_run_observation_facts,
    )

    # 归一化写入受 execution token 保护；提交后才进行可能等待的 LLM 调用。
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
        "valid_answer_count": len(valid_answers),
        "platform_failures": {},
    }
    if state.get("source_classifier_summary"):
        next_state["source_classifier_summary"] = state["source_classifier_summary"]
    for platform_code in set(state.get("source_classifier_failed_platforms") or []):
        next_state["platform_failures"].setdefault(platform_code, []).append(
            "source_domain_classifier"
        )

    if not valid_answers:
        next_state["analysis_status"] = "skipped"
        next_state["skip_reason"] = "no_valid_answers"
    db.commit()
    next_state["stage_durations_ms"] = {
        "load_run_data": _stage_duration_ms(stage_started)
    }
    return next_state


def _require_current_execution_token(db: Session, state: AnalysisState) -> None:
    """在 LLM 调用前确认本 Worker 仍持有该 Run 的执行权。"""
    from app.geo_monitoring.services.analysis_guard import (
        require_execution_token,
    )

    require_execution_token(db, state["run_id"], state.get("execution_token"))
    db.rollback()


def extract_brand_sentiment(
    state: AnalysisState,
    *,
    db: Session,
    llm_client: Any,
) -> AnalysisState:
    """对已提及品牌提取情绪短语；失败不改变主 Run 状态。"""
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
            execution_token=state.get("execution_token"),
        )
    )
    sentiment_job_count = summary["extracted_count"] + summary["failed_count"]
    return {
        "brand_sentiment_summary": summary,
        "sentiment_job_count": sentiment_job_count,
        "sentiment_llm_call_count": summary["llm_call_count"],
        "stage_durations_ms": {
            **state.get("stage_durations_ms", {}),
            "extract_brand_sentiment": _stage_duration_ms(stage_started),
        },
    }


def _orchestrator_started_at(run: MonitorRun) -> datetime | None:
    """读取 begin_run_analysis 写入的真实开始时间。"""
    raw = (run.result_json or {}).get("analysis_runtime", {}).get("started_at")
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
    """记录剩余分析步骤的耗时和实际 LLM 调用数。"""
    runtime = read_analysis_runtime(run)
    source_summary = state.get("source_classifier_summary") or {}
    runtime["stage_durations_ms"] = stage_durations_ms
    runtime["llm_call_counts"] = int(source_summary.get("llm_call_count") or 0) + int(
        state.get("sentiment_llm_call_count") or 0
    )
    runtime["valid_answer_count"] = int(state.get("valid_answer_count") or 0)
    runtime["platform_count"] = len(state.get("platform_codes") or [])
    runtime["sentiment_job_count"] = int(state.get("sentiment_job_count") or 0)
    runtime["sentiment_llm_call_count"] = int(
        state.get("sentiment_llm_call_count") or 0
    )
    write_analysis_runtime(run, runtime)


def persist_results(state: AnalysisState, *, db: Session) -> AnalysisState:
    """持久化 Run 状态和编排审计，不再写入旧平台洞察。"""
    from app.geo_monitoring.services.analysis_guard import persist_analysis_write

    stage_started = time.perf_counter_ns()
    run_id = state["run_id"]
    execution_token = state.get("execution_token")
    now = _store_now()
    skip_reason = (
        state.get("skip_reason") if state.get("analysis_status") == "skipped" else None
    )
    platform_failures = state.get("platform_failures") or {}
    analysis_status = (
        "skipped"
        if skip_reason is not None
        else "partial_success"
        if any(platform_failures.values())
        else "completed"
    )

    def _write(db: Session) -> None:
        run = db.execute(select(MonitorRun).where(MonitorRun.id == run_id)).scalar_one()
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
        elif platform_failures:
            analysis_error = summarize_analysis_llm_failures(platform_failures, [])
            result_json = dict(run.result_json or {})
            result_json["analysis_error"] = analysis_error
            run.result_json = result_json
            _upsert_execution(
                db,
                run_id=run_id,
                platform_code=None,
                agent_code="analysis_orchestrator",
                status="failed",
                error_message=analysis_error.get("message") or "信源类型分类部分失败",
                started_at=started,
                finished_at=now,
                input_snapshot={
                    "platform_failures": platform_failures,
                    "analysis_error": analysis_error,
                },
            )
        else:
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


def _merge_execution_record(existing: AgentExecution, fields: dict[str, Any]) -> None:
    """更新编排审计行，同时保存上一轮执行摘要。"""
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
    snapshot = dict(fields.get("input_snapshot") or {})
    snapshot["execution_history"] = history
    existing.status = fields["status"]
    existing.input_snapshot = snapshot
    existing.output_json = fields.get("output_json")
    existing.model_name = fields.get("model_name")
    existing.prompt_version = fields.get("prompt_version")
    existing.prompt_tokens = fields.get("prompt_tokens")
    existing.completion_tokens = fields.get("completion_tokens")
    existing.error_message = fields.get("error_message")
    existing.started_at = fields.get("started_at")
    existing.finished_at = fields.get("finished_at")


def _upsert_execution(db: Session, **fields: Any) -> None:
    """插入或更新单条编排执行审计记录。"""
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
    _merge_execution_record(existing, dict(fields))
