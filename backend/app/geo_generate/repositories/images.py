"""图片仓储：统一保存目标品牌图片库与竞品图片。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.models import KbImage


# 按 ID 查询未删除的图片
def get_by_id(db: Session, image_id: int) -> KbImage | None:
    return db.execute(
        select(KbImage).where(
            KbImage.id == image_id,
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
            .order_by(KbImage.sort_order.asc(), KbImage.id.asc())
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


# 软删除图片
def soft_delete_image(db: Session, image: KbImage) -> KbImage:
    image.is_deleted = True
    image.deleted_at = now_store()
    db.add(image)
    db.flush()
    return image
