"""知识版本仓储。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_generate.knowledge.models import BrandKbRevision


# 按 ID 查询未删除的知识版本
def get_by_id(db: Session, revision_id: int) -> BrandKbRevision | None:
    return db.execute(
        select(BrandKbRevision).where(
            BrandKbRevision.id == revision_id,
            BrandKbRevision.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 批量按 ID 查询未删除版本，返回 id -> revision 映射，避免列表 N+1
def get_many_by_ids(
    db: Session, revision_ids: list[int]
) -> dict[int, BrandKbRevision]:
    if not revision_ids:
        return {}
    rows = list(
        db.execute(
            select(BrandKbRevision).where(
                BrandKbRevision.id.in_(revision_ids),
                BrandKbRevision.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {row.id: row for row in rows}


# 按知识项列出历史版本，按创建时间升序
def list_by_item(db: Session, kb_item_id: int) -> list[BrandKbRevision]:
    return list(
        db.execute(
            select(BrandKbRevision)
            .where(
                BrandKbRevision.kb_item_id == kb_item_id,
                BrandKbRevision.is_deleted.is_(False),
            )
            .order_by(BrandKbRevision.created_at.asc(), BrandKbRevision.id.asc())
        )
        .scalars()
        .all()
    )


# 创建知识版本
def create_revision(db: Session, **fields) -> BrandKbRevision:
    row = BrandKbRevision(**fields)
    db.add(row)
    db.flush()
    return row
