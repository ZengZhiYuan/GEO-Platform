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
from app.core.response import success
from app.geo_monitoring.work_citation_schemas import (
    CitationTrackingSummaryResponse,
    DeleteTrackedWorkResponse,
    TrackedWorkBatchCreate,
    TrackedWorkBatchResponse,
    TrackedWorkBatchStatusRequest,
    TrackedWorkBatchStatusResponse,
    TrackedWorkBatchUrlUpdateRequest,
    TrackedWorkBatchUrlUpdateResponse,
    TrackedWorkDetailResponse,
    TrackedWorkImportResponse,
    TrackedWorkListResponse,
    TrackedWorkRetryResponse,
    WorkCitationListResponse,
    WorkCitationTrendResponse,
)
from app.geo_monitoring.services import work_citation_tracking as service
from app.geo_monitoring.services import work_citation_files as file_service


def require_work_citation_tracking_enabled() -> None:
    """在回填和压测完成前隐藏整组接口，避免返回误导性零值。"""
    if not get_settings().WORK_CITATION_TRACKING_ENABLED:
        raise BusinessException("作品引用追踪功能未启用", code=40400)


router = APIRouter(dependencies=[Depends(require_work_citation_tracking_enabled)])


class WorkPageSize(IntEnum):
    TEN = 10
    TWENTY = 20
    FIFTY = 50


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
    """1～100 条整批校验；项目内已追踪 URL 不重复写入，按行返回已有作品。"""
    return success(service.create_works_batch(db, project_id, payload))


@router.post(
    "/projects/{project_id}/citation-tracking/works/status/batch",
    summary="批量查询作品状态",
    response_model=TrackedWorkBatchStatusResponse,
)
def get_tracked_works_status_batch(
    payload: TrackedWorkBatchStatusRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    """按 ``work_ids`` 顺序返回 work_id/title/url/link_status；任一不可见则整批 40400。"""
    return success(service.get_works_status_batch(db, project_id, payload.work_ids))


@router.patch(
    "/projects/{project_id}/citation-tracking/works/urls/batch",
    summary="批量修改作品 URL",
    response_model=TrackedWorkBatchUrlUpdateResponse,
)
def update_tracked_work_urls_batch(
    payload: TrackedWorkBatchUrlUpdateRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    """按 ``work_id`` 整批原子替换主 URL；任一项失败则全部回滚。"""
    return success(service.update_work_urls_batch(db, project_id, payload.items))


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
    sort_by: str = Query(
        "created_at", pattern="^(created_at|first_cited_at|last_cited_at|citation_count)$"
    ),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: WorkPageSize = Query(WorkPageSize.TEN),
    allow_partial: bool = Query(
        False,
        deprecated=True,
        description="已废弃；始终返回 query_scope 所示的统一实际统计范围，不再影响结果",
    ),
    db: Session = Depends(get_db),
) -> dict:
    result = service.list_works(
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
        allow_partial=allow_partial,
    )
    return success(
        {
            "items": result.items,
            "total": result.total,
            "page": page,
            "page_size": int(page_size),
            "query_scope": result.query_scope.to_payload(),
        }
    )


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
    allow_partial: bool = Query(
        False,
        deprecated=True,
        description="已废弃；始终返回 query_scope 所示的统一实际统计范围，不再影响结果",
    ),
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
            allow_partial=allow_partial,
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
    items, total, actual_total, projection, query_scope = (
        service.list_work_citations(
            db,
            project_id,
            work_id,
            start_at=start_at,
            end_at=end_at,
            platform_codes=platform_codes,
            page=page,
            page_size=page_size,
        )
    )
    data = {
        "items": items,
        "total": total,
        "actual_total": actual_total,
        "page": page,
        "page_size": page_size,
        "query_scope": query_scope,
    }
    if projection is not None:
        # 证据分页保持精确事实行；coverage 状态随分页响应携带
        data["projection"] = projection
    return success(data)


@router.post(
    "/projects/{project_id}/citation-tracking/works/{work_id}/projection/retry",
    summary="幂等重试作品引用投影",
    response_model=TrackedWorkRetryResponse,
)
def retry_tracked_work_projection(
    project_id: int = Path(..., ge=1),
    work_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    """锁作品行 → 更高代 manual_retry(P2) → 提交后 kick；运行中重复调用只合并更高代。"""
    return success(service.retry_work_projection(db, project_id, work_id))


@router.get(
    "/projects/{project_id}/citation-tracking/works/{work_id}/trend",
    summary="每作品按日引用趋势",
    response_model=WorkCitationTrendResponse,
)
def get_work_citation_trend(
    project_id: int = Path(..., ge=1),
    work_id: int = Path(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    return success(
        service.get_work_citation_trend(
            db,
            project_id,
            work_id,
            start_at=start_at,
            end_at=end_at,
            platform_codes=platform_codes,
        )
    )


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
