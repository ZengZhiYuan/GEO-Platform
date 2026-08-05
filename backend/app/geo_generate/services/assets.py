"""图片分组、统一图片与链接服务。"""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.security import get_current_auth
from app.geo_generate.models import KbImage, KbImageGroup, KbLink
from app.geo_generate.repositories import image_groups as image_group_repo
from app.geo_generate.repositories import images as image_repo
from app.geo_generate.repositories import links as link_repo
from app.geo_generate.schemas.assets import (
    ImageCreate,
    ImageDelete,
    ImageGroupCreate,
    LinkCreate,
)
from app.geo_generate.services.oss_confirmation import (
    commit_after_oss_confirm,
    commit_after_oss_delete,
)
from app.geo_generate.services.scope import require_kb_image_brand, require_target_brand
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields, stamp_updated_by


def _resolve_group_id_for_create(
    db: Session, *, project_id: int, brand, group_id: int | None
) -> int | None:
    if brand.brand_type == "competitor":
        # 竞品图片分组恒为空（请求层 Schema 允许 group_id 但业务层拒绝）
        if group_id is not None:
            raise BusinessException(message="竞品图片不能指定分组", code=422)
        return None

    if group_id is None:
        return None

    # 与删除空分组共用行锁，避免创建挂到已软删分组
    group = image_group_repo.get_by_id_for_update(db, group_id)
    if group is None or group.project_id != project_id:
        raise BusinessException(message="图片分组不存在", code=40400)
    return group.id


def create_image_group(
    db: Session, project_id: int, payload: ImageGroupCreate
) -> KbImageGroup:
    require_target_brand(db, project_id)
    if image_group_repo.find_by_name(db, project_id, payload.name) is not None:
        raise BusinessException(message="同项目图片分组名称不能重复", code=40070)
    row = image_group_repo.create_group(
        db,
        project_id=project_id,
        name=payload.name,
        sort_order=payload.sort_order,
    )
    stamp_tenant_fields(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException(
            message="同项目图片分组名称不能重复", code=40070
        ) from exc
    db.refresh(row)
    return row


def list_image_groups(db: Session, *, project_id: int) -> list[KbImageGroup]:
    require_target_brand(db, project_id)
    return image_group_repo.list_groups(db, project_id=project_id)


def delete_image_group(db: Session, *, project_id: int, group_id: int) -> dict:
    require_target_brand(db, project_id)
    group = image_group_repo.get_by_id_for_update(db, group_id)
    if group is None or group.project_id != project_id:
        raise BusinessException(message="图片分组不存在", code=40400)
    occupied = image_group_repo.count_images_in_group(db, group_id=group_id)
    if occupied > 0:
        raise BusinessException(
            message="图片分组仍有图片占用，禁止删除",
            code=40942,
            status_code=409,
        )
    image_group_repo.soft_delete_group(db, group)
    db.commit()
    return {"deleted": True, "group_id": group_id}


def create_images(
    db: Session, project_id: int, payload: ImageCreate, confirmer
) -> dict:
    brand = require_kb_image_brand(db, project_id, payload.brand_id)
    # 归属/分组是请求级校验：无效 group_id 整请求失败（40400）。
    if brand.brand_type == "competitor" and payload.group_id is not None:
        raise BusinessException(message="竞品图片不能指定分组", code=422)
    resolved_group_id = _resolve_group_id_for_create(
        db, project_id=project_id, brand=brand, group_id=payload.group_id
    )

    for item in payload.fileList:
        existing = image_repo.find_by_oss_id(
            db, project_id=project_id, oss_id=item.oss_id
        )
        if existing is not None:
            raise BusinessException(message="oss_id 在项目内已存在", code=422)

    rows: list[KbImage] = []
    for item in payload.fileList:
        row = KbImage(
            project_id=project_id,
            brand_id=brand.id,
            group_id=resolved_group_id,
            file_name=item.file_name,
            description=None,
            oss_id=item.oss_id,
            sort_order=0,
        )
        stamp_tenant_fields(row)
        db.add(row)
        rows.append(row)

    try:
        # flush / confirm_batch 任一失败 → 整批 rollback → 50220
        db.flush()
        confirmer.confirm_batch(
            bindings=[(str(r.id), r.oss_id) for r in rows]
        )
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 业务确认失败",
            code=50220,
            status_code=502,
        ) from exc

    # confirm 成功后一次 commit；commit 失败 → 50020（不得误报 50220）
    commit_after_oss_confirm(db, biz_id=rows[0].id, oss_id=rows[0].oss_id)
    return {
        "items": [
            {
                "oss_id": r.oss_id,
                "image_id": r.id,
                "file_name": r.file_name,
            }
            for r in rows
        ]
    }


def list_images(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    group_id: int | None,
    page: int,
    page_size: int,
) -> tuple[list[KbImage], int]:
    require_kb_image_brand(db, project_id, brand_id)
    return image_repo.list_images(
        db,
        project_id=project_id,
        brand_id=brand_id,
        page=page,
        page_size=page_size,
        group_id=group_id,
    )


def get_image_detail(
    db: Session, *, project_id: int, brand_id: int, image_id: int
) -> KbImage:
    require_kb_image_brand(db, project_id, brand_id)
    image = image_repo.get_by_id(db, image_id)
    if (
        image is None
        or image.project_id != project_id
        or image.brand_id != brand_id
    ):
        raise BusinessException(message="图片不存在", code=40400)
    return image


def delete_images(
    db: Session, project_id: int, payload: ImageDelete, oss_deleter
) -> dict:
    require_kb_image_brand(db, project_id, payload.brand_id)
    # 修改前按稳定 id 序锁定，避免批量删除死锁
    rows = image_repo.list_by_ids_for_update(db, sorted(payload.image_ids))
    if len(rows) != len(payload.image_ids):
        raise BusinessException(message="图片不存在", code=40400)
    for row in rows:
        if row.project_id != project_id or row.brand_id != payload.brand_id:
            raise BusinessException(message="图片不存在", code=40400)

    oss_ids = [row.oss_id for row in rows]
    if oss_ids:
        try:
            oss_deleter.delete_many(oss_ids=oss_ids)
        except Exception as exc:
            db.rollback()
            raise BusinessException(
                message="OSS 对象删除失败",
                code=50221,
                status_code=502,
            ) from exc

    for row in rows:
        stamp_updated_by(row)
        image_repo.soft_delete_image(db, row)
    commit_after_oss_delete(
        db, biz_id=rows[0].id, oss_id=oss_ids[0] if oss_ids else ""
    )
    return {"deleted": True, "deleted_count": len(rows)}


def create_link(db: Session, project_id: int, payload: LinkCreate) -> KbLink:
    brand = require_target_brand(db, project_id)
    row = link_repo.create_link(
        db,
        project_id=project_id,
        brand_id=brand.id,
        name=payload.name,
        url=str(payload.url),
    )
    stamp_tenant_fields(row)
    db.commit()
    db.refresh(row)
    return row


def list_links(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
) -> tuple[list[KbLink], int]:
    brand = require_target_brand(db, project_id)
    return link_repo.list_links(
        db,
        project_id=project_id,
        brand_id=brand.id,
        page=page,
        page_size=page_size,
    )


def delete_link(db: Session, *, project_id: int, link_id: int) -> dict:
    brand = require_target_brand(db, project_id)
    link = link_repo.get_by_id_for_update(db, link_id)
    if (
        link is None
        or link.project_id != project_id
        or link.brand_id != brand.id
    ):
        raise BusinessException(message="链接不存在", code=40400)
    auth = get_current_auth()
    if auth.enabled and auth.actor_id is not None:
        link.updated_by = auth.actor_id
    link_repo.soft_delete_link(db, link)
    db.commit()
    return {"link_id": link_id, "deleted": True}
