"""作品引用追踪 API。"""

from __future__ import annotations

from datetime import datetime
from enum import IntEnum

from fastapi import APIRouter, Depends, File, Path, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.response import paginate, success
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.work_citation_schemas import (
    CitationTrackingRunResponse,
    CitationTrackingSummaryResponse,
    DeleteTrackedWorkResponse,
    TrackedWorkBatchCreate,
    TrackedWorkBatchResponse,
    TrackedWorkDetailResponse,
    TrackedWorkImportResponse,
    TrackedWorkListResponse,
    WorkCitationListResponse,
)
from app.geo_monitoring.repositories import runs as run_repo
from app.geo_monitoring.services import work_citation_tracking as service
from app.geo_monitoring.services import work_citation_files as file_service
from app.geo_monitoring.services.run_citation_tracking import (
    TrackingDispatchError,
    build_tracking_payload,
    is_revoked_tracking_snapshot,
    maybe_enqueue_tracking,
    tracking_readiness,
)


def require_work_citation_tracking_enabled() -> None:
    """在回填和压测完成前隐藏整组接口，避免返回误导性零值。"""
    if not get_settings().WORK_CITATION_TRACKING_ENABLED:
        raise BusinessException("作品引用追踪功能未启用", code=40400)


router = APIRouter(dependencies=[Depends(require_work_citation_tracking_enabled)])


class WorkPageSize(IntEnum):
    TEN = 10
    TWENTY = 20
    FIFTY = 50


def _get_visible_tracking_run(
    db: Session, project_id: int, run_id: int
) -> MonitorRun:
    service.ensure_project_access(db, project_id)
    run = run_repo.get_by_id(db, run_id)
    if run is None or run.project_id != project_id:
        raise BusinessException(message="监测运行不存在", code=40400)
    if run.status == "cancelled":
        raise BusinessException(
            message="已取消的运行不能执行作品引用追踪",
            code=40910,
            status_code=409,
        )
    return run


def _require_tracking_upstream_ready(run: MonitorRun) -> None:
    readiness = tracking_readiness(run)
    if not readiness.ready:
        raise BusinessException(
            message="作品引用追踪前置阶段尚未完成",
            code=40910,
            status_code=409,
        )


def _get_trigger_ready_tracking_run(
    db: Session, project_id: int, run_id: int
) -> MonitorRun:
    run = _get_visible_tracking_run(db, project_id, run_id)
    _require_tracking_upstream_ready(run)
    return run


@router.get(
    "/projects/{project_id}/citation-tracking/runs/{run_id}",
    summary="查询 Run 作品引用追踪状态",
    response_model=CitationTrackingRunResponse,
)
def get_run_citation_tracking_status(
    project_id: int = Path(..., ge=1),
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    run = _get_visible_tracking_run(db, project_id, run_id)
    if not is_revoked_tracking_snapshot(run):
        _require_tracking_upstream_ready(run)
    return success(build_tracking_payload(run))


@router.post(
    "/projects/{project_id}/citation-tracking/runs/{run_id}/trigger",
    summary="触发 Run 作品引用追踪",
    response_model=CitationTrackingRunResponse,
)
def trigger_run_citation_tracking(
    project_id: int = Path(..., ge=1),
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    run = _get_visible_tracking_run(db, project_id, run_id)
    if run.workflow_mode == "collection_only" and run.workflow_finalized_at is None:
        from app.geo_monitoring.services.run_finalization import (
            finalize_collection_for_tracking,
        )

        finalize_collection_for_tracking(db, run_id)
    _get_trigger_ready_tracking_run(db, project_id, run_id)
    try:
        queued = maybe_enqueue_tracking(db, run_id, allow_failed=True)
    except TrackingDispatchError as exc:
        raise BusinessException(
            message="作品引用追踪任务投递失败",
            code=50303,
            status_code=503,
        ) from exc
    run = _get_trigger_ready_tracking_run(db, project_id, run_id)
    payload = build_tracking_payload(run)
    payload["queued"] = queued
    return success(payload)


@router.get(
    "/projects/{project_id}/citation-tracking/summary",
    summary="作品引用追踪概览",
    response_model=CitationTrackingSummaryResponse,
)
def get_citation_tracking_summary(
    project_id: int = Path(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    return success(
        service.get_summary(
            db,
            project_id,
            start_at=start_at,
            end_at=end_at,
            platform_codes=platform_codes,
        )
    )


@router.post(
    "/projects/{project_id}/citation-tracking/works/batch",
    summary="批量新增追踪作品",
    response_model=TrackedWorkBatchResponse,
)
def create_tracked_works_batch(
    payload: TrackedWorkBatchCreate,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    return success(service.create_works_batch(db, project_id, payload))


@router.get(
    "/projects/{project_id}/citation-tracking/works",
    summary="查询追踪作品记录",
    response_model=TrackedWorkListResponse,
)
def list_tracked_works(
    project_id: int = Path(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    keyword: str | None = Query(None, max_length=100),
    source_keyword: str | None = Query(None, max_length=100),
    link_status: str | None = Query(None, pattern="^(normal|invalid)$"),
    sort_by: str = Query("created_at", pattern="^(created_at|first_cited_at)$"),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: WorkPageSize = Query(WorkPageSize.TEN),
    db: Session = Depends(get_db),
) -> dict:
    items, total = service.list_works(
        db,
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        keyword=keyword,
        source_name=source_keyword,
        link_status=link_status,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        page_size=int(page_size),
    )
    return paginate(items, total, page, int(page_size))


@router.post(
    "/projects/{project_id}/citation-tracking/works/import",
    summary="从 XLS/XLSX 原子导入追踪作品",
    response_model=TrackedWorkImportResponse,
)
def import_tracked_works(
    project_id: int = Path(..., ge=1),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict:
    max_bytes = get_settings().WORK_TRACKING_IMPORT_MAX_BYTES
    content = file.file.read(max_bytes + 1)
    return success(
        file_service.import_works(
            db,
            project_id,
            content=content,
            filename=file.filename or "",
        )
    )


@router.get(
    "/projects/{project_id}/citation-tracking/works/import-template",
    summary="下载追踪作品导入模板",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/vnd.ms-excel": {
                    "schema": {"type": "string", "format": "binary"}
                },
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                },
            }
        }
    },
)
def download_tracked_work_import_template(
    project_id: int = Path(..., ge=1),
    format: str = Query("xlsx", pattern="^(xls|xlsx)$"),
    db: Session = Depends(get_db),
) -> Response:
    # 先执行项目/租户校验；模板本身不含项目数据。
    service.ensure_project_access(db, project_id)
    content, filename, media_type = file_service.build_import_template(format)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/projects/{project_id}/citation-tracking/works/export",
    summary="导出作品汇总与引用明细 XLSX",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                }
            }
        }
    },
)
def export_tracked_works(
    project_id: int = Path(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    keyword: str | None = Query(None, max_length=100),
    source_keyword: str | None = Query(None, max_length=100),
    link_status: str | None = Query(None, pattern="^(normal|invalid)$"),
    db: Session = Depends(get_db),
) -> Response:
    content, filename = file_service.build_export_workbook(
        db,
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        keyword=keyword,
        source_keyword=source_keyword,
        link_status=link_status,
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/projects/{project_id}/citation-tracking/works/{work_id}",
    summary="查询追踪作品详情",
    response_model=TrackedWorkDetailResponse,
)
def get_tracked_work_detail(
    project_id: int = Path(..., ge=1),
    work_id: int = Path(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    return success(
        service.get_work_detail(
            db,
            project_id,
            work_id,
            start_at=start_at,
            end_at=end_at,
            platform_codes=platform_codes,
        )
    )


@router.get(
    "/projects/{project_id}/citation-tracking/works/{work_id}/citations",
    summary="查询作品引用明细",
    response_model=WorkCitationListResponse,
)
def list_tracked_work_citations(
    project_id: int = Path(..., ge=1),
    work_id: int = Path(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    items, total = service.list_work_citations(
        db,
        project_id,
        work_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        page=page,
        page_size=page_size,
    )
    return paginate(items, total, page, page_size)


@router.delete(
    "/projects/{project_id}/citation-tracking/works/{work_id}",
    summary="删除追踪作品",
    response_model=DeleteTrackedWorkResponse,
)
def delete_tracked_work(
    project_id: int = Path(..., ge=1),
    work_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    service.delete_work(db, project_id, work_id)
    return success({"work_id": work_id, "deleted": True})
