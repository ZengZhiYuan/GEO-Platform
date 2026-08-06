"""目标品牌形象查询与保存编排。"""

from __future__ import annotations

import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.schemas.profile import BrandProfileOut, BrandProfileUpdate
from app.geo_generate.services.oss_confirmation import (
    commit_after_oss_confirm,
    confirm_oss_entities,
)
from app.geo_generate.services.scope import require_target_brand
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.services.tenant_access import stamp_updated_by

logger = logging.getLogger(__name__)

_DUP_NAME_MESSAGE = "项目内品牌名称不能重复"


def _to_profile_out(brand) -> BrandProfileOut:
    return BrandProfileOut(
        brand_id=brand.id,
        project_id=brand.project_id,
        brand_name=brand.brand_name,
        description=brand.description,
        logo_oss_id=brand.logo_oss_id,
        updated_at=brand.updated_at,
    )


def _raise_duplicate_name() -> None:
    raise BusinessException(message=_DUP_NAME_MESSAGE, code=40012)


def get_brand_profile(db: Session, *, project_id: int) -> BrandProfileOut:
    brand = require_target_brand(db, project_id)
    return _to_profile_out(brand)


def update_brand_profile(
    db: Session,
    *,
    project_id: int,
    payload: BrandProfileUpdate,
    confirmer,
    deleter,
) -> BrandProfileOut:
    brand = require_target_brand(db, project_id)
    old_logo = brand.logo_oss_id
    new_logo = payload.logo_oss_id

    if payload.brand_name != brand.brand_name:
        dup_id = brand_repo.find_duplicate_name(db, project_id, payload.brand_name)
        if dup_id is not None and dup_id != brand.id:
            _raise_duplicate_name()

    brand.brand_name = payload.brand_name
    brand.description = payload.description
    brand.logo_oss_id = new_logo
    stamp_updated_by(brand)
    db.add(brand)

    if new_logo is not None and new_logo != old_logo:
        # flush 先暴露唯一约束冲突，避免被 confirm_oss_entities 误标为 50220
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise BusinessException(message=_DUP_NAME_MESSAGE, code=40012) from exc
        confirm_oss_entities(
            db, items=[(brand, new_logo)], confirmer=confirmer
        )
        commit_after_oss_confirm(db, biz_id=brand.id, oss_id=new_logo)
    else:
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise BusinessException(message=_DUP_NAME_MESSAGE, code=40012) from exc

    if old_logo and old_logo != new_logo:
        try:
            deleter.delete(oss_id=old_logo)
        except Exception:
            logger.exception(
                "brand logo old oss delete failed brand_id=%s oss_id=%s",
                brand.id,
                old_logo,
            )

    db.refresh(brand)
    return _to_profile_out(brand)
