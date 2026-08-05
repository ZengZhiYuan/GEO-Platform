"""统一处理任务查询 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.schemas.common import KbTaskStatus, KbTaskType
from app.geo_generate.schemas.tasks import KbTaskDetail, KbTaskListItem
from app.geo_generate.services import kb_tasks as kb_task_service

router = APIRouter()


@router.get("/projects/{project_id}/kb-tasks", summary="查询统一处理任务列表")
def list_kb_tasks(
    project_id: int = Path(..., ge=1),
    brand_id: int | None = Query(None, ge=1),
    task_type: KbTaskType | None = Query(None),
    status: KbTaskStatus | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = kb_task_service.list_tasks(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type.value if task_type else None,
        status=status.value if status else None,
        page=page,
        page_size=page_size,
    )
    items = [KbTaskListItem.model_validate(row).model_dump(mode="json") for row in rows]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.get(
    "/projects/{project_id}/kb-tasks/{task_id}",
    summary="查询统一处理任务详情",
)
def get_kb_task(
    project_id: int = Path(..., ge=1),
    task_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = kb_task_service.get_task(db, project_id=project_id, task_id=task_id)
    return success(KbTaskDetail.model_validate(row).model_dump(mode="json"))
