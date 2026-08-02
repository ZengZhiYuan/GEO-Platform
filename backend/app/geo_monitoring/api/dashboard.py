"""项目看板与趋势 API。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.analysis.public_metrics import PublicMetricCode
from app.geo_monitoring.services.dashboard import (
    build_dashboard_overview,
    build_project_dashboard,
    build_project_trends,
)
from app.geo_monitoring.services.prompt_taxonomy_filter import normalize_id_list

router = APIRouter()


@router.get("/projects/{project_id}/dashboard", summary="获取项目最新分析汇总")
def get_project_dashboard(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1, description="指定运行 ID，默认取最近已分析或已采集运行"),
    db: Session = Depends(get_db),
) -> dict:
    payload = build_project_dashboard(db, project_id, run_id=run_id)
    return success(payload)


@router.get(
    "/projects/{project_id}/dashboard/overview",
    summary="数据大盘页面级总览",
)
def get_project_dashboard_overview(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1, description="指定运行 ID，默认取最近已分析或已终态 run"),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    db: Session = Depends(get_db),
) -> dict:
    payload = build_dashboard_overview(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=normalize_id_list(prompt_ids),
    )
    return success(payload)


@router.get("/projects/{project_id}/trends", summary="按指标、平台和时间范围查询趋势")
def list_project_trends(
    project_id: int = Path(..., ge=1),
    metric_code: PublicMetricCode = Query(...),
    platform_code: str | None = Query(None, max_length=32),
    platform_codes: list[str] | None = Query(
        None,
        description=(
            "平台编码列表，用于限定平台集合；"
            "platform_scope=overall 时参与跨平台聚合，"
            "per_platform 时只返回所列平台各自序列（与 platform_code 互斥）"
        ),
    ),
    brand_id: int | None = Query(None, ge=1, description="品牌 ID；不传则返回全品牌维度快照"),
    brand_ids: list[int] | None = Query(
        None,
        description="品牌 ID 列表，用于多品牌趋势对比，例如 brand_ids=1&brand_ids=2",
    ),
    platform_scope: Literal["per_platform", "overall"] = Query(
        "per_platform",
        description=(
            "per_platform（默认）按平台维度返回各自快照；"
            "overall 聚合所有平台为一条整体趋势序列"
        ),
    ),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    data = build_project_trends(
        db,
        project_id,
        metric_code=metric_code.value,
        platform_code=platform_code,
        platform_codes=platform_codes,
        brand_id=brand_id,
        brand_ids=brand_ids,
        platform_scope=platform_scope,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=normalize_id_list(prompt_ids),
        page=page,
        page_size=page_size,
    )
    # 保留 items/total/page/page_size，并附带 data_scope；不改全局 paginate helper。
    return success(data)
