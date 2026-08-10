"""OSS confirm_batch / delete 与确认后提交编排。"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException

logger = logging.getLogger(__name__)


def confirm_oss_entities(
    db: Session,
    *,
    items: Sequence[tuple[Any, str]],
    confirmer,
) -> None:
    for entity, _oss_id in items:
        db.add(entity)
    try:
        db.flush()
        confirmer.confirm_batch(
            bindings=[(str(entity.id), oss_id) for entity, oss_id in items]
        )
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 业务确认失败",
            code=50220,
            status_code=502,
        ) from exc


def commit_after_oss_confirm(db: Session, *, biz_id: int, oss_id: str) -> None:
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception(
            "oss confirmed but database commit failed biz_id=%s oss_id=%s",
            biz_id,
            oss_id,
        )
        raise BusinessException(
            message="OSS 已确认但业务记录保存失败，需要运维对账",
            code=50020,
            status_code=500,
        ) from exc


def delete_oss_entity(db: Session, *, oss_id: str, deleter) -> None:
    try:
        deleter.delete(oss_id=oss_id)
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 对象删除失败",
            code=50221,
            status_code=502,
        ) from exc


def commit_after_oss_delete(db: Session, *, biz_id: int, oss_id: str) -> None:
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception(
            "oss deleted but database commit failed biz_id=%s oss_id=%s",
            biz_id,
            oss_id,
        )
        raise BusinessException(
            message="OSS 对象已删除但业务记录保存失败，需要运维对账",
            code=50021,
            status_code=500,
        ) from exc
