"""竞品信息仓储。"""

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.competitors.models import CompetitorKb
from app.geo_monitoring.models import Brand

_GENERATION_COMPETITOR_TYPES = ("competitor", "kb_competitor")


# 按 ID 查询未删除的竞品信息
def get_by_id(db: Session, competitor_kb_id: int) -> CompetitorKb | None:
    return db.execute(
        select(CompetitorKb).where(
            CompetitorKb.id == competitor_kb_id,
            CompetitorKb.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 按品牌 ID 查询竞品信息，一条竞品品牌唯一对应一条记录
def get_by_brand_id(db: Session, brand_id: int) -> CompetitorKb | None:
    return db.execute(
        select(CompetitorKb).where(
            CompetitorKb.brand_id == brand_id,
            CompetitorKb.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 写操作前按 ID 锁定未删除竞品信息行
def get_by_id_for_update(db: Session, competitor_kb_id: int) -> CompetitorKb | None:
    return db.execute(
        select(CompetitorKb)
        .where(
            CompetitorKb.id == competitor_kb_id,
            CompetitorKb.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()


# 写操作前按品牌 ID 锁定未删除竞品信息行（编辑/删除串行锁）
def get_by_brand_id_for_update(db: Session, brand_id: int) -> CompetitorKb | None:
    return db.execute(
        select(CompetitorKb)
        .where(
            CompetitorKb.brand_id == brand_id,
            CompetitorKb.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()


# 按品牌 ID 查询竞品信息（含软删行，用于复活复用）
def get_by_brand_id_including_deleted(
    db: Session, brand_id: int
) -> CompetitorKb | None:
    return db.execute(
        select(CompetitorKb).where(CompetitorKb.brand_id == brand_id)
    ).scalar_one_or_none()


# 分页查询项目下的竞品列表；keyword 同时匹配品牌名称（join Brand）与本表 url
def list_competitors(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
    keyword: str | None = None,
) -> tuple[list[CompetitorKb], int]:
    conditions = [
        CompetitorKb.project_id == project_id,
        CompetitorKb.is_deleted.is_(False),
        Brand.is_deleted.is_(False),
    ]
    stmt = select(CompetitorKb).join(Brand, Brand.id == CompetitorKb.brand_id).where(
        *conditions
    )
    if keyword and (q := keyword.strip()):
        stmt = stmt.where(or_(Brand.brand_name.ilike(f"%{q}%"), CompetitorKb.url.ilike(f"%{q}%")))
    total = db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ).scalar_one()
    items = list(
        db.execute(
            stmt.order_by(CompetitorKb.updated_at.desc(), CompetitorKb.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 文章生成：active 且未软删的竞品品牌 + 其未软删 CompetitorKb（按 Brand.id 升序）
def list_generation_competitors(
    db: Session, *, project_id: int
) -> list[tuple[Brand, CompetitorKb | None]]:
    rows = db.execute(
        select(Brand, CompetitorKb)
        .outerjoin(
            CompetitorKb,
            (CompetitorKb.brand_id == Brand.id)
            & (CompetitorKb.is_deleted.is_(False)),
        )
        .where(
            Brand.project_id == project_id,
            Brand.brand_type.in_(_GENERATION_COMPETITOR_TYPES),
            Brand.status == "active",
            Brand.is_deleted.is_(False),
        )
        .order_by(Brand.id.asc())
    ).all()
    return [(brand, kb) for brand, kb in rows]


# 创建竞品信息记录
def create_competitor_kb(db: Session, **fields) -> CompetitorKb:
    row = CompetitorKb(**fields)
    db.add(row)
    db.flush()
    return row


# 软删除竞品信息
def soft_delete_competitor_kb(db: Session, competitor_kb: CompetitorKb) -> CompetitorKb:
    competitor_kb.is_deleted = True
    competitor_kb.deleted_at = now_store()
    db.add(competitor_kb)
    db.flush()
    return competitor_kb
