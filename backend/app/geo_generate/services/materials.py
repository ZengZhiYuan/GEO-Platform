"""素材状态与删除任务编排。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.timezone import from_store, now_store
from app.geo_generate.models import BrandMaterial
from app.geo_generate.repositories import materials as material_repo
from app.geo_generate.schemas.materials import MaterialCreate
# 临时停用删除联动品牌知识重建；恢复时打开此 import
# from app.geo_generate.services.knowledge import service as knowledge_service
from app.geo_generate.services.knowledge.client import (
    KnowledgeBaseClient,
    KnowledgeBaseError,
)
from app.geo_generate.services.oss_confirmation import (
    commit_after_oss_confirm,
    commit_after_oss_delete,
    confirm_oss_entities,
    delete_oss_entity,
)
from app.geo_generate.services.parsers import (
    UnsupportedMaterialTypeError,
    parse_material_content as default_parse_material_content,
)
from app.geo_generate.services.scope import require_target_brand
# material_input_hash 已临时停用（删除联动重建）
from app.geo_generate.services.task_inputs import sha256_text
from app.geo_generate.services.vectorize import (
    clear_material_vector,
    execute_material_vectorize,
)
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields, stamp_updated_by

logger = logging.getLogger(__name__)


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
    confirm_oss_entities(
        db, items=[(row, payload.oss_id)], confirmer=confirmer
    )
    commit_after_oss_confirm(db, biz_id=row.id, oss_id=payload.oss_id)
    db.refresh(row)
    logger.info(
        "[素材] 创建受理 project_id=%s material_id=%s",
        project_id,
        row.id,
    )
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


def _assert_can_enter_parse(
    material: BrandMaterial,
    *,
    allow_stale_reclaim: bool,
) -> None:
    """校验素材是否可进入解析；超时 parsing 仅 /parse 可回收。"""
    status = material.status
    if status == "parse_failed":
        return
    if status == "pending":
        return
    if status == "parsing":
        if not allow_stale_reclaim:
            raise BusinessException(
                message="素材当前状态不可重试解析",
                code=40941,
                status_code=409,
            )
        stale_seconds = get_settings().GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS
        age = now_store() - from_store(material.updated_at)
        if age < timedelta(seconds=stale_seconds):
            raise BusinessException(
                message="素材正在解析中",
                code=40941,
                status_code=409,
            )
        return
    raise BusinessException(
        message="素材当前状态不可解析",
        code=40941,
        status_code=409,
    )


def parse_material(
    db: Session,
    *,
    project_id: int,
    material_id: int,
    content: bytes,
    file_name: str | None = None,
    parse_content: Callable[..., str] | None = None,
    allow_stale_reclaim: bool = True,
    kb_client: KnowledgeBaseClient | None = None,
) -> BrandMaterial:
    """同步解析：认领 parsing 后事务外解析，再短事务落 ready/parse_failed。

    ready 成功后同一请求内同步执行 material_vectorize（需注入 kb_client）。
    """
    parse_fn = parse_content or default_parse_material_content

    _, material = _require_scoped_material(
        db, project_id=project_id, material_id=material_id, for_update=True
    )
    _assert_can_enter_parse(
        material,
        allow_stale_reclaim=allow_stale_reclaim,
    )

    # 显式刷新 updated_at：status 已是 parsing 时 ORM onupdate 可能不触发
    claim_time = now_store()
    material.status = "parsing"
    material.error_message = None
    material.updated_at = claim_time
    stamp_updated_by(material)
    db.add(material)
    db.commit()
    db.refresh(material)
    claimed_updated_at = material.updated_at
    logger.info("[素材] 开始解析 material_id=%s", material_id)

    material_type = material.material_type
    resolved_file_name = file_name if file_name is not None else material.name

    parsed_text: str | None = None
    error_message: str | None = None
    try:
        if not content:
            error_message = "解析文件为空"
        else:
            text = parse_fn(
                material_type=material_type,
                content=content,
                file_name=resolved_file_name,
            )
            if not text:
                error_message = "解析全文为空"
            else:
                parsed_text = text
    except UnsupportedMaterialTypeError as exc:
        error_message = str(exc)
    except Exception as exc:  # noqa: BLE001 — 解析链路失败统一落 parse_failed
        error_message = str(exc) or type(exc).__name__

    _, material = _require_scoped_material(
        db, project_id=project_id, material_id=material_id, for_update=True
    )
    # expire_on_commit=False 时需显式 refresh，否则可能读到认领后的会话缓存
    db.refresh(material)
    # 认领世代校验：另一请求已回收则不得覆写终态
    if material.status != "parsing" or material.updated_at != claimed_updated_at:
        raise BusinessException(
            message="素材当前状态不可解析",
            code=40941,
            status_code=409,
        )
    if parsed_text is None:
        material.status = "parse_failed"
        material.error_message = error_message or "解析失败"
    else:
        material.status = "ready"
        material.parsed_content = parsed_text
        material.content_hash = sha256_text(parsed_text)
        material.parsed_at = now_store()
        material.error_message = None
    stamp_updated_by(material)
    db.add(material)
    db.commit()
    db.refresh(material)
    logger.info(
        "[素材] 解析完成 material_id=%s status=%s",
        material_id,
        material.status,
    )

    # 解析失败不向量化；向量失败不回退 parse_failed（执行器内落任务 failed）
    if material.status == "ready" and kb_client is not None:
        try:
            execute_material_vectorize(
                db,
                project_id=project_id,
                material_id=material.id,
                kb_client=kb_client,
            )
        except BusinessException as exc:
            # SPEC §3.5：未超时 vectorizing 冲突 → 跳过，仍返回 ready
            if exc.code != 40943:
                raise
        db.refresh(material)
    return material


def _finalize_deleted_material(
    db: Session,
    *,
    project_id: int,
    material_id: int,
    task_id: int | None,
    task_status: str,
) -> dict:
    _brand, material = _require_scoped_material(
        db, project_id=project_id, material_id=material_id, for_update=True
    )
    if task_status == "success":
        if material.status != "deleted":
            material.status = "deleted"
            stamp_updated_by(material)
            material_repo.soft_delete_material(db, material)
            db.commit()
            db.refresh(material)
        return {
            "material_id": material.id,
            "status": "deleted",
            "task_id": task_id,
            "accepted": True,
        }

    material.status = "deletion_failed"
    stamp_updated_by(material)
    db.add(material)
    db.commit()
    db.refresh(material)
    return {
        "material_id": material.id,
        "status": "deletion_failed",
        "task_id": task_id,
        "accepted": True,
    }


def accept_material_deletion(
    db: Session,
    *,
    project_id: int,
    material_id: int,
    oss_deleter,
    llm_factory: Any,
    kb_client: KnowledgeBaseClient,
) -> dict:
    brand = require_target_brand(db, project_id)
    material = material_repo.get_by_id_including_deleted(
        db, material_id, for_update=True
    )
    if (
        material is None
        or material.project_id != project_id
        or material.brand_id != brand.id
    ):
        raise BusinessException(message="素材不存在", code=40400)

    logger.info("[素材] 删除受理 material_id=%s", material_id)

    if material.status == "deleted":
        return {
            "material_id": material.id,
            "status": "deleted",
            "task_id": None,
            "accepted": False,
        }

    if material.status in ("ready", "used"):
        if not material.oss_id:
            raise BusinessException(message="素材缺少 OSS 对象", code=40400)
        delete_oss_entity(db, oss_id=material.oss_id, deleter=oss_deleter)
        material.status = "deleting"
        stamp_updated_by(material)
        commit_after_oss_delete(db, biz_id=material.id, oss_id=material.oss_id)
    elif material.status == "deletion_failed":
        material.status = "deleting"
        stamp_updated_by(material)
        db.add(material)
        db.commit()
    elif material.status == "deleting":
        db.commit()
    else:
        raise BusinessException(
            message="素材当前状态不可删除",
            code=40941,
            status_code=409,
        )

    # deleting 已提交后再清向量（clear 内会再 commit 后 HTTP）；失败不进 kb_rebuild
    material = material_repo.get_by_id_including_deleted(db, material_id)
    if material is None:
        raise BusinessException(message="素材不存在", code=40400)
    try:
        clear_material_vector(db, material=material, kb_client=kb_client)
    except KnowledgeBaseError:
        return _finalize_deleted_material(
            db,
            project_id=project_id,
            material_id=material_id,
            task_id=None,
            task_status="failed",
        )

    # 临时停用：删除素材后不再自动触发品牌知识重建任务（kb_rebuild/material_deleted）。
    # 清理远端向量后直接落 deleted；恢复时打开下面注释并传入 task 结果。
    # remaining = material_repo.list_ready_materials_excluding(
    #     db,
    #     project_id=project_id,
    #     brand_id=brand.id,
    #     exclude_id=material_id,
    # )
    # source_ids, input_hash = material_input_hash(remaining)
    # task = knowledge_service.execute_material_deleted_rebuild(
    #     db,
    #     project_id=project_id,
    #     brand_id=brand.id,
    #     trigger_id=material_id,
    #     source_material_ids=source_ids,
    #     input_hash=input_hash,
    #     llm_factory=llm_factory,
    # )
    return _finalize_deleted_material(
        db,
        project_id=project_id,
        material_id=material_id,
        task_id=None,
        task_status="success",
    )
