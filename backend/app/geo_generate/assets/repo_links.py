"""链接仓储：品牌知识库「链接」标签页中的外部链接。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.assets.models import KbLink


# 按 ID 查询未删除的链接
def get_by_id(db: Session, link_id: int) -> KbLink | None:
    return db.execute(
        select(KbLink).where(
            KbLink.id == link_id,
            KbLink.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 写操作前锁定链接行
def get_by_id_for_update(db: Session, link_id: int) -> KbLink | None:
    return db.execute(
        select(KbLink)
        .where(
            KbLink.id == link_id,
            KbLink.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()


# 分页查询品牌下的链接列表
def list_links(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    page: int,
    page_size: int,
) -> tuple[list[KbLink], int]:
    conditions = [
        KbLink.project_id == project_id,
        KbLink.brand_id == brand_id,
        KbLink.is_deleted.is_(False),
    ]
    total = db.execute(
        select(func.count()).select_from(KbLink).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(KbLink)
            .where(*conditions)
            .order_by(KbLink.updated_at.desc(), KbLink.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 文章生成：目标品牌下全部未软删链接（按 id 升序）
def list_generation_links(
    db: Session, *, project_id: int, brand_id: int
) -> list[KbLink]:
    return list(
        db.execute(
            select(KbLink)
            .where(
                KbLink.project_id == project_id,
                KbLink.brand_id == brand_id,
                KbLink.is_deleted.is_(False),
            )
            .order_by(KbLink.id.asc())
        )
        .scalars()
        .all()
    )


# 创建链接记录
def create_link(db: Session, **fields) -> KbLink:
    row = KbLink(**fields)
    db.add(row)
    db.flush()
    return row


# 软删除链接
def soft_delete_link(db: Session, link: KbLink) -> KbLink:
    link.is_deleted = True
    link.deleted_at = now_store()
    db.add(link)
    db.flush()
    return link
