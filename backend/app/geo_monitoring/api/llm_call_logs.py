"""统一 LLM 失败审计日志查询 API（全局列表 / 详情 / Run 兼容入口）。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import BusinessException
from app.core.response import paginate, success
from app.core.timezone import format_utc_datetime, to_store
from app.geo_monitoring.services.runs import get_run
from app.geo_monitoring.services.tenant_access import list_tenant_filter
from app.models.llm_call_log import LLMCallLog


router = APIRouter()


def _tenant_condition() -> list:
    conditions = [LLMCallLog.is_deleted.is_(False)]
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(LLMCallLog.tenant_id == tenant_id)
    return conditions


def _require_aware_bound(value: datetime | None, *, name: str) -> datetime | None:
    """校验时间筛选入参必须带时区偏移，并归一化为 UTC aware。"""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise BusinessException(
            message=f"{name} 必须包含时区偏移（如 Z 或 +00:00）", code=422
        )
    return to_store(value)


def _summary_payload(row: LLMCallLog, *, agent_code_compat: bool = False) -> dict:
    """列表摘要：不含正文，只输出正文存在标记；Run 兼容入口附带 agent_code。"""
    data = {
        "id": row.id,
        "call_id": row.call_id,
        "request_id": row.request_id,
        "source": row.source,
        "operation": row.operation,
        "biz_type": row.biz_type,
        "biz_id": row.biz_id,
        "project_id": row.project_id,
        "run_id": row.run_id,
        "tenant_id": row.tenant_id,
        "platform_code": row.platform_code,
        "provider": row.provider,
        "model": row.model,
        "template_key": row.template_key,
        "prompt_version": row.prompt_version,
        "failure_stage": row.failure_stage,
        "error_category": row.error_category,
        "error_code": row.error_code,
        "error_message": row.error_message,
        "repair_attempted": row.repair_attempted,
        "attempts": row.attempts,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "has_rendered_prompt": row.rendered_prompt is not None,
        "has_raw_response": row.raw_response is not None,
        "has_initial_parse_error": row.initial_parse_error is not None,
        "has_repair_raw_response": row.repair_raw_response is not None,
        "has_repair_parse_error": row.repair_parse_error is not None,
        "started_at": format_utc_datetime(row.started_at) if row.started_at else None,
        "finished_at": format_utc_datetime(row.finished_at) if row.finished_at else None,
    }
    if agent_code_compat:
        # 兼容：旧 agent_code 字段已泛化为 operation
        data["agent_code"] = row.operation
    return data


def _detail_payload(row: LLMCallLog) -> dict:
    data = _summary_payload(row)
    data.pop("has_rendered_prompt")
    data.pop("has_raw_response")
    data.pop("has_initial_parse_error")
    data.pop("has_repair_raw_response")
    data.pop("has_repair_parse_error")
    data["rendered_prompt"] = row.rendered_prompt
    data["raw_response"] = row.raw_response
    data["initial_parse_error"] = row.initial_parse_error
    data["repair_raw_response"] = row.repair_raw_response
    data["repair_parse_error"] = row.repair_parse_error
    return data


@router.get(
    "/llm-call-logs",
    summary="分页查询全域 LLM 失败审计日志",
)
def list_llm_call_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    source: str | None = Query(None, max_length=64),
    operation: str | None = Query(None, max_length=64),
    biz_type: str | None = Query(None, max_length=32),
    biz_id: str | None = Query(None, max_length=64),
    project_id: int | None = Query(None, ge=1),
    run_id: int | None = Query(None, ge=1),
    platform_code: str | None = Query(None, max_length=32),
    failure_stage: str | None = Query(None, max_length=16),
    error_category: str | None = Query(None, max_length=16),
    request_id: str | None = Query(None, max_length=128),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    start_at = _require_aware_bound(start_at, name="start_at")
    end_at = _require_aware_bound(end_at, name="end_at")
    conditions = _tenant_condition()
    if source:
        conditions.append(LLMCallLog.source == source)
    if operation:
        conditions.append(LLMCallLog.operation == operation)
    if biz_type:
        conditions.append(LLMCallLog.biz_type == biz_type)
    if biz_id:
        conditions.append(LLMCallLog.biz_id == biz_id)
    if project_id:
        conditions.append(LLMCallLog.project_id == project_id)
    if run_id:
        conditions.append(LLMCallLog.run_id == run_id)
    if platform_code:
        conditions.append(LLMCallLog.platform_code == platform_code)
    if failure_stage:
        conditions.append(LLMCallLog.failure_stage == failure_stage)
    if error_category:
        conditions.append(LLMCallLog.error_category == error_category)
    if request_id:
        conditions.append(LLMCallLog.request_id == request_id)
    if start_at:
        conditions.append(LLMCallLog.started_at >= start_at)
    if end_at:
        conditions.append(LLMCallLog.started_at <= end_at)

    total = db.scalar(select(func.count()).select_from(LLMCallLog).where(*conditions)) or 0
    items = list(
        db.execute(
            select(LLMCallLog)
            .where(*conditions)
            # 调用时间倒序，同刻按 id 倒序
            .order_by(LLMCallLog.finished_at.desc(), LLMCallLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    data = [_summary_payload(item) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.get(
    "/llm-call-logs/{call_id}",
    summary="查询单条 LLM 失败审计日志详情",
)
def get_llm_call_log_detail(
    call_id: str = Path(..., max_length=64),
    db: Session = Depends(get_db),
) -> dict:
    conditions = _tenant_condition() + [LLMCallLog.call_id == call_id]
    row = db.scalar(select(LLMCallLog).where(*conditions))
    if row is None:
        raise BusinessException(message="LLM 失败日志不存在", code=40400)
    return success(_detail_payload(row))


@router.get(
    "/runs/{run_id}/llm-call-logs",
    summary="分页查询 Run 的 LLM 失败调用日志（兼容旧 agent_code 入口）",
)
def list_run_llm_call_logs(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    platform_code: str | None = Query(None, max_length=32),
    agent_code: str | None = Query(None, max_length=64),
    error_category: str | None = Query(None, max_length=20),
    db: Session = Depends(get_db),
) -> dict:
    get_run(db, run_id)
    conditions = _tenant_condition() + [LLMCallLog.run_id == run_id]
    if platform_code:
        conditions.append(LLMCallLog.platform_code == platform_code)
    if agent_code:
        # 兼容：旧 agent_code 参数映射到泛化 operation 字段
        conditions.append(LLMCallLog.operation == agent_code)
    if error_category:
        conditions.append(LLMCallLog.error_category == error_category)

    total = db.scalar(select(func.count()).select_from(LLMCallLog).where(*conditions)) or 0
    items = list(
        db.execute(
            select(LLMCallLog)
            .where(*conditions)
            .order_by(LLMCallLog.finished_at.desc(), LLMCallLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    data = [_summary_payload(item, agent_code_compat=True) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)
