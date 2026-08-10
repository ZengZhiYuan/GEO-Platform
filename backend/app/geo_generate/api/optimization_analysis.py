"""优化分析人工重跑 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.articles import OptimizationAnalysisRunResponse
from app.geo_generate.services.optimization_analysis import trigger_manual_run

router = APIRouter()


@router.post(
    "/projects/{project_id}/optimization-analysis-runs",
    summary="人工触发优化分析（异步）",
)
def create_optimization_analysis_run(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    analysis = trigger_manual_run(db, project_id=project_id)
    payload = OptimizationAnalysisRunResponse(
        id=analysis.id,
        status=analysis.status,
        period_start=analysis.period_start,
        period_end=analysis.period_end,
    )
    return success(payload.model_dump(mode="json"))
