"""目标品牌素材仓储。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.materials.models import BrandMaterial


# 按 ID 查询未删除的素材
def get_by_id(db: Session, material_id: int) -> BrandMaterial | None:
    return db.execute(
        select(BrandMaterial).where(
            BrandMaterial.id == material_id,
            BrandMaterial.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 按 ID 查询素材（含软删除），供删除幂等受理
def get_by_id_including_deleted(
    db: Session, material_id: int, *, for_update: bool = False
) -> BrandMaterial | None:
    stmt = select(BrandMaterial).where(BrandMaterial.id == material_id)
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


# 批量按 ID 查询当前项目目标品牌下未删除素材（单次 SQL）
def list_by_ids_for_brand(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    material_ids: list[int],
) -> list[BrandMaterial]:
    if not material_ids:
        return []
    return list(
        db.execute(
            select(BrandMaterial).where(
                BrandMaterial.project_id == project_id,
                BrandMaterial.brand_id == brand_id,
                BrandMaterial.id.in_(material_ids),
                BrandMaterial.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


# 写操作前锁定素材行
def get_by_id_for_update(db: Session, material_id: int) -> BrandMaterial | None:
    return db.execute(
        select(BrandMaterial)
        .where(
            BrandMaterial.id == material_id,
            BrandMaterial.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()


# 按状态查询当前项目目标品牌下未删除素材（按 id 升序，供 used/ready 重算）
def list_by_status_for_brand(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    status: str,
    for_update: bool = False,
) -> list[BrandMaterial]:
    stmt = (
        select(BrandMaterial)
        .where(
            BrandMaterial.project_id == project_id,
            BrandMaterial.brand_id == brand_id,
            BrandMaterial.status == status,
            BrandMaterial.is_deleted.is_(False),
        )
        .order_by(BrandMaterial.id)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return list(db.execute(stmt).scalars().all())


# 同品牌其余 ready 素材（用于删除后重建 input_hash）
def list_ready_materials_excluding(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    exclude_id: int,
) -> list[BrandMaterial]:
    return list(
        db.execute(
            select(BrandMaterial).where(
                BrandMaterial.project_id == project_id,
                BrandMaterial.brand_id == brand_id,
                BrandMaterial.status == "ready",
                BrandMaterial.id != exclude_id,
                BrandMaterial.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


# 分页查询品牌下的素材列表，支持按名称与状态筛选
def list_materials(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    page: int,
    page_size: int,
    keyword: str | None = None,
    status: str | None = None,
) -> tuple[list[BrandMaterial], int]:
    conditions = [
        BrandMaterial.project_id == project_id,
        BrandMaterial.brand_id == brand_id,
        BrandMaterial.is_deleted.is_(False),
    ]
    if keyword and (q := keyword.strip()):
        conditions.append(BrandMaterial.name.ilike(f"%{q}%"))
    if status:
        conditions.append(BrandMaterial.status == status)
    total = db.execute(
        select(func.count()).select_from(BrandMaterial).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(BrandMaterial)
            .where(*conditions)
            .order_by(BrandMaterial.updated_at.desc(), BrandMaterial.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 文章生成：目标品牌下 ready/used 且已有解析正文的素材（按 id 升序）
def list_generation_materials(
    db: Session, *, project_id: int, brand_id: int
) -> list[BrandMaterial]:
    return list(
        db.execute(
            select(BrandMaterial)
            .where(
                BrandMaterial.project_id == project_id,
                BrandMaterial.brand_id == brand_id,
                BrandMaterial.status.in_(("ready", "used")),
                BrandMaterial.parsed_content.is_not(None),
                BrandMaterial.is_deleted.is_(False),
            )
            .order_by(BrandMaterial.id.asc())
        )
        .scalars()
        .all()
    )


# 创建素材记录
def create_material(db: Session, **fields) -> BrandMaterial:
    row = BrandMaterial(**fields)
    db.add(row)
    db.flush()
    return row


# 软删除素材：仅置删除标记，不改 status（deleting/deleted 由后续 service 维护）
def soft_delete_material(db: Session, material: BrandMaterial) -> BrandMaterial:
    material.is_deleted = True
    material.deleted_at = now_store()
    db.add(material)
    db.flush()
    return material
