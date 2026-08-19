"""骨架分析人工触发 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.schemas.articles import SkeletonAnalysisRunResponse
from app.geo_generate.schemas.skeleton import (
    SkeletonAnalysisDimension,
    SkeletonResultDetail,
    SkeletonResultStatus,
    SkeletonResultSummary,
    SkeletonRunStatus,
    SkeletonRunSummary,
)
from app.geo_generate.services.skeleton import query as skeleton_query
from app.geo_generate.services.skeleton.pipeline import trigger_manual_skeleton_run

router = APIRouter()


@router.post(
    "/projects/{project_id}/skeleton-analysis-runs",
    summary="人工触发骨架分析（同步初始化，分类与组合异步执行）",
)
def create_skeleton_analysis_run(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    run = trigger_manual_skeleton_run(db, project_id=project_id)
    payload = SkeletonAnalysisRunResponse(
        id=run.id,
        status=run.status,
        window_start=run.window_start,
        window_end=run.window_end,
        source_count=int(run.source_count),
        url_total=int(run.url_total),
        combo_total=int(run.combo_total),
        combo_succeeded=int(run.combo_succeeded),
        combo_skipped=int(run.combo_skipped),
        combo_failed=int(run.combo_failed),
        initialization_elapsed_ms=int(
            getattr(run, "initialization_elapsed_ms", 0) or 0
        ),
        error_message=run.error_summary,
    )
    return success(payload.model_dump(mode="json"))


@router.get(
    "/projects/{project_id}/skeleton-analysis-runs",
    summary="骨架分析运行历史",
)
def list_skeleton_analysis_runs(
    project_id: int = Path(..., ge=1),
    status: SkeletonRunStatus | None = Query(
        None, pattern="^(pending|running|succeeded|partial_success|failed)$"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = skeleton_query.list_runs(
        db, project_id=project_id, status=status, page=page, page_size=page_size
    )
    items = [SkeletonRunSummary.model_validate(row).model_dump(mode="json") for row in rows]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.get(
    "/projects/{project_id}/skeleton-analysis-runs/{run_id}",
    summary="骨架分析运行详情",
)
def get_skeleton_analysis_run(
    project_id: int = Path(..., ge=1),
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    return success(skeleton_query.get_run_detail(db, project_id=project_id, run_id=run_id))


@router.get(
    "/projects/{project_id}/skeleton-analysis-runs/{run_id}/results",
    summary="骨架分析结果列表",
)
def list_skeleton_results(
    project_id: int = Path(..., ge=1),
    run_id: int = Path(..., ge=1),
    analysis_dimension: SkeletonAnalysisDimension | None = Query(
        None,
        pattern="^(source_type|cross_source_type|source_champion|global_champion)$",
    ),
    status: SkeletonResultStatus | None = Query(
        None, pattern="^(pending|running|failed|skipped|succeeded)$"
    ),
    normalized_domain: str | None = Query(None),
    article_type_code: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = skeleton_query.list_results(
        db,
        project_id=project_id,
        run_id=run_id,
        analysis_dimension=analysis_dimension,
        status=status,
        normalized_domain=normalized_domain,
        article_type_code=article_type_code,
        page=page,
        page_size=page_size,
    )
    items = [SkeletonResultSummary.model_validate(row).model_dump(mode="json") for row in rows]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.get(
    "/projects/{project_id}/skeleton-analysis-runs/{run_id}/results/{task_id}",
    summary="骨架分析结果详情",
)
def get_skeleton_result(
    project_id: int = Path(..., ge=1),
    run_id: int = Path(..., ge=1),
    task_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    payload = skeleton_query.get_result_detail(
        db, project_id=project_id, run_id=run_id, task_id=task_id
    )
    return success(SkeletonResultDetail.model_validate(payload).model_dump(mode="json"))
