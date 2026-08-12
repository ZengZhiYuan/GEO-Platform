"""监测运行 API。"""

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_monitoring.schemas import (
    MonitorRunOut,
    QueryTaskStatus,
    RunCreate,
    RunFinalizeOut,
    RunStatus,
)
from app.geo_monitoring.services import runs as run_service
from app.worker.actors.collection import backfill_failed_collections

router = APIRouter()


# 旧查询任务模型已由 Observation 事实矩阵取代：恒空存根（保留 run 存在性校验）
def _list_query_tasks(
    db: Session,
    *,
    run_id: int,
    page: int,
    page_size: int,
    status: QueryTaskStatus | None,
    platform_code: str | None,
) -> dict:
    run_service.list_query_tasks(
        db,
        run_id=run_id,
        page=page,
        page_size=page_size,
        status=status.value if status else None,
        platform_code=platform_code,
    )
    return paginate([], total=0, page=page, page_size=page_size)


@router.get("/runs", summary="分页查询监测运行")
# 分页查询监测运行，支持按项目、状态与时间范围筛选
def list_runs(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    project_id: int | None = Query(None, ge=1),
    status: RunStatus | None = Query(None),
    created_after: datetime | None = Query(None),
    created_before: datetime | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    items, total = run_service.list_runs(
        db,
        page=page,
        page_size=page_size,
        project_id=project_id,
        status=status.value if status else None,
        created_after=created_after,
        created_before=created_before,
    )
    data = [MonitorRunOut.model_validate(item).model_dump(mode="json") for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.post("/runs", summary="创建监测运行")
# 创建运行时恒冻结事实版本并生成 Observation 事实矩阵
def create_run(payload: RunCreate, db: Session = Depends(get_db)) -> dict:
    run = run_service.create_run(db, payload)
    return success(MonitorRunOut.model_validate(run).model_dump(mode="json"))


@router.get("/runs/{run_id}", summary="获取监测运行详情")
# 获取监测运行详情及汇总统计
def get_run(run_id: int = Path(..., ge=1), db: Session = Depends(get_db)) -> dict:
    run = run_service.get_run_detail(db, run_id)
    return success(run.model_dump(mode="json"))


@router.get("/runs/{run_id}/progress", summary="查询采集进度")
# 轻量轮询接口：仅返回 run 状态与完成率，不触发采集/分析/报告
def get_run_progress(run_id: int = Path(..., ge=1), db: Session = Depends(get_db)) -> dict:
    progress = run_service.get_run_progress(db, run_id)
    return success(progress.model_dump(mode="json"))


@router.post("/runs/{run_id}/finalize", summary="收尾项目流程并推进分析")
def finalize_run_workflow(
    run_id: int = Path(..., ge=1), db: Session = Depends(get_db)
) -> dict:
    from app.geo_monitoring.services.run_finalization import (
        finalize_run_workflow as finalize_service,
    )

    result = finalize_service(db, run_id)
    payload = RunFinalizeOut(
        run_id=result.run.id,
        workflow_finalized=result.run.workflow_finalized_at is not None,
        workflow_finalized_at=result.run.workflow_finalized_at,
        workflow_mode=result.run.workflow_mode,
        analysis_queued=result.analysis_queued,
        analysis_status=result.run.analysis_status,
        citation_tracking_status=result.run.citation_tracking_status,
    )
    return success(payload.model_dump(mode="json"))


@router.post("/runs/{run_id}/cancel", summary="取消监测运行")
# 取消进行中的监测运行
def cancel_run(run_id: int = Path(..., ge=1), db: Session = Depends(get_db)) -> dict:
    run = run_service.cancel_run(db, run_id)
    return success(MonitorRunOut.model_validate(run).model_dump(mode="json"))


@router.post("/runs/{run_id}/stop-monitoring", summary="停止监测运行")
# 停止采集中的模力指数运行：阻断分析/报告、软删除 run 及关联数据、后台停止第三方任务
def stop_monitoring(run_id: int = Path(..., ge=1), db: Session = Depends(get_db)) -> dict:
    data = run_service.stop_monitoring(db, run_id)
    return success(data)


@router.post("/runs/{run_id}/retry-failed", summary="重试失败任务")
# 重试运行中失败的查询子任务
def retry_failed(run_id: int = Path(..., ge=1), db: Session = Depends(get_db)) -> dict:
    run, retried_count = run_service.retry_failed_tasks(db, run_id)
    payload = MonitorRunOut.model_validate(run).model_dump(mode="json")
    payload["retried_count"] = retried_count
    return success(payload)


@router.post("/runs/{run_id}/backfill-failed-collections", summary="手工补录失败采集数据")
# 只认领并异步投递 collection 队列，不同步执行第三方请求；重复调用返回原 job_id
def backfill_failed_collections_api(
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    from app.core.exceptions import BusinessException
    from app.geo_monitoring.schemas import CollectionBackfillTriggerOut
    from app.geo_monitoring.services import collection_backfill as backfill_service

    claimed = backfill_service.claim_collection_backfill(db, run_id)
    if claimed.queued and not claimed.deduplicated and claimed.job_id is not None:
        try:
            backfill_failed_collections.send(run_id, claimed.job_id)
        except Exception as exc:
            backfill_service.mark_collection_backfill_dispatch_failed(
                db, run_id, claimed.job_id, exc.__class__.__name__
            )
            raise BusinessException(
                message="补录任务投递失败",
                code=1,
                status_code=503,
            ) from exc
    payload = CollectionBackfillTriggerOut(**claimed.__dict__)
    return success(payload.model_dump(mode="json"))


@router.get("/runs/{run_id}/query-tasks", summary="分页查询运行任务")
# 分页查询运行下的查询子任务
def list_query_tasks(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    status: QueryTaskStatus | None = Query(None),
    platform_code: str | None = Query(None, max_length=32),
    db: Session = Depends(get_db),
) -> dict:
    return _list_query_tasks(
        db,
        run_id=run_id,
        page=page,
        page_size=page_size,
        status=status,
        platform_code=platform_code,
    )


@router.get("/runs/{run_id}/tasks", summary="分页查询运行任务（别名）")
# 查询子任务分页接口的别名路由
def list_tasks(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    status: QueryTaskStatus | None = Query(None),
    platform_code: str | None = Query(None, max_length=32),
    db: Session = Depends(get_db),
) -> dict:
    return _list_query_tasks(
        db,
        run_id=run_id,
        page=page,
        page_size=page_size,
        status=status,
        platform_code=platform_code,
    )
