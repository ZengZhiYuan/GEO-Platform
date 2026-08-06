"""统一处理任务查询与非终态查重 helper。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import BrandKbTask
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access


def list_tasks(
    db: Session,
    *,
    project_id: int,
    brand_id: int | None = None,
    task_type: str | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[BrandKbTask], int]:
    ensure_project_tenant_access(db, project_id)
    return kb_task_repo.list_tasks(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        status=status,
        page=page,
        page_size=page_size,
    )


def get_task(db: Session, *, project_id: int, task_id: int) -> BrandKbTask:
    ensure_project_tenant_access(db, project_id)
    task = kb_task_repo.get_by_project_and_id(
        db, project_id=project_id, task_id=task_id
    )
    if task is None:
        raise BusinessException(message="任务不存在", code=40400)
    return task


def find_non_terminal_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    task_type: str,
    trigger_type: str,
    input_hash: str,
) -> BrandKbTask | None:
    """SPEC §12.3：命中则返回已有任务，不抛冲突码。"""
    ensure_project_tenant_access(db, project_id)
    return kb_task_repo.find_non_terminal_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
    )
