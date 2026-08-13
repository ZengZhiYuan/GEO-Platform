"""素材 / 竞品向量化执行器：短事务认领 → 事务外 HTTP → 短事务终态。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.materials.models import BrandMaterial
from app.geo_generate.competitors.models import CompetitorKb
from app.geo_generate.competitors import repo as competitor_kb_repo
from app.geo_generate.tasks import repo as kb_task_repo
from app.geo_generate.materials import repo as material_repo
from app.geo_generate.core.kb_client import (
    DocumentRef,
    KbDocument,
    KnowledgeBaseClient,
    KnowledgeBaseError,
)
from app.geo_generate.core.scope import (
    require_competitor_kb_brand,
    require_target_brand,
)
from app.geo_generate.core.hashing import canonical_sha256
from app.geo_generate.tasks.task_types import resolve_task_type
from app.geo_monitoring.services.tenant_access import (
    stamp_tenant_fields,
    stamp_updated_by,
)

logger = logging.getLogger(__name__)

_TERMINAL_TASK_STATUSES = frozenset({"success", "failed"})
_ERROR_MESSAGE_MAX_LEN = 500


def material_vector_input_hash(material_id: int, content_hash: str) -> str:
    """素材向量化 input_hash（SPEC §3.5）。"""
    return canonical_sha256(
        {"material_id": material_id, "content_hash": content_hash}
    )


def _competitor_vector_input_hash(
    competitor: CompetitorKb, *, is_deleted: bool
) -> str:
    """复用竞品任务创建时的 input_hash 结构，禁止平行第二套。"""
    if is_deleted:
        return canonical_sha256(
            {"competitor_kb_id": competitor.id, "is_deleted": True}
        )
    return canonical_sha256(
        {
            "competitor_kb_id": competitor.id,
            "content_hash": competitor.content_hash,
            "is_deleted": False,
        }
    )


def _business_tenant_tag(entity: Any) -> str:
    tid = getattr(entity, "tenant_id", None)
    return str(tid) if tid is not None else ""


def _safe_error_message(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    if len(text) > _ERROR_MESSAGE_MAX_LEN:
        return text[:_ERROR_MESSAGE_MAX_LEN]
    return text


def _mark_task_terminal(
    db: Session,
    task: BrandKbTask,
    *,
    status: str,
    error_message: str | None = None,
) -> BrandKbTask:
    task.status = status
    task.error_message = error_message
    task.completed_at = now_store()
    stamp_updated_by(task)
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _require_vectorize_claim(
    db: Session, *, task_id: int, claimed_updated_at: datetime
) -> tuple[BrandKbTask, bool]:
    task = kb_task_repo.get_by_id(db, task_id, for_update=True)
    if task is None:
        raise BusinessException(message="向量化任务不存在", code=40400)
    db.refresh(task)
    if task.status == "vectorizing" and task.updated_at == claimed_updated_at:
        return task, True
    if task.status in _TERMINAL_TASK_STATUSES:
        return task, False
    raise BusinessException(
        message="向量化任务执行中",
        code=40943,
        status_code=409,
    )


def _claim_or_create_vectorize_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    task_type: str,
    trigger_type: str,
    trigger_id: int,
    source_material_ids: list[int],
    input_hash: str,
) -> tuple[BrandKbTask, bool]:
    """通用认领：success 直返；failed 新建；pending/超时 vectorizing 认领。"""
    existing = kb_task_repo.find_task_by_input_hash(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
        for_update=True,
    )
    if existing is not None:
        if existing.status == "success":
            return existing, False
        if existing.status == "failed":
            # SPEC §3.5 / 删除联动：同 hash failed 允许新建再执行
            pass
        elif existing.status in ("pending", "vectorizing"):
            stale_seconds = get_settings().GEO_GENERATE_VECTORIZE_STALE_SECONDS
            age = now_store() - existing.updated_at
            if existing.status == "vectorizing" and age < timedelta(
                seconds=stale_seconds
            ):
                raise BusinessException(
                    message="向量化任务执行中",
                    code=40943,
                    status_code=409,
                )
            claim_time = now_store()
            existing.status = "vectorizing"
            existing.error_message = None
            existing.trigger_id = trigger_id
            existing.updated_at = claim_time
            stamp_updated_by(existing)
            db.add(existing)
            db.commit()
            db.refresh(existing)
            return existing, True
        else:
            raise BusinessException(
                message="向量化任务执行中",
                code=40943,
                status_code=409,
            )

    claim_time = now_store()
    task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=trigger_id,
        source_material_ids=source_material_ids,
        input_hash=input_hash,
        status="vectorizing",
        retry_count=0,
        updated_at=claim_time,
    )
    stamp_tenant_fields(task)
    db.commit()
    db.refresh(task)
    return task, True


def _build_material_document(material: BrandMaterial) -> KbDocument:
    return KbDocument(
        resource_type="brand",
        brand_key=str(material.brand_id),
        title=material.name,
        content_markdown=material.parsed_content or "",
        tags={
            "content_type": "material",
            "project_id": str(material.project_id),
            "material_id": str(material.id),
            "content_hash": material.content_hash or "",
            "tenant_id": _business_tenant_tag(material),
        },
    )


def _build_competitor_document(
    competitor: CompetitorKb, *, brand_id: int
) -> KbDocument:
    return KbDocument(
        resource_type="competitor",
        brand_key=str(brand_id),
        title=f"competitor-{competitor.id}",
        content_markdown=competitor.vector_content,
        tags={
            "content_type": "competitor_kb",
            "project_id": str(competitor.project_id),
            "competitor_kb_id": str(competitor.id),
            "content_hash": competitor.content_hash,
            "tenant_id": _business_tenant_tag(competitor),
        },
    )


def _lock_competitor_including_deleted(
    db: Session, competitor_kb_id: int
) -> CompetitorKb | None:
    return db.execute(
        select(CompetitorKb)
        .where(CompetitorKb.id == competitor_kb_id)
        .with_for_update()
    ).scalar_one_or_none()


def execute_material_vectorize(
    db: Session,
    *,
    project_id: int,
    material_id: int,
    kb_client: KnowledgeBaseClient,
) -> BrandKbTask:
    """同步素材向量化：认领 → 事务外 replace → 写回 vector_raw_id / 任务终态。"""
    brand = require_target_brand(db, project_id)
    material = material_repo.get_by_id_for_update(db, material_id)
    if (
        material is None
        or material.project_id != project_id
        or material.brand_id != brand.id
    ):
        raise BusinessException(message="素材不存在", code=40400)
    if material.status != "ready" or not material.content_hash:
        raise BusinessException(
            message="素材当前状态不可向量化",
            code=40941,
            status_code=409,
        )

    input_hash = material_vector_input_hash(material.id, material.content_hash)
    task_type = resolve_task_type("material_parsed")
    task, should_execute = _claim_or_create_vectorize_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        task_type=task_type,
        trigger_type="material_parsed",
        trigger_id=material.id,
        source_material_ids=[material.id],
        input_hash=input_hash,
    )
    if not should_execute:
        logger.info(
            "[向量化] 认领跳过 material_id=%s task_id=%s",
            material_id,
            task.id,
        )
        return task

    logger.info(
        "[向量化] 开始执行 material_id=%s task_id=%s",
        material_id,
        task.id,
    )
    logger.info(
        "[向量化] 认领成功 material_id=%s task_id=%s",
        material_id,
        task.id,
    )

    claimed_updated_at = task.updated_at
    old_raw_id = material.vector_raw_id
    material_pk = material.id
    brand_id = brand.id
    doc = _build_material_document(material)
    # 认领已 commit；后续 HTTP 不得持有素材行锁
    db.commit()

    new_raw_id: str | None = None
    old_deleted = False
    error_message: str | None = None
    fail_exc_type: str | None = None
    try:
        if old_raw_id:
            kb_client.delete(
                DocumentRef(raw_id=old_raw_id, resource_type="brand")
            )
            old_deleted = True
        new_raw_id = kb_client.ingest(doc).raw_id
    except KnowledgeBaseError as exc:
        error_message = _safe_error_message(exc)
        fail_exc_type = type(exc).__name__
        logger.warning(
            "[向量化] 终态 failed material_id=%s task_id=%s "
            "old_deleted=%s exc_type=%s",
            material_pk,
            task.id,
            old_deleted,
            fail_exc_type,
        )
    except Exception as exc:  # noqa: BLE001 — 向量链路失败统一落 failed
        error_message = _safe_error_message(exc)
        fail_exc_type = type(exc).__name__
        logger.warning(
            "[向量化] 终态 failed material_id=%s task_id=%s "
            "old_deleted=%s exc_type=%s",
            material_pk,
            task.id,
            old_deleted,
            fail_exc_type,
        )

    task, owns = _require_vectorize_claim(
        db, task_id=task.id, claimed_updated_at=claimed_updated_at
    )
    if not owns:
        return task

    material = material_repo.get_by_id_for_update(db, material_pk)
    if material is None or material.brand_id != brand_id:
        return _mark_task_terminal(
            db, task, status="failed", error_message="素材不存在"
        )

    if error_message is not None:
        # SPEC §3.4：旧 delete 已成功但 ingest 失败 → 本地置 NULL
        if old_deleted and material.vector_raw_id == old_raw_id:
            material.vector_raw_id = None
            stamp_updated_by(material)
            db.add(material)
        return _mark_task_terminal(
            db, task, status="failed", error_message=error_message
        )

    material.vector_raw_id = new_raw_id
    stamp_updated_by(material)
    db.add(material)
    terminal = _mark_task_terminal(db, task, status="success")
    logger.info(
        "[向量化] 终态 succeeded material_id=%s task_id=%s",
        material_pk,
        task.id,
    )
    return terminal


def execute_competitor_vectorize(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    trigger_type: str,
    kb_client: KnowledgeBaseClient,
) -> BrandKbTask:
    """同步竞品向量化：create/update replace；delete 远端清理并清空本地 ID。"""
    if trigger_type not in (
        "competitor_created",
        "competitor_updated",
        "competitor_deleted",
    ):
        raise ValueError(f"unsupported competitor trigger_type: {trigger_type}")

    brand = require_competitor_kb_brand(db, project_id, brand_id)
    competitor = competitor_kb_repo.get_by_brand_id_including_deleted(
        db, brand.id
    )
    if competitor is None or competitor.project_id != project_id:
        raise BusinessException(message="竞品信息不存在", code=40400)

    is_deleted = trigger_type == "competitor_deleted"
    input_hash = _competitor_vector_input_hash(
        competitor, is_deleted=is_deleted
    )
    task_type = resolve_task_type(trigger_type)
    task, should_execute = _claim_or_create_vectorize_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=competitor.id,
        source_material_ids=[],
        input_hash=input_hash,
    )
    if not should_execute:
        return task

    claimed_updated_at = task.updated_at
    old_raw_id = competitor.vector_raw_id
    competitor_pk = competitor.id
    doc = None if is_deleted else _build_competitor_document(
        competitor, brand_id=brand.id
    )
    db.commit()

    new_raw_id: str | None = None
    old_deleted = False
    clear_local = False
    error_message: str | None = None
    try:
        if is_deleted:
            if old_raw_id:
                kb_client.delete(
                    DocumentRef(
                        raw_id=old_raw_id, resource_type="competitor"
                    )
                )
            clear_local = True
        else:
            assert doc is not None
            if old_raw_id:
                kb_client.delete(
                    DocumentRef(
                        raw_id=old_raw_id, resource_type="competitor"
                    )
                )
                old_deleted = True
            new_raw_id = kb_client.ingest(doc).raw_id
    except KnowledgeBaseError as exc:
        error_message = _safe_error_message(exc)
        if not is_deleted and old_deleted:
            clear_local = True
        logger.warning(
            "[向量化] 终态 failed competitor_kb_id=%s trigger=%s "
            "old_deleted=%s exc_type=%s",
            competitor_pk,
            trigger_type,
            old_deleted,
            type(exc).__name__,
        )
    except Exception as exc:  # noqa: BLE001
        error_message = _safe_error_message(exc)
        if not is_deleted and old_deleted:
            clear_local = True
        logger.warning(
            "[向量化] 终态 failed competitor_kb_id=%s "
            "old_deleted=%s exc_type=%s",
            competitor_pk,
            old_deleted,
            type(exc).__name__,
        )

    task, owns = _require_vectorize_claim(
        db, task_id=task.id, claimed_updated_at=claimed_updated_at
    )
    if not owns:
        return task

    locked = _lock_competitor_including_deleted(db, competitor_pk)
    if locked is None:
        return _mark_task_terminal(
            db, task, status="failed", error_message="竞品信息不存在"
        )

    if error_message is not None:
        if clear_local and locked.vector_raw_id == old_raw_id:
            locked.vector_raw_id = None
            stamp_updated_by(locked)
            db.add(locked)
        return _mark_task_terminal(
            db, task, status="failed", error_message=error_message
        )

    if is_deleted:
        locked.vector_raw_id = None
    else:
        locked.vector_raw_id = new_raw_id
    stamp_updated_by(locked)
    db.add(locked)
    return _mark_task_terminal(db, task, status="success")


def clear_material_vector(
    db: Session,
    *,
    material: BrandMaterial,
    kb_client: KnowledgeBaseClient,
) -> None:
    """素材删除联动：有 vector_raw_id 则远端 delete 并清空；无 ID 为 no-op。"""
    raw_id = material.vector_raw_id
    if not raw_id:
        return
    material_id = material.id
    # HTTP 在事务外；调用方不应持有长事务锁
    db.commit()
    kb_client.delete(DocumentRef(raw_id=raw_id, resource_type="brand"))
    row = material_repo.get_by_id_including_deleted(
        db, material_id, for_update=True
    )
    if row is None:
        return
    if row.vector_raw_id == raw_id:
        row.vector_raw_id = None
        stamp_updated_by(row)
        db.add(row)
        db.commit()
        db.refresh(row)
        material.vector_raw_id = None
