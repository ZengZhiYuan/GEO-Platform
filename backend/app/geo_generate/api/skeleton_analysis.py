"""骨架分析人工触发 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.articles import SkeletonAnalysisRunResponse
from app.geo_generate.services.skeleton_pipeline import trigger_manual_skeleton_run

router = APIRouter()


@router.post(
    "/projects/{project_id}/skeleton-analysis-runs",
    summary="人工触发骨架分析（异步）",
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
    )
    return success(payload.model_dump(mode="json"))
