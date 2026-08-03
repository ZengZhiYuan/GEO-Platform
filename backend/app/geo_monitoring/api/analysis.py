"""分析触发与查询 API。"""



from __future__ import annotations



from decimal import Decimal



from fastapi import APIRouter, Depends, Path, Query

from sqlalchemy import func, select

from sqlalchemy.orm import Session



from app.core.database import get_db

from app.core.exceptions import BusinessException

from app.core.response import paginate, success

from app.geo_monitoring.services.analysis import (

    AgentExecution,

    PlatformAnalysis,

    build_agent_llm_config,

    create_agent_llm_client,

)

from app.geo_monitoring.services.runs import RUN_TERMINAL_STATUSES, get_run

from app.worker.actors.analysis import analyze_run



router = APIRouter()





def _summary_rate(row: PlatformAnalysis, metric_code: str) -> str:

    metrics = ((row.summary_json or {}).get("metrics") or {})

    metric = metrics.get(metric_code) or {}

    value = metric.get("rate")

    if value is None:

        return "0.0000"

    return str(Decimal(str(value)).quantize(Decimal("0.0001")))





def _summary_count(row: PlatformAnalysis, metric_code: str) -> int:

    metrics = ((row.summary_json or {}).get("metrics") or {})

    metric = metrics.get(metric_code) or {}

    return int(metric.get("numerator") or 0)




def _summary_metric_int(row: PlatformAnalysis, key: str) -> int:
    # Task 5：从 summary_json["metrics"] 读取裸整数计数（valid/brand_metric/excluded_brand）
    metrics = (row.summary_json or {}).get("metrics") or {}
    return int(metrics.get(key) or 0)





# 将平台分析 ORM 行序列化为 API 响应字段

def _platform_analysis_payload(row: PlatformAnalysis) -> dict:

    return {

        "platform_code": row.platform_code,

        "status": row.status,

        "valid_answer_count": row.valid_answer_count,

        # Task 5：暴露品牌指标样本池计数，供前端展示样本池分布
        "brand_metric_answer_count": _summary_metric_int(row, "brand_metric_answer_count"),

        "excluded_brand_answer_count": _summary_metric_int(row, "excluded_brand_answer_count"),

        "data_completeness_rate": str(row.data_completeness_rate),

        "brand_mention_count": row.brand_mention_count,

        "brand_mention_rate": str(row.brand_mention_rate),

        "brand_first_count": row.brand_first_count,

        "brand_first_rate": str(row.brand_first_rate),

        "brand_first_among_mentions_rate": str(row.brand_first_among_mentions_rate),



        "brand_top1_mention_count": _summary_count(row, "brand_top1_mention_rate")

        or row.brand_first_count,



        "brand_top1_mention_rate": _summary_rate(row, "brand_top1_mention_rate")

        if row.summary_json

        else str(row.brand_first_rate),



        "brand_top3_mention_count": _summary_count(row, "brand_top3_mention_rate"),



        "brand_top3_mention_rate": _summary_rate(row, "brand_top3_mention_rate"),

        "top_competitors": row.top_competitors,

        "top_sources": row.top_sources,

        "prompt_competitiveness_summary": row.prompt_competitiveness_summary,

        "improvement_json": row.improvement_json,

        "summary_json": row.summary_json,

    }





# 将 Agent 执行审计 ORM 行序列化为 API 响应字段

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

# 获取运行各平台的确定性指标与 Agent 洞察

def get_run_analysis(

    run_id: int = Path(..., ge=1),

    db: Session = Depends(get_db),

) -> dict:

    run = get_run(db, run_id)

    rows = list(

        db.execute(

            select(PlatformAnalysis).where(

                PlatformAnalysis.run_id == run_id,

                PlatformAnalysis.is_deleted.is_(False),

            )

        )

        .scalars()

        .all()

    )

    return success(

        {

            "run_id": run_id,

            "analysis_status": run.analysis_status,

            "platforms": [_platform_analysis_payload(row) for row in rows],

        }

    )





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


