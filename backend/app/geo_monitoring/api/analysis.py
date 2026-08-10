"""分析触发与查询 API。"""



from __future__ import annotations






from fastapi import APIRouter, Depends, Path, Query

from sqlalchemy import func, select

from sqlalchemy.orm import Session



from app.core.database import get_db

from app.core.exceptions import BusinessException

from app.core.response import paginate, success

from app.geo_monitoring.services.analysis import (

    AgentExecution,

    LLMCallLog,

    build_agent_llm_config,

)

from app.geo_monitoring.services.runs import RUN_TERMINAL_STATUSES, get_run

from app.worker.actors.analysis import analyze_run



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

    run = get_run(db, run_id)



    if run.status not in RUN_TERMINAL_STATUSES:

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



    build_agent_llm_config()



    run.analysis_status = "pending"

    db.commit()



    analyze_run.send(run_id)



    db.refresh(run)

    return success(

        {

            "run_id": run_id,

            "analysis_status": "pending",

            "queued": True,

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



    total = db.scalar(select(func.count()).select_from(AgentExecution).where(*conditions)) or 0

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


def _llm_call_log_payload(row: LLMCallLog) -> dict:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "platform_code": row.platform_code,
        "agent_code": row.agent_code,
        "template_key": row.template_key,
        "request_id": row.request_id,
        "prompt_version": row.prompt_version,
        "error_category": row.error_category,
        "error_message": row.error_message,
        "rendered_prompt": row.rendered_prompt,
        "raw_response": row.raw_response,
        "repair_attempted": row.repair_attempted,
        "attempts": row.attempts,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


@router.get(
    "/runs/{run_id}/llm-call-logs",
    summary="分页查询 LLM 失败调用日志",
)
def list_llm_call_logs(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    platform_code: str | None = Query(None, max_length=32),
    agent_code: str | None = Query(None, max_length=64),
    error_category: str | None = Query(None, max_length=20),
    db: Session = Depends(get_db),
) -> dict:
    get_run(db, run_id)
    conditions = [
        LLMCallLog.run_id == run_id,
        LLMCallLog.is_deleted.is_(False),
    ]
    if platform_code:
        conditions.append(LLMCallLog.platform_code == platform_code)
    if agent_code:
        conditions.append(LLMCallLog.agent_code == agent_code)
    if error_category:
        conditions.append(LLMCallLog.error_category == error_category)

    total = (
        db.scalar(select(func.count()).select_from(LLMCallLog).where(*conditions))
        or 0
    )
    items = list(
        db.execute(
            select(LLMCallLog)
            .where(*conditions)
            .order_by(LLMCallLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    data = [_llm_call_log_payload(item) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


