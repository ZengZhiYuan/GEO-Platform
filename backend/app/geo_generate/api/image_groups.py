"""图片分组 API。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.assets import (
    ImageGroupCreate,
    ImageGroupDeleted,
    ImageGroupItem,
)
from app.geo_generate.services import assets as asset_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/image-groups",
    summary="图片分组列表",
)
def list_image_groups(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    rows = asset_service.list_image_groups(db, project_id=project_id)
    items = [
        ImageGroupItem.model_validate(row).model_dump(mode="json") for row in rows
    ]
    return success(items)


@router.post(
    "/projects/{project_id}/image-groups",
    summary="创建图片分组",
)
def create_image_group(
    project_id: int = Path(..., ge=1),
    payload: ImageGroupCreate = Body(...),
    db: Session = Depends(get_db),
) -> dict:
    row = asset_service.create_image_group(db, project_id, payload)
    return success(ImageGroupItem.model_validate(row).model_dump(mode="json"))


@router.delete(
    "/projects/{project_id}/image-groups/{group_id}",
    summary="删除空图片分组",
)
def delete_image_group(
    project_id: int = Path(..., ge=1),
    group_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = asset_service.delete_image_group(
        db, project_id=project_id, group_id=group_id
    )
    return success(ImageGroupDeleted.model_validate(data).model_dump(mode="json"))
