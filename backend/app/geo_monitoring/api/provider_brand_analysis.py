"""模力指数第三方品牌排名页面级 API。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.services import provider_brand_analysis as provider_brand_service
from app.geo_monitoring.services.analysis_scope import (
    resolve_history_scope,
    resolve_metric_scope,
    scope_payload,
)
from app.geo_monitoring.services.analytics_cache import cache_aside_get_or_build
from app.geo_monitoring.services.projects import require_active_project

router = APIRouter()


@router.get(
    "/projects/{project_id}/provider-brand-rankings",
    summary="模力指数第三方品牌排名榜（含未知品牌）",
)
def get_provider_brand_rankings(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(
        None, ge=1, description="指定运行 ID，默认取最近模力指数运行"
    ),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    brand_key: str | None = Query(None, description="按标准化品牌键精确过滤"),
    keyword: str | None = Query(None, description="按 provider 品牌名模糊过滤"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    # §2.1 list 一律 resolve_metric_scope：
    # - 显式 run_id → single_run（可附带 Answer 时间窗）
    # - 仅时间窗 → daily_latest（可锚到 official；空 molizhishu 榜是正确行为）
    # - 无参：保留最新模力指数偏好（既有契约），再落入 metric latest_run/single_run
    project = require_active_project(db, project_id)
    effective_run_id = run_id
    if run_id is None and start_at is None and end_at is None:
        mz_run = provider_brand_service._select_latest_molizhishu_run(db, project_id)
        effective_run_id = mz_run.id if mz_run is not None else None

    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=effective_run_id,
        start_at=start_at,
        end_at=end_at,
    )
    params: dict = {"page": page, "page_size": page_size}
    if brand_key or keyword or platform_codes:
        params = {
            "page": page,
            "page_size": page_size,
            "brand_key": brand_key or "",
            "keyword": keyword or "",
            "platform_codes": sorted(platform_codes or []),
        }
    data = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="provider_brand_rankings",
        params=params,
        builder=lambda: provider_brand_service._build_provider_brand_rankings_from_scope(
            db,
            project_id,
            scope,
            platform_codes=platform_codes,
            brand_key=brand_key,
            keyword=keyword,
            page=page,
            page_size=page_size,
            request_start_at=start_at,
            request_end_at=end_at,
        ),
    )
    return success(data)


@router.get(
    "/projects/{project_id}/provider-brand-rankings/trends",
    summary="Provider 原始排名诊断接口（按 Run 聚合）",
)
def get_provider_brand_ranking_trends(
    project_id: int = Path(..., ge=1),
    brand_key: str = Query(..., description="标准化品牌键；目标品牌或未配置 provider brand"),
    run_id: int | None = Query(
        None,
        ge=1,
        description="按该 run 的 prompt_set_version 锚定趋势；缺省取最新模力指数运行",
    ),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    scope = resolve_history_scope(
        db,
        project_id,
        start_at=start_at,
        end_at=end_at,
        anchor_run_id=run_id,
        required_collection_source="molizhishu",
    )
    data = provider_brand_service.get_provider_brand_ranking_trends(
        db,
        project_id,
        brand_key=brand_key,
        run_id=scope.anchor_run_id,
        run_ids=tuple(scope.run_ids),
        platform_codes=platform_codes,
        start_at=None,
        end_at=None,
    )
    data["data_scope"] = scope_payload(scope)
    return success(data)
