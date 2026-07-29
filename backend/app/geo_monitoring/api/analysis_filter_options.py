"""分析范围筛选项 API（数据大盘 / 对话 / 信源共用）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import ResponseModel, success
from app.geo_monitoring.schemas import AnalysisFilterOptionsOut
from app.geo_monitoring.services import prompt_taxonomy_filter as taxonomy_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/analysis-filter-options",
    summary="返回项目意图→核心词→监测问题整树（前端本地联动）",
    response_model=ResponseModel[AnalysisFilterOptionsOut],
)
def list_analysis_filter_options(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = taxonomy_service.list_analysis_filter_options(db, project_id)
    return success(data)
