"""素材 API。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.api.deps import (
    get_material_downloader,
    get_oss_confirmer,
    get_oss_deleter,
)
from app.geo_generate.schemas.common import MaterialStatus
from app.geo_generate.schemas.materials import (
    MaterialCreate,
    MaterialDeletionAccepted,
    MaterialDetail,
    MaterialListItem,
)
from app.geo_generate.services import materials as material_service

router = APIRouter()

@router.post(
    "/projects/{project_id}/brand-kb/materials",
    summary="创建素材并确认 OSS",
)
def create_material(
    project_id: int = Path(..., ge=1),
    payload: MaterialCreate = Body(...),
    db: Session = Depends(get_db),
    confirmer=Depends(get_oss_confirmer),
) -> dict:
    row = material_service.create_material(
        db, project_id, payload, confirmer=confirmer
    )
    return success(MaterialDetail.model_validate(row).model_dump(mode="json"))


@router.get(
    "/projects/{project_id}/brand-kb/materials",
    summary="素材分页列表",
)
def list_materials(
    project_id: int = Path(..., ge=1),
    keyword: str | None = Query(None),
    status: MaterialStatus | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = material_service.list_materials(
        db,
        project_id=project_id,
        keyword=keyword,
        status=status.value if status else None,
        page=page,
        page_size=page_size,
    )
    items = [
        MaterialListItem.model_validate(row).model_dump(mode="json") for row in rows
    ]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.get(
    "/projects/{project_id}/brand-kb/materials/{material_id}",
    summary="素材详情",
)
def get_material(
    project_id: int = Path(..., ge=1),
    material_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = material_service.get_material_detail(
        db, project_id=project_id, material_id=material_id
    )
    return success(MaterialDetail.model_validate(row).model_dump(mode="json"))


@router.post(
    "/projects/{project_id}/brand-kb/materials/{material_id}/parse",
    summary="同步解析素材",
)
def parse_material(
    project_id: int = Path(..., ge=1),
    material_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
    download_bytes=Depends(get_material_downloader),
) -> dict:
    row = material_service.parse_material(
        db,
        project_id=project_id,
        material_id=material_id,
        download_bytes=download_bytes,
    )
    return success(MaterialDetail.model_validate(row).model_dump(mode="json"))


@router.post(
    "/projects/{project_id}/brand-kb/materials/{material_id}/parse-retry",
    summary="重试解析失败素材",
)
def retry_parse(
    project_id: int = Path(..., ge=1),
    material_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
    download_bytes=Depends(get_material_downloader),
) -> dict:
    row = material_service.retry_parse(
        db,
        project_id=project_id,
        material_id=material_id,
        download_bytes=download_bytes,
    )
    return success(MaterialDetail.model_validate(row).model_dump(mode="json"))

@router.delete(
    "/projects/{project_id}/brand-kb/materials/{material_id}",
    summary="受理素材删除",
)
def delete_material(
    project_id: int = Path(..., ge=1),
    material_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
    oss_deleter=Depends(get_oss_deleter),
) -> dict:
    data = material_service.accept_material_deletion(
        db,
        project_id=project_id,
        material_id=material_id,
        oss_deleter=oss_deleter,
    )
    return success(MaterialDeletionAccepted.model_validate(data).model_dump(mode="json"))
