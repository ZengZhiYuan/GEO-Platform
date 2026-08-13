"""链接 API。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.assets.schemas import (
    LinkCreate,
    LinkDeleted,
    LinkDetail,
    LinkItem,
)
from app.geo_generate.assets import service as asset_service

router = APIRouter()


@router.post(
    "/projects/{project_id}/brand-kb/links",
    summary="创建链接",
)
def create_link(
    project_id: int = Path(..., ge=1),
    payload: LinkCreate = Body(...),
    db: Session = Depends(get_db),
) -> dict:
    row = asset_service.create_link(db, project_id, payload)
    return success(LinkDetail.model_validate(row).model_dump(mode="json"))


@router.get(
    "/projects/{project_id}/brand-kb/links",
    summary="链接分页列表",
)
def list_links(
    project_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = asset_service.list_links(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
    )
    items = [LinkItem.model_validate(row).model_dump(mode="json") for row in rows]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.delete(
    "/projects/{project_id}/brand-kb/links/{link_id}",
    summary="删除链接",
)
def delete_link(
    project_id: int = Path(..., ge=1),
    link_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = asset_service.delete_link(
        db, project_id=project_id, link_id=link_id
    )
    return success(LinkDeleted.model_validate(data).model_dump(mode="json"))
