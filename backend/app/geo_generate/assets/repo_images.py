"""图片仓储：统一保存目标品牌图片库与竞品图片。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.assets.models import KbImage


# 按 ID 查询未删除的图片
def get_by_id(db: Session, image_id: int) -> KbImage | None:
    return db.execute(
        select(KbImage).where(
            KbImage.id == image_id,
            KbImage.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 写操作前按 id 升序锁定图片行（批量删除：OSS 删除前持有行锁，稳定锁序）
def list_by_ids_for_update(db: Session, image_ids: list[int]) -> list[KbImage]:
    if not image_ids:
        return []
    return list(
        db.execute(
            select(KbImage)
            .where(
                KbImage.id.in_(image_ids),
                KbImage.is_deleted.is_(False),
            )
            .order_by(KbImage.id.asc())
            .with_for_update()
        )
        .scalars()
        .all()
    )


# 项目内未删除图片按 oss_id 查重
def find_by_oss_id(db: Session, *, project_id: int, oss_id: str) -> KbImage | None:
    return db.execute(
        select(KbImage).where(
            KbImage.project_id == project_id,
            KbImage.oss_id == oss_id,
            KbImage.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


# 分页查询品牌下的图片列表。group_id 传入具体 id 时按分组过滤；
# group_id=None（默认）表示不过滤分组，返回「全部」；
# group_id_is_null=True 时显式查询 group_id IS NULL 的无分组图片，
# 用于竞品图片读取与数据校验，避免「全部」与「无分组」在接口上无法区分。
def list_images(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    page: int,
    page_size: int,
    group_id: int | None = None,
    group_id_is_null: bool = False,
) -> tuple[list[KbImage], int]:
    conditions = [
        KbImage.project_id == project_id,
        KbImage.brand_id == brand_id,
        KbImage.is_deleted.is_(False),
    ]
    if group_id_is_null:
        conditions.append(KbImage.group_id.is_(None))
    elif group_id is not None:
        conditions.append(KbImage.group_id == group_id)
    total = db.execute(
        select(func.count()).select_from(KbImage).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(KbImage)
            .where(*conditions)
            .order_by(KbImage.updated_at.desc(), KbImage.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 创建图片记录
def create_image(db: Session, **fields) -> KbImage:
    row = KbImage(**fields)
    db.add(row)
    db.flush()
    return row


# 查询品牌下全部未删除图片（竞品整体删除联动）
def list_active_by_brand(
    db: Session, *, project_id: int, brand_id: int
) -> list[KbImage]:
    return list(
        db.execute(
            select(KbImage)
            .where(
                KbImage.project_id == project_id,
                KbImage.brand_id == brand_id,
                KbImage.is_deleted.is_(False),
            )
            .order_by(KbImage.id.asc())
        )
        .scalars()
        .all()
    )


# 按业务 ID 批量查项目+品牌下未删除图片（文章详情 oss_ids 回显；只读无行锁）
def list_active_by_ids(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    image_ids: list[int],
) -> list[KbImage]:
    if not image_ids:
        return []
    return list(
        db.execute(
            select(KbImage).where(
                KbImage.id.in_(image_ids),
                KbImage.project_id == project_id,
                KbImage.brand_id == brand_id,
                KbImage.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


# 按 oss_id 批量查项目+品牌下未删除图片（MD 占位符反查；只读无行锁）
def list_active_by_oss_ids(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    oss_ids: list[str],
) -> list[KbImage]:
    if not oss_ids:
        return []
    return list(
        db.execute(
            select(KbImage).where(
                KbImage.oss_id.in_(oss_ids),
                KbImage.project_id == project_id,
                KbImage.brand_id == brand_id,
                KbImage.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


# 软删除图片
def soft_delete_image(db: Session, image: KbImage) -> KbImage:
    image.is_deleted = True
    image.deleted_at = now_store()
    db.add(image)
    db.flush()
    return image
