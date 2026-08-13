"""统一处理任务仓储：目标品牌知识重构、目标/竞品向量化。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_generate.tasks.models import BrandKbTask


# 按 ID 查询未删除的任务；AI 归纳终态写入前可选 FOR UPDATE。
def get_by_id(
    db: Session, task_id: int, *, for_update: bool = False
) -> BrandKbTask | None:
    stmt = select(BrandKbTask).where(
        BrandKbTask.id == task_id,
        BrandKbTask.is_deleted.is_(False),
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


# 按项目 + ID 查询未删除任务（详情作用域）
def get_by_project_and_id(
    db: Session, *, project_id: int, task_id: int
) -> BrandKbTask | None:
    return db.execute(
        select(BrandKbTask).where(
            BrandKbTask.project_id == project_id,
            BrandKbTask.id == task_id,
            BrandKbTask.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 分页查询项目下的任务列表；brand_id 为空时不按品牌过滤
def list_tasks(
    db: Session,
    *,
    project_id: int,
    brand_id: int | None = None,
    page: int,
    page_size: int,
    task_type: str | None = None,
    status: str | None = None,
) -> tuple[list[BrandKbTask], int]:
    conditions = [
        BrandKbTask.project_id == project_id,
        BrandKbTask.is_deleted.is_(False),
    ]
    if brand_id is not None:
        conditions.append(BrandKbTask.brand_id == brand_id)
    if task_type:
        conditions.append(BrandKbTask.task_type == task_type)
    if status:
        conditions.append(BrandKbTask.status == status)
    total = db.execute(
        select(func.count()).select_from(BrandKbTask).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(BrandKbTask)
            .where(*conditions)
            .order_by(BrandKbTask.updated_at.desc(), BrandKbTask.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 创建任务
def create_task(db: Session, **fields) -> BrandKbTask:
    row = BrandKbTask(**fields)
    db.add(row)
    db.flush()
    return row


# 查找同品牌同类进行中的任务。第一版无执行态唯一约束，可能多条；
# 用 first() 返回其中一条，避免 MultipleResultsFound。
def find_running_task(
    db: Session, project_id: int, brand_id: int, task_type: str
) -> BrandKbTask | None:
    return (
        db.execute(
            select(BrandKbTask).where(
                BrandKbTask.project_id == project_id,
                BrandKbTask.brand_id == brand_id,
                BrandKbTask.task_type == task_type,
                BrandKbTask.status.in_(("rebuilding", "vectorizing")),
                BrandKbTask.is_deleted.is_(False),
            )
        )
        .scalars()
        .first()
    )


# SPEC §12.3：五维非终态查重（含 pending）。
def find_non_terminal_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    task_type: str,
    trigger_type: str,
    input_hash: str,
) -> BrandKbTask | None:
    return (
        db.execute(
            select(BrandKbTask).where(
                BrandKbTask.project_id == project_id,
                BrandKbTask.brand_id == brand_id,
                BrandKbTask.task_type == task_type,
                BrandKbTask.trigger_type == trigger_type,
                BrandKbTask.input_hash == input_hash,
                BrandKbTask.status.in_(("pending", "rebuilding", "vectorizing")),
                BrandKbTask.is_deleted.is_(False),
            )
        )
        .scalars()
        .first()
    )


# 按五维查找任务（含终态）；AI 归纳认领时可选 FOR UPDATE。
def find_task_by_input_hash(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    task_type: str,
    trigger_type: str,
    input_hash: str,
    for_update: bool = False,
) -> BrandKbTask | None:
    """同五维多行时取 id 最大（最新）任务，避免无序 .first() 摸到历史终态。"""
    stmt = (
        select(BrandKbTask)
        .where(
            BrandKbTask.project_id == project_id,
            BrandKbTask.brand_id == brand_id,
            BrandKbTask.task_type == task_type,
            BrandKbTask.trigger_type == trigger_type,
            BrandKbTask.input_hash == input_hash,
            BrandKbTask.is_deleted.is_(False),
        )
        .order_by(BrandKbTask.id.desc())
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalars().first()


# 按品牌批量取最新任务状态，一次 SQL 防 N+1。
# 「最新」：同一品牌按任务 id DESC（max id）；无任务不在返回 dict 中。
def latest_task_status_by_brand(
    db: Session, *, project_id: int, brand_ids: list[int], task_type: str
) -> dict[int, str]:
    if not brand_ids:
        return {}
    latest = (
        select(
            BrandKbTask.brand_id.label("brand_id"),
            func.max(BrandKbTask.id).label("max_id"),
        )
        .where(
            BrandKbTask.project_id == project_id,
            BrandKbTask.brand_id.in_(brand_ids),
            BrandKbTask.task_type == task_type,
            BrandKbTask.is_deleted.is_(False),
        )
        .group_by(BrandKbTask.brand_id)
        .subquery()
    )
    rows = db.execute(
        select(BrandKbTask.brand_id, BrandKbTask.status).join(
            latest, BrandKbTask.id == latest.c.max_id
        )
    ).all()
    return {int(brand_id): str(status) for brand_id, status in rows}
