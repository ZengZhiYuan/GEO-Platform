"""号段记录初始化/校验、独立短事务领取与进程级健康状态。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.id_generator import (
    BIZ_TAG_GEO_FACT_V1,
    NAMESPACE_FACTOR,
    SEGMENT_SIZE,
    SegmentIdGenerator,
)
from app.models.base import _now_store_default
from app.models.id_segment import IdSegmentAllocation

_generator: SegmentIdGenerator | None = None
_session_factory: sessionmaker[Session] | Callable[[], Session] | None = None
_namespace: int | None = None
_init_error: str | None = None


def _namespace_bounds(namespace: int) -> tuple[int, int]:
    range_start = namespace * NAMESPACE_FACTOR
    range_end = range_start + NAMESPACE_FACTOR - 1
    return range_start, range_end


def _validate_row(row: IdSegmentAllocation, namespace: int) -> None:
    range_start, range_end = _namespace_bounds(namespace)
    if (
        row.namespace != namespace
        or row.range_start != range_start
        or row.range_end != range_end
        or row.segment_size != SEGMENT_SIZE
        or row.biz_tag != BIZ_TAG_GEO_FACT_V1
    ):
        raise RuntimeError(
            "id segment namespace range mismatch with configured ID_SEGMENT_NAMESPACE"
        )


def ensure_id_segment_row(
    session: Session,
    *,
    namespace: int,
) -> IdSegmentAllocation:
    """创建或校验当前命名空间的 geo_fact_v1 号段记录。"""
    range_start, range_end = _namespace_bounds(namespace)
    values = {
        "biz_tag": BIZ_TAG_GEO_FACT_V1,
        "namespace": namespace,
        "range_start": range_start,
        "range_end": range_end,
        "next_value": range_start,
        "segment_size": SEGMENT_SIZE,
        "version": 0,
        "updated_at": _now_store_default(),
    }
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        stmt = postgresql_insert(IdSegmentAllocation).values(**values)
    elif dialect_name == "sqlite":
        stmt = sqlite_insert(IdSegmentAllocation).values(**values)
    else:
        raise RuntimeError(f"unsupported id segment database dialect: {dialect_name}")
    session.execute(
        stmt.on_conflict_do_nothing(
            index_elements=[
                IdSegmentAllocation.biz_tag,
                IdSegmentAllocation.namespace,
            ]
        )
    )
    row = session.execute(
        select(IdSegmentAllocation).where(
            IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
            IdSegmentAllocation.namespace == namespace,
        )
    ).scalar_one()
    _validate_row(row, namespace)
    return row


def reserve_segment(
    session_factory: sessionmaker[Session] | Callable[[], Session],
    *,
    namespace: int,
) -> tuple[int, int]:
    """独立同步短事务原子领取一段；提交后才返回号段边界。"""
    session = session_factory()
    try:
        stmt = (
            update(IdSegmentAllocation)
            .where(
                IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                IdSegmentAllocation.namespace == namespace,
                (
                    IdSegmentAllocation.next_value
                    + IdSegmentAllocation.segment_size
                    - 1
                )
                <= IdSegmentAllocation.range_end,
            )
            .values(
                next_value=(
                    IdSegmentAllocation.next_value + IdSegmentAllocation.segment_size
                ),
                version=IdSegmentAllocation.version + 1,
                updated_at=_now_store_default(),
            )
            .returning(
                IdSegmentAllocation.next_value - IdSegmentAllocation.segment_size,
                IdSegmentAllocation.next_value - 1,
            )
        )
        result = session.execute(stmt)
        row = result.fetchone()
        result.close()
        if row is None:
            existing = session.execute(
                select(IdSegmentAllocation).where(
                    IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                    IdSegmentAllocation.namespace == namespace,
                )
            ).scalar_one_or_none()
            if existing is None:
                raise RuntimeError("id segment row missing")
            _validate_row(existing, namespace)
            raise RuntimeError("id segment exhausted")
        segment_start, segment_end = int(row[0]), int(row[1])
        session.commit()
        return segment_start, segment_end
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def initialize_id_generator(
    session_factory: sessionmaker[Session] | Callable[[], Session],
    *,
    namespace: int | None = None,
) -> SegmentIdGenerator:
    """校验/创建号段行并安装进程级同步生成器。"""
    global _generator, _session_factory, _namespace, _init_error

    if namespace is None:
        from app.core.config import get_settings

        namespace = get_settings().ID_SEGMENT_NAMESPACE

    session = session_factory()
    try:
        ensure_id_segment_row(session, namespace=namespace)
        session.commit()
        _init_error = None
    except Exception as exc:
        session.rollback()
        _generator = None
        _session_factory = None
        _namespace = namespace
        _init_error = str(exc)
        raise
    finally:
        session.close()

    generator = SegmentIdGenerator(
        namespace=namespace,
        session_factory=session_factory,
    )
    _generator = generator
    _session_factory = session_factory
    _namespace = namespace
    return generator


def get_id_generator() -> SegmentIdGenerator:
    if _generator is None:
        raise RuntimeError("id generator not initialized")
    return _generator


def shutdown_id_generator() -> None:
    global _generator, _session_factory, _namespace, _init_error
    _generator = None
    _session_factory = None
    _namespace = None
    _init_error = None


def next_segment_id() -> int:
    return get_id_generator().next_id()


def next_segment_ids(count: int) -> list[int]:
    return get_id_generator().next_ids(count)


def id_generator_health() -> dict[str, object]:
    """返回 ready / degraded / not_ready 健康摘要。"""
    payload: dict[str, Any] = {
        "biz_tag": BIZ_TAG_GEO_FACT_V1,
        "namespace": _namespace,
        "segment_size": SEGMENT_SIZE,
    }
    if _init_error is not None:
        payload["status"] = "not_ready"
        payload["reason"] = _init_error
        return payload
    if _generator is None:
        payload["status"] = "not_ready"
        payload["reason"] = "not initialized"
        return payload

    payload["namespace"] = _generator.namespace
    payload["remaining_local"] = _generator.remaining_local
    if _generator.exhausted and _generator.remaining_local <= 0:
        payload["status"] = "not_ready"
        payload["reason"] = "exhausted"
        return payload

    if not _probe_segment_store():
        if _generator.remaining_local > 0:
            payload["status"] = "degraded"
            payload["reason"] = "database unavailable"
            return payload
        payload["status"] = "not_ready"
        payload["reason"] = "database unavailable"
        return payload

    payload["status"] = "ready"
    return payload


def _probe_segment_store() -> bool:
    """轻量探测号段存储是否仍可访问；失败不抛出。"""
    if _session_factory is None:
        return False
    session: Session | None = None
    try:
        session = _session_factory()
        session.execute(
            select(IdSegmentAllocation.biz_tag).where(
                IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                IdSegmentAllocation.namespace == (_namespace or _generator.namespace),
            ).limit(1)
        )
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        if session is not None:
            session.close()
