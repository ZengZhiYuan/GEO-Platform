"""监测项目仓储。"""

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.models.schedule import GeoSchedule

# 项目列表统一排序：展示序号降序（序号越大越靠前）；同序号保持改动前的
# 「最新项目在前」观感。序号从 1 开始，新建项目取最大值 +1，因此默认仍是最新在前。
PROJECT_LIST_ORDER_BY = (MonitorProject.sort_order.desc(), MonitorProject.id.desc())


# 按 ID 查询未删除的监测项目
def get_by_id(db: Session, project_id: int) -> MonitorProject | None:
    return db.execute(
        select(MonitorProject).where(
            MonitorProject.id == project_id,
            MonitorProject.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 分页查询监测项目，支持按名称与状态筛选
def list_projects(
    db: Session,
    *,
    page: int,
    page_size: int,
    project_name: str | None = None,
    status: str | None = None,
    tenant_id: int | None = None,
) -> tuple[list[MonitorProject], int]:
    conditions = [MonitorProject.is_deleted.is_(False)]
    if tenant_id is not None:
        conditions.append(MonitorProject.tenant_id == tenant_id)
    if project_name:
        conditions.append(MonitorProject.project_name.ilike(f"%{project_name.strip()}%"))
    if status:
        conditions.append(MonitorProject.status == status)
    total = db.execute(
        select(func.count()).select_from(MonitorProject).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(MonitorProject)
            .where(*conditions)
            .order_by(*PROJECT_LIST_ORDER_BY)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 查询全部未删除项目（供轻量切换器等全量列表使用），与分页列表同一排序
def list_all_projects(
    db: Session,
    *,
    tenant_id: int | None = None,
) -> list[MonitorProject]:
    conditions = [MonitorProject.is_deleted.is_(False)]
    if tenant_id is not None:
        conditions.append(MonitorProject.tenant_id == tenant_id)
    return list(
        db.execute(
            select(MonitorProject)
            .where(*conditions)
            .order_by(*PROJECT_LIST_ORDER_BY)
        )
        .scalars()
        .all()
    )


# 当前可见项目的最大展示序号；空表返回 None（调用方据此决定新建项目的序号）
def get_max_sort_order(db: Session, *, tenant_id: int | None = None) -> int | None:
    conditions = [MonitorProject.is_deleted.is_(False)]
    if tenant_id is not None:
        conditions.append(MonitorProject.tenant_id == tenant_id)
    return db.execute(
        select(func.max(MonitorProject.sort_order)).where(*conditions)
    ).scalar_one_or_none()


# 按 ID 批量查询可见项目（单次查询，供批量操作避免 N+1）
def list_visible_by_ids(
    db: Session,
    project_ids: list[int],
    *,
    tenant_id: int | None = None,
) -> list[MonitorProject]:
    if not project_ids:
        return []
    conditions = [
        MonitorProject.id.in_(project_ids),
        MonitorProject.is_deleted.is_(False),
    ]
    if tenant_id is not None:
        conditions.append(MonitorProject.tenant_id == tenant_id)
    return list(
        db.execute(select(MonitorProject).where(*conditions)).scalars().all()
    )


# 将监测项目实体加入当前会话
def add(db: Session, project: MonitorProject) -> None:
    db.add(project)


# 软删除项目下全部未删除运行（不提交事务）
def soft_delete_runs_by_project(
    db: Session, project_id: int, *, deleted_at: datetime
) -> int:
    result = db.execute(
        update(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
        )
        .values(is_deleted=True, deleted_at=deleted_at)
    )
    return int(result.rowcount or 0)


# 软删除项目下全部未删除调度并禁用（不提交事务）。
# Task 16（0054 后）：兼容列 project_id 已删除，只按通用 scope 谓词命中项目
# 调度；scope_id 仅项目作用域行使用，platform/global 行（scope_type 非
# project）不会误删。
def soft_delete_schedules_by_project(
    db: Session, project_id: int, *, deleted_at: datetime
) -> int:
    result = db.execute(
        update(GeoSchedule)
        .where(
            GeoSchedule.scope_id == project_id,
            GeoSchedule.scope_type == "project",
            GeoSchedule.is_deleted.is_(False),
        )
        .values(is_deleted=True, deleted_at=deleted_at, enabled=False)
    )
    return int(result.rowcount or 0)
