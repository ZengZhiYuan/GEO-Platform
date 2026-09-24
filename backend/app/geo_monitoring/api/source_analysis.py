"""信源引用分析页面级 API。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.services import source_analysis as source_analysis_service
from app.geo_monitoring.services.analysis_scope import (
    resolve_metric_scope,
)
from app.geo_monitoring.services.analytics_cache import cache_aside_get_or_build
from app.geo_monitoring.services.exports import csv_file_response
from app.geo_monitoring.services.observation_readers import resolve_reader_scope
from app.geo_monitoring.services.prompt_taxonomy_filter import (
    normalize_id_list,
    normalize_string_list,
    taxonomy_cache_params,
)

router = APIRouter()


def _metric_period_run_ids(scope) -> tuple[int, ...] | None:
    """daily_latest / latest_run 传 run_ids；single_run 保持 None 走单 Run 路径。"""
    if scope.mode == "single_run":
        return None
    return tuple(scope.run_ids)


def _use_answer_time_filter(scope) -> bool:
    return scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )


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
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    metric: str = Query("links", pattern="^(links|rate)$", description="矩阵展示口径：links 或 rate"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    prompt_ids = normalize_id_list(prompt_ids)
    project, scope, _data_scope = resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
    )
    params: dict = {"metric": metric, "page": page, "page_size": page_size}
    if source_type or keyword or platform_codes or prompt_ids is not None:
        params = {
            "metric": metric,
            "page": page,
            "page_size": page_size,
            "source_type": source_type or "",
            "keyword": keyword or "",
            "platform_codes": sorted(platform_codes or []),
            **taxonomy_cache_params(prompt_ids=prompt_ids),
        }
    data = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="source_analysis",
        params=params,
        builder=lambda: source_analysis_service._build_source_analysis_from_scope(
            db,
            project_id,
            scope,
            platform_codes=platform_codes,
            source_type=source_type,
            keyword=keyword,
            prompt_ids=prompt_ids,
            metric=metric,
            page=page,
            page_size=page_size,
            request_start_at=start_at,
            request_end_at=end_at,
        ),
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
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    metric: str = Query("links", pattern="^(links|rate)$"),
    db: Session = Depends(get_db),
):
    prompt_ids = normalize_id_list(prompt_ids)
    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
    )
    use_answer_time = _use_answer_time_filter(scope)
    headers, rows = source_analysis_service.export_source_analysis_rows(
        db,
        project_id,
        run_id=scope.anchor_run_id,
        run_ids=_metric_period_run_ids(scope),
        platform_codes=platform_codes,
        start_at=start_at if use_answer_time else None,
        end_at=end_at if use_answer_time else None,
        source_type=source_type,
        keyword=keyword,
        prompt_ids=prompt_ids,
        metric=metric,
    )
    # 文件流不加 JSON data_scope envelope；口径与主接口相同 scope。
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
    # 显式 run_id → Observation.collected_at 分桶；未传 → ObservationScope 业务日分桶。
    use_run_business_dates = run_id is None
    data = source_analysis_service.get_source_type_trends(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        source_type=source_type,
        use_run_business_dates=use_run_business_dates,
    )
    return success(data)


@router.get(
    "/projects/{project_id}/source-analysis/media-trends",
    summary="信源媒体分布趋势（按天占比）",
)
def get_source_media_trends(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(
        None, ge=1, description="指定运行 ID，默认取最近已分析或已终态 run"
    ),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    source_names: list[str] | None = Query(
        None,
        description=(
            "信源媒体名称，可重复 query；精确匹配展示名（规范站点名 → site_name → 域名），"
            "只收窄输出序列，不改变分母"
        ),
    ),
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    top_n: int = Query(
        10, ge=1, le=100, description="每天返回引用次数前 N 的信源媒体"
    ),
    date_granularity: str = Query(
        "day", pattern="^(day)$", description="日期粒度，当前仅支持 day"
    ),
    db: Session = Depends(get_db),
) -> dict:
    # date_granularity 仅 day 一种合法值，入参保留作前向兼容占位；出参不回声该字段。
    # 显式 run_id → Observation.collected_at 分桶；未传 → Run 业务日分桶。
    prompt_ids = normalize_id_list(prompt_ids)
    source_names = normalize_string_list(source_names)
    data = source_analysis_service.get_source_media_trends(
        db,
        project_id,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        source_names=source_names,
        top_n=top_n,
    )
    return success(data)


@router.get(
    "/projects/{project_id}/source-analysis/source-urls",
    summary="期间信源域名 URL 明细（跨 selected Runs）",
)
def get_project_source_urls(
    project_id: int = Path(..., ge=1),
    domain: str = Query(..., min_length=1, max_length=255, description="信源域名，规范化后精确匹配"),
    run_id: int | None = Query(None, ge=1),
    platform_codes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    prompt_ids = normalize_id_list(prompt_ids)
    data = source_analysis_service.get_project_source_urls(
        db,
        project_id,
        domain=domain,
        run_id=run_id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        page=page,
        page_size=page_size,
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
