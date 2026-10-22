"""骨架分析人工触发 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.core.timezone import now_store
from app.geo_generate.schemas.articles import (
    SkeletonAnalysisRunResponse,
    SkeletonWeekConfigPushResponse,
)
from app.geo_generate.services.skeleton.pipeline import trigger_manual_skeleton_run
from app.geo_generate.services.skeleton.week_push import (
    build_push_record_summary,
    push_week_config_manually,
)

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


@router.post(
    "/projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push",
    summary="手动触发骨架分析结果推送中台（按 run 强制重推，同步返回结果）",
)
def push_skeleton_week_config(
    project_id: int = Path(..., ge=1),
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    record = push_week_config_manually(
        db, run_id=run_id, project_id=project_id, now=now_store()
    )
    payload = SkeletonWeekConfigPushResponse(**build_push_record_summary(record))
    return success(payload.model_dump(mode="json"))
