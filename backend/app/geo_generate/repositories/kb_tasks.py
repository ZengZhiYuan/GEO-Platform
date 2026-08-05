"""统一处理任务仓储：目标品牌知识重构、目标/竞品向量化。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_generate.models import BrandKbTask


# 按 ID 查询未删除的任务
def get_by_id(db: Session, task_id: int) -> BrandKbTask | None:
    return db.execute(
        select(BrandKbTask).where(
            BrandKbTask.id == task_id,
            BrandKbTask.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 分页查询品牌下的任务列表，支持按类型与状态筛选
def list_tasks(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    page: int,
    page_size: int,
    task_type: str | None = None,
    status: str | None = None,
) -> tuple[list[BrandKbTask], int]:
    conditions = [
        BrandKbTask.project_id == project_id,
        BrandKbTask.brand_id == brand_id,
        BrandKbTask.is_deleted.is_(False),
    ]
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
            .order_by(BrandKbTask.created_at.desc(), BrandKbTask.id.desc())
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


# 查找同品牌同类进行中的任务；依赖执行态部分唯一索引（设计书 §6.4.10）保证
# 正常情况下最多一条，用 first() 而非 scalar_one 以容忍异常数据，避免抛出
# MultipleResultsFound。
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
