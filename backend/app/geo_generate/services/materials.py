"""素材状态与删除任务编排。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import BrandKbTask, BrandMaterial
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.repositories import materials as material_repo
from app.geo_generate.schemas.materials import MaterialCreate
from app.geo_generate.services.kb_tasks import find_non_terminal_task
from app.geo_generate.services.oss_confirmation import (
    commit_after_oss_confirm,
    commit_after_oss_delete,
    confirm_oss_entity,
    delete_oss_entity,
)
from app.geo_generate.services.scope import require_target_brand
from app.geo_generate.services.task_inputs import material_input_hash
from app.geo_generate.task_types import resolve_task_type
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields, stamp_updated_by


def _require_scoped_material(
    db: Session, *, project_id: int, material_id: int, for_update: bool = False
) -> tuple[object, BrandMaterial]:
    brand = require_target_brand(db, project_id)
    if for_update:
        material = material_repo.get_by_id_for_update(db, material_id)
    else:
        material = material_repo.get_by_id(db, material_id)
    if (
        material is None
        or material.project_id != project_id
        or material.brand_id != brand.id
    ):
        raise BusinessException(message="素材不存在", code=40400)
    return brand, material


def create_material(
    db: Session, project_id: int, payload: MaterialCreate, confirmer
) -> BrandMaterial:
    brand = require_target_brand(db, project_id)
    source_url = str(payload.source_url) if payload.source_url is not None else None
    row = BrandMaterial(
        project_id=project_id,
        brand_id=brand.id,
        name=payload.name,
        material_type=payload.material_type,
        file_size_bytes=payload.file_size_bytes,
        oss_id=payload.oss_id,
        source_url=source_url,
        status="pending",
    )
    stamp_tenant_fields(row)
    confirm_oss_entity(db, row, oss_id=payload.oss_id, confirmer=confirmer)
    commit_after_oss_confirm(db, biz_id=row.id, oss_id=payload.oss_id)
    db.refresh(row)
    return row


def list_materials(
    db: Session,
    *,
    project_id: int,
    keyword: str | None,
    status: str | None,
    page: int,
    page_size: int,
) -> tuple[list[BrandMaterial], int]:
    brand = require_target_brand(db, project_id)
    return material_repo.list_materials(
        db,
        project_id=project_id,
        brand_id=brand.id,
        page=page,
        page_size=page_size,
        keyword=keyword,
        status=status,
    )


def get_material_detail(
    db: Session, *, project_id: int, material_id: int
) -> BrandMaterial:
    _, material = _require_scoped_material(
        db, project_id=project_id, material_id=material_id
    )
    return material


def retry_parse(db: Session, *, project_id: int, material_id: int) -> BrandMaterial:
    _, material = _require_scoped_material(
        db, project_id=project_id, material_id=material_id, for_update=True
    )
    if material.status != "parse_failed":
        raise BusinessException(
            message="素材当前状态不可重试解析",
            code=40941,
            status_code=409,
        )
    material.status = "parsing"
    material.error_message = None
    stamp_updated_by(material)
    db.add(material)
    db.commit()
    db.refresh(material)
    return material


def _ensure_delete_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    material: BrandMaterial,
) -> BrandKbTask:
    remaining = material_repo.list_ready_materials_excluding(
        db,
        project_id=project_id,
        brand_id=brand_id,
        exclude_id=material.id,
    )
    source_ids, input_hash = material_input_hash(remaining)
    trigger_type = "material_deleted"
    task_type = resolve_task_type(trigger_type)
    existing = find_non_terminal_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
    )
    if existing is not None:
        return existing
    task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=material.id,
        source_material_ids=source_ids,
        input_hash=input_hash,
        status="pending",
        retry_count=0,
    )
    stamp_tenant_fields(task)
    return task


def accept_material_deletion(
    db: Session, *, project_id: int, material_id: int, oss_deleter
) -> dict:
    brand, material = _require_scoped_material(
        db, project_id=project_id, material_id=material_id, for_update=True
    )

    if material.status == "deleted":
        return {
            "material_id": material.id,
            "status": "deleted",
            "task_id": None,
            "accepted": False,
        }

    if material.status == "deleting":
        # 与首次受理相同：按剩余 ready 快照五维查重，避免复用他人 trigger_id 时重入丢 task_id
        remaining = material_repo.list_ready_materials_excluding(
            db,
            project_id=project_id,
            brand_id=brand.id,
            exclude_id=material.id,
        )
        _, input_hash = material_input_hash(remaining)
        trigger_type = "material_deleted"
        task = find_non_terminal_task(
            db,
            project_id=project_id,
            brand_id=brand.id,
            task_type=resolve_task_type(trigger_type),
            trigger_type=trigger_type,
            input_hash=input_hash,
        )
        if task is None:
            task = material_repo.find_material_delete_task(
                db, material_id=material.id
            )
        return {
            "material_id": material.id,
            "status": "deleting",
            "task_id": task.id if task is not None else None,
            "accepted": True,
        }

    if material.status == "deletion_failed":
        material.status = "deleting"
        stamp_updated_by(material)
        task = _ensure_delete_task(
            db,
            project_id=project_id,
            brand_id=brand.id,
            material=material,
        )
        db.commit()
        return {
            "material_id": material.id,
            "status": "deleting",
            "task_id": task.id,
            "accepted": True,
        }

    if material.status != "ready":
        raise BusinessException(
            message="素材当前状态不可删除",
            code=40941,
            status_code=409,
        )

    if not material.oss_id:
        raise BusinessException(message="素材缺少 OSS 对象", code=40400)

    delete_oss_entity(db, oss_id=material.oss_id, deleter=oss_deleter)
    material.status = "deleting"
    stamp_updated_by(material)
    task = _ensure_delete_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        material=material,
    )
    commit_after_oss_delete(db, biz_id=material.id, oss_id=material.oss_id)
    return {
        "material_id": material.id,
        "status": "deleting",
        "task_id": task.id,
        "accepted": True,
    }
