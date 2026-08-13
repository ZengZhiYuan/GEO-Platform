"""目标品牌知识项仓储。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_generate.knowledge.models import BrandKbItem


# 按 ID 查询未删除的知识项
def get_by_id(db: Session, kb_item_id: int) -> BrandKbItem | None:
    return db.execute(
        select(BrandKbItem).where(
            BrandKbItem.id == kb_item_id,
            BrandKbItem.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 按项目/品牌/知识键查询知识项，用于模板去重与定位
def get_by_key(
    db: Session, project_id: int, brand_id: int, kb_key: str
) -> BrandKbItem | None:
    return db.execute(
        select(BrandKbItem).where(
            BrandKbItem.project_id == project_id,
            BrandKbItem.brand_id == brand_id,
            BrandKbItem.kb_key == kb_key,
            BrandKbItem.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 列出品牌下全部知识项：模板固定条目数量有限，不分页
def list_items(
    db: Session, *, project_id: int, brand_id: int
) -> list[BrandKbItem]:
    return list(
        db.execute(
            select(BrandKbItem)
            .where(
                BrandKbItem.project_id == project_id,
                BrandKbItem.brand_id == brand_id,
                BrandKbItem.is_deleted.is_(False),
            )
            .order_by(BrandKbItem.id.asc())
        )
        .scalars()
        .all()
    )


# 创建知识项
def create_item(db: Session, **fields) -> BrandKbItem:
    row = BrandKbItem(**fields)
    db.add(row)
    db.flush()
    return row


# 知识项可更新字段白名单：仅允许页面可编辑字段，防止误写归属 / 删除标记
_UPDATABLE_FIELDS = frozenset({"status", "update_mode", "current_revision_id"})


# 更新知识项的指定字段（如 status、current_revision_id、update_mode）
def update_item_fields(db: Session, item: BrandKbItem, **fields) -> BrandKbItem:
    unknown = set(fields) - _UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"update_item_fields 不支持的字段: {sorted(unknown)}")
    for key, value in fields.items():
        setattr(item, key, value)
    db.add(item)
    db.flush()
    return item
