"""竞品分析页面级 API。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query
from pydantic import Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import BusinessException
from app.core.response import success
from app.geo_monitoring.services import competitor_analysis as competitor_analysis_service
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
from app.geo_monitoring.services.analytics_cache import cache_aside_get_or_build
from app.geo_monitoring.services.projects import require_active_project

router = APIRouter()

# 提示词 ID：FastAPI/Pydantic 在路由层强制 ge=1，非法值（0、负数、非整数）返回 422，
# 不在服务层静默丢弃。
PromptId = Annotated[int, Field(ge=1)]


@router.get(
    "/projects/{project_id}/competitor-analysis",
    summary="竞品分析页面级聚合",
)
def get_competitor_analysis(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1, description="指定运行 ID，默认取最近已分析或已终态 run"),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    brand_scope: str = Query(
        "top5",
        pattern="^(top5|all)$",
        description="品牌范围参数（top5 或 all）；当前仅校验并在响应中回显，未对榜单裁剪",
    ),
    db: Session = Depends(get_db),
) -> dict:
    project = require_active_project(db, project_id)
    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
    )
    params: dict = {"brand_scope": brand_scope}
    if platform_codes:
        params = {
            "brand_scope": brand_scope,
            "platform_codes": sorted(platform_codes),
        }
    data = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="competitor_analysis",
        params=params,
        builder=lambda: competitor_analysis_service._build_competitor_analysis_from_scope(
            db,
            project_id,
            scope,
            platform_codes=platform_codes,
            brand_scope=brand_scope,
            request_start_at=start_at,
            request_end_at=end_at,
        ),
    )
    return success(data)


@router.get(
    "/projects/{project_id}/competitor-analysis/global-rank-competitiveness",
    summary="全部提及品牌排名分页榜",
)
def get_global_rank_competitiveness(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1, description="指定运行 ID，默认取最近已分析或已终态 run"),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[PromptId] | None = Query(
        None,
        description=(
            "提示词 ID 列表，例如 prompt_ids=1&prompt_ids=2；"
            "多个提示词取并集"
        ),
    ),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    project = require_active_project(db, project_id)
    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
    )
    # 全品牌排名按问题维度统计：命中 Run 后必须指定 prompt_ids（至少一个），
    # 否则视为参数缺失；无 Run 时维持返回空榜的容错，不报错。
    # 校验须在缓存查询之前，避免空 prompt_ids 命中 canonical 全量缓存而绕过报错。
    if scope.anchor_run_id is not None and not prompt_ids:
        raise BusinessException(code=422, message="prompt_ids 为必填参数")
    # 排序 + 去重：使 prompt 顺序/重复不改变缓存参数哈希。
    normalized_prompt_ids = (
        sorted(set(prompt_ids)) if prompt_ids else None
    )
    # 无筛选默认参数须与 canonical 完全一致（保留标准 7/30 天缓存命中）；
    # 任一筛选 -> 参数集偏离 canonical -> 绕过缓存。
    params: dict[str, Any] = {"page": page, "page_size": page_size}
    if platform_codes or normalized_prompt_ids:
        params = {
            "page": page,
            "page_size": page_size,
            "platform_codes": sorted(set(platform_codes or [])),
            "prompt_ids": normalized_prompt_ids or [],
        }
    data = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="competitor_global_rank",
        params=params,
        builder=lambda: competitor_analysis_service._build_global_rank_from_scope(
            db,
            project_id,
            scope,
            platform_codes=platform_codes,
            prompt_ids=normalized_prompt_ids,
            page=page,
            page_size=page_size,
            request_start_at=start_at,
            request_end_at=end_at,
        ),
    )
    return success(data)
