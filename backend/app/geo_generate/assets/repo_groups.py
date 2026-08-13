"""图片分组仓储。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.assets.models import (
    KbImage,
    KbImageGroup,
)


# 按 ID 查询未删除的图片分组
def get_by_id(db: Session, group_id: int) -> KbImageGroup | None:
    return db.execute(
        select(KbImageGroup).where(
            KbImageGroup.id == group_id,
            KbImageGroup.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 写操作前锁定分组行
def get_by_id_for_update(db: Session, group_id: int) -> KbImageGroup | None:
    return db.execute(
        select(KbImageGroup)
        .where(
            KbImageGroup.id == group_id,
            KbImageGroup.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()


# 统计分组下未删除图片数（删除占用校验）
def count_images_in_group(db: Session, *, group_id: int) -> int:
    return db.execute(
        select(func.count())
        .select_from(KbImage)
        .where(
            KbImage.group_id == group_id,
            KbImage.is_deleted.is_(False),
        )
    ).scalar_one()


# 列出项目下全部图片分组，按排序值与 id 升序
def list_groups(db: Session, *, project_id: int) -> list[KbImageGroup]:
    return list(
        db.execute(
            select(KbImageGroup)
            .where(
                KbImageGroup.project_id == project_id,
                KbImageGroup.is_deleted.is_(False),
            )
            .order_by(KbImageGroup.sort_order.asc(), KbImageGroup.id.asc())
        )
        .scalars()
        .all()
    )


# 按项目与名称查找分组，用于创建前去重校验
def find_by_name(db: Session, project_id: int, name: str) -> KbImageGroup | None:
    return db.execute(
        select(KbImageGroup).where(
            KbImageGroup.project_id == project_id,
            KbImageGroup.name == name,
            KbImageGroup.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 创建图片分组
def create_group(db: Session, **fields) -> KbImageGroup:
    row = KbImageGroup(**fields)
    db.add(row)
    db.flush()
    return row


# 软删除图片分组
def soft_delete_group(db: Session, group: KbImageGroup) -> KbImageGroup:
    group.is_deleted = True
    group.deleted_at = now_store()
    db.add(group)
    db.flush()
    return group
