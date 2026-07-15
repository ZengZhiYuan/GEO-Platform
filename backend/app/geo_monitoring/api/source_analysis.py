"""信源引用分析页面级 API。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.services import source_analysis as source_analysis_service
from app.geo_monitoring.services.exports import csv_file_response

router = APIRouter()


@router.get(
    "/projects/{project_id}/source-analysis",
    summary="信源引用分析页面级聚合",
)
def get_source_analysis(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1, description="指定运行 ID，默认取最近已分析或已终态 run"),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    source_type: str | None = Query(None, description="信源展示类型 code，见 GET /source-types"),
    keyword: str | None = Query(None, max_length=200, description="按域名或站点名模糊搜索"),
    metric: str = Query("links", pattern="^(links|rate)$", description="矩阵展示口径：links 或 rate"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    data = source_analysis_service.get_source_analysis(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        source_type=source_type,
        keyword=keyword,
        metric=metric,
        page=page,
        page_size=page_size,
    )
    return success(data)


@router.get(
    "/projects/{project_id}/source-analysis/export",
    summary="导出信源引用分析 CSV",
)
def export_source_analysis(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    source_type: str | None = Query(None),
    keyword: str | None = Query(None, max_length=200),
    metric: str = Query("links", pattern="^(links|rate)$"),
    db: Session = Depends(get_db),
):
    headers, rows = source_analysis_service.export_source_analysis_rows(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        source_type=source_type,
        keyword=keyword,
        metric=metric,
    )
    return csv_file_response(
        filename=f"source-analysis-{project_id}.csv",
        headers=headers,
        rows=rows,
    )


@router.get(
    "/projects/{project_id}/source-analysis/type-trends",
    summary="信源类型分布趋势（按天占比）",
)
def get_source_type_trends(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(
        None, ge=1, description="指定运行 ID，默认取最近已分析或已终态 run"
    ),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    source_type: str | None = Query(
        None, description="信源展示类型 code，见 GET /source-types；只返回指定类型的趋势序列"
    ),
    date_granularity: str = Query(
        "day", pattern="^(day)$", description="日期粒度，当前仅支持 day"
    ),
    db: Session = Depends(get_db),
) -> dict:
    # date_granularity 仅 day 一种合法值，服务层固定回显 day；入参保留作前向兼容占位。
    data = source_analysis_service.get_source_type_trends(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        source_type=source_type,
    )
    return success(data)


@router.get(
    "/runs/{run_id}/source-urls",
    summary="查询运行内指定信源域名的 URL 明细",
)
def get_run_source_urls(
    run_id: int = Path(..., ge=1),
    domain: str = Query(..., min_length=1, max_length=255, description="信源域名，规范化后精确匹配"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    data = source_analysis_service.get_source_urls(
        db,
        run_id,
        domain=domain,
        page=page,
        page_size=page_size,
    )
    return success(data)
