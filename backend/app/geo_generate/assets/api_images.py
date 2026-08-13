"""统一图片 API（目标品牌与竞品按 brand_id 归属）。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.core.deps import (
    get_oss_confirmer,
    get_oss_deleter,
)
from app.geo_generate.assets.schemas import (
    ImageCreate,
    ImageCreateResult,
    ImageDelete,
    ImageDeleteResult,
    ImageDetail,
    ImageListItem,
)
from app.geo_generate.assets import service as asset_service

router = APIRouter()


@router.post(
    "/projects/{project_id}/brand-kb/images",
    summary="批量创建图片并整批确认 OSS",
)
def create_images(
    project_id: int = Path(..., ge=1),
    payload: ImageCreate = Body(...),
    db: Session = Depends(get_db),
    confirmer=Depends(get_oss_confirmer),
) -> dict:
    data = asset_service.create_images(
        db, project_id, payload, confirmer=confirmer
    )
    return success(ImageCreateResult.model_validate(data).model_dump(mode="json"))


@router.get(
    "/projects/{project_id}/brand-kb/images",
    summary="图片分页列表",
)
def list_images(
    project_id: int = Path(..., ge=1),
    brand_id: int = Query(..., ge=1),
    group_id: int | None = Query(None, ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = asset_service.list_images(
        db,
        project_id=project_id,
        brand_id=brand_id,
        group_id=group_id,
        page=page,
        page_size=page_size,
    )
    items = [
        ImageListItem.model_validate(row).model_dump(mode="json") for row in rows
    ]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.post(
    "/projects/{project_id}/brand-kb/images/delete",
    summary="批量软删除图片",
)
def delete_images(
    project_id: int = Path(..., ge=1),
    payload: ImageDelete = Body(...),
    db: Session = Depends(get_db),
    oss_deleter=Depends(get_oss_deleter),
) -> dict:
    data = asset_service.delete_images(
        db, project_id, payload, oss_deleter=oss_deleter
    )
    return success(ImageDeleteResult.model_validate(data).model_dump(mode="json"))


@router.get(
    "/projects/{project_id}/brand-kb/images/{image_id}",
    summary="图片详情",
)
def get_image(
    project_id: int = Path(..., ge=1),
    image_id: int = Path(..., ge=1),
    brand_id: int = Query(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = asset_service.get_image_detail(
        db, project_id=project_id, brand_id=brand_id, image_id=image_id
    )
    return success(ImageDetail.model_validate(row).model_dump(mode="json"))
