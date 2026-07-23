"""模力指数第三方品牌排名页面级 API。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.services import provider_brand_analysis as provider_brand_service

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
    data = provider_brand_service.get_provider_brand_rankings(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        brand_key=brand_key,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    return success(data)


@router.get(
    "/projects/{project_id}/provider-brand-rankings/trends",
    summary="Provider 原始排名诊断接口（按 Run 聚合）",
)
def get_provider_brand_ranking_trends(
    project_id: int = Path(..., ge=1),
    brand_key: str = Query(..., description="标准化品牌键；目标品牌或未配置 provider brand"),
    run_id: int | None = Query(None, ge=1, description="按该 run 的 prompt_set_version 锚定趋势；缺省取最新模力指数运行"),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    data = provider_brand_service.get_provider_brand_ranking_trends(
        db,
        project_id,
        brand_key=brand_key,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    return success(data)
