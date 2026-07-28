"""分析范围筛选项 API（数据大盘 / 对话 / 信源共用）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.services import prompt_taxonomy_filter as taxonomy_service
from app.geo_monitoring.services.prompt_taxonomy_filter import normalize_id_list

router = APIRouter()


@router.get(
    "/projects/{project_id}/analysis-filter-options",
    summary="按分析意图/核心词查询可选核心词与监测问题",
)
def list_analysis_filter_options(
    project_id: int = Path(..., ge=1),
    prompt_type: str | None = Query(
        None,
        max_length=50,
        description="分析意图（Prompt 类型字典 code）；与 core_keyword_ids 可组合",
    ),
    core_keyword_ids: list[int] | None = Query(
        None, description="核心词 ID，可重复 query"
    ),
    db: Session = Depends(get_db),
) -> dict:
    data = taxonomy_service.list_analysis_filter_options(
        db,
        project_id,
        prompt_type=prompt_type,
        core_keyword_ids=normalize_id_list(core_keyword_ids),
    )
    return success(data)
