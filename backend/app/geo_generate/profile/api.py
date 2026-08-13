"""品牌形象 API：查询与全量保存。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.core.deps import (
    get_oss_confirmer,
    get_oss_deleter,
)
from app.geo_generate.profile.schemas import BrandProfileUpdate
from app.geo_generate.profile import service as profile_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/brand-kb/profile",
    summary="查询品牌形象",
)
def get_profile(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = profile_service.get_brand_profile(db, project_id=project_id)
    return success(result.model_dump(mode="json"))


@router.put(
    "/projects/{project_id}/brand-kb/profile",
    summary="保存品牌形象",
)
def put_profile(
    project_id: int = Path(..., ge=1),
    payload: BrandProfileUpdate = Body(...),
    db: Session = Depends(get_db),
    confirmer=Depends(get_oss_confirmer),
    deleter=Depends(get_oss_deleter),
) -> dict:
    result = profile_service.update_brand_profile(
        db,
        project_id=project_id,
        payload=payload,
        confirmer=confirmer,
        deleter=deleter,
    )
    return success(result.model_dump(mode="json"))
