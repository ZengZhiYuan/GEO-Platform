"""分析触发与查询 API。"""

from __future__ import annotations


from fastapi import APIRouter, Depends, Path, Query

from sqlalchemy import func, select

from sqlalchemy.orm import Session


from app.core.database import get_db

from app.core.exceptions import BusinessException

from app.core.response import paginate, success

from app.geo_monitoring.services.analysis import AgentExecution, build_agent_llm_config

from app.geo_monitoring.services.collection_backfill import collection_backfill_is_active
from app.geo_monitoring.services.runs import (
    RUN_TERMINAL_STATUSES,
    get_run,
    get_run_for_update,
)

from app.worker.actors.analysis import analyze_run, maybe_enqueue_run_analysis


router = APIRouter()


def _agent_execution_payload(row: AgentExecution) -> dict:

    return {
        "id": row.id,
        "run_id": row.run_id,
        "platform_code": row.platform_code,
        "agent_code": row.agent_code,
        "status": row.status,
        "schema_version": row.schema_version,
        "input_snapshot": row.input_snapshot,
        "output_json": row.output_json,
        "model_name": row.model_name,
        "prompt_version": row.prompt_version,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "error_message": row.error_message,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


@router.post("/runs/{run_id}/analyze", summary="手工触发或重跑分析")

# 校验 Agent 配置后将分析异步入队，避免真实 LLM 同步阻塞 HTTP 请求

def trigger_run_analysis(
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:

    run = get_run_for_update(db, run_id)

    if run.workflow_mode == "collection_only":
        raise BusinessException(
            message="采集专用运行不包含分析阶段",
            code=40910,
            status_code=409,
        )

    if run.workflow_finalized_at is None:
        raise BusinessException(
            message="项目流程尚未收尾，不能开始分析",
            code=40910,
            status_code=409,
        )

    if run.status == "cancelled":
        raise BusinessException(
            message="已取消的运行不能开始分析",
            code=40910,
            status_code=409,
        )

    if run.status not in RUN_TERMINAL_STATUSES:
        raise BusinessException(
            message="采集尚未完成，暂不可分析",
            code=40910,
            status_code=409,
        )

    if run.collection_status not in RUN_TERMINAL_STATUSES:
        raise BusinessException(
            message="采集尚未完成，暂不可分析",
            code=40910,
            status_code=409,
        )

    if run.analysis_status == "running":
        raise BusinessException(
            message="分析正在进行中，请勿重复触发",
            code=40911,
            status_code=409,
        )

    if collection_backfill_is_active(run):
        raise BusinessException(
            message="采集补录正在进行，暂不可触发分析",
            code=40914,
            status_code=409,
        )

    build_agent_llm_config()

    queued = maybe_enqueue_run_analysis(
        run_id, db=db, force=True, dispatch=analyze_run.send
    )

    db.refresh(run)

    return success(
        {
            "run_id": run_id,
            "analysis_status": run.analysis_status,
            "queued": queued,
            "run_analysis_status": run.analysis_status,
        }
    )


@router.get("/runs/{run_id}/analysis", summary="获取运行平台指标与洞察")
def get_run_analysis(
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    from app.geo_monitoring.services.observation_readers import (
        build_run_analysis_payload,
    )

    return success(build_run_analysis_payload(db, run_id))


@router.get("/runs/{run_id}/agent-executions", summary="分页查询 Agent 执行审计")

# 分页查询运行的 Agent 执行审计记录

def list_agent_executions(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    platform_code: str | None = Query(None, max_length=32),
    agent_code: str | None = Query(None, max_length=64),
    db: Session = Depends(get_db),
) -> dict:

    get_run(db, run_id)

    conditions = [
        AgentExecution.run_id == run_id,
        AgentExecution.is_deleted.is_(False),
    ]

    if platform_code:
        conditions.append(AgentExecution.platform_code == platform_code)

    if agent_code:
        conditions.append(AgentExecution.agent_code == agent_code)

    total = (
        db.scalar(select(func.count()).select_from(AgentExecution).where(*conditions))
        or 0
    )

    items = list(
        db.execute(
            select(AgentExecution)
            .where(*conditions)
            .order_by(AgentExecution.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    data = [_agent_execution_payload(item) for item in items]

    return paginate(data, total=total, page=page, page_size=page_size)


# 原 /runs/{run_id}/llm-call-logs 路由与 LLM 失败日志 payload 已迁往
# api/llm_call_logs.py（统一 LLM 失败审计），不再从本模块暴露。
