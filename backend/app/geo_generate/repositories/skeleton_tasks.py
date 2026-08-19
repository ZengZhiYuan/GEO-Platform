"""骨架分析子任务仓储：分类/组合 task 认领、分发台账与扫描。

所有函数仅 flush，不 commit；短事务边界由调用方控制。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.geo_generate.models import SkeletonTask

_TERMINAL_TASK_STATUSES = ("succeeded", "failed")
_NON_TERMINAL_TASK_STATUSES = ("pending", "running")


@dataclass(frozen=True, slots=True)
class ClaimedSkeletonTask:
    task_id: int
    run_id: int
    kind: Literal["classification", "combo"]
    attempt_count: int


def create_classification_tasks(
    db: Session, rows: Sequence[dict]
) -> list[SkeletonTask]:
    created = [SkeletonTask(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created


def get_by_id(db: Session, task_id: int) -> SkeletonTask | None:
    return db.get(SkeletonTask, task_id)


def claim_pending_task(
    db: Session,
    task_id: int,
    *,
    kind: Literal["classification", "combo"],
    now: datetime,
    lease_expires_at: datetime,
    max_attempts: int,
) -> ClaimedSkeletonTask | None:
    """条件认领 pending → running；SQLite 走 rowcount 后再 SELECT。"""
    result = db.execute(
        update(SkeletonTask)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.kind == kind,
            SkeletonTask.status == "pending",
            SkeletonTask.attempt_count < max_attempts,
            SkeletonTask.is_deleted.is_(False),
        )
        .values(
            status="running",
            attempt_count=SkeletonTask.attempt_count + 1,
            lease_expires_at=lease_expires_at,
            next_dispatch_at=None,
            error_summary=None,
            started_at=func.coalesce(SkeletonTask.started_at, now),
        )
    )
    if int(result.rowcount or 0) != 1:
        db.flush()
        return None
    db.flush()
    row = db.get(SkeletonTask, task_id)
    if row is None:
        return None
    db.refresh(row)
    return ClaimedSkeletonTask(
        task_id=task_id,
        run_id=int(row.run_id),
        kind=kind,
        attempt_count=int(row.attempt_count),
    )


def complete_running_attempt(
    db: Session,
    task_id: int,
    *,
    claimed_attempt: int,
    status: Literal["succeeded", "failed"],
    now: datetime,
    error_summary: dict | None = None,
) -> bool:
    """fencing：仅当前 running 尝试可转入终态；影响 0 行表示迟到 attempt。"""
    result = db.execute(
        update(SkeletonTask)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.status == "running",
            SkeletonTask.attempt_count == claimed_attempt,
            SkeletonTask.is_deleted.is_(False),
        )
        .values(
            status=status,
            completed_at=now,
            lease_expires_at=None,
            next_dispatch_at=None,
            error_summary=error_summary if status == "failed" else None,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def insert_combo_tasks(db: Session, rows: Sequence[dict]) -> list[SkeletonTask]:
    # 兼容历史调用方；新清单始终显式携带 dimension。
    normalized_rows = []
    for fields in rows:
        item = dict(fields)
        item.setdefault("analysis_dimension", "source_type")
        normalized_rows.append(item)
    created = [SkeletonTask(**fields) for fields in normalized_rows]
    db.add_all(created)
    db.flush()
    return created


def list_due_dispatch(
    db: Session, *, now: datetime, limit: int
) -> list[SkeletonTask]:
    stmt = (
        select(SkeletonTask)
        .where(
            SkeletonTask.status == "pending",
            SkeletonTask.next_dispatch_at.is_not(None),
            SkeletonTask.next_dispatch_at <= now,
            SkeletonTask.is_deleted.is_(False),
        )
        .order_by(SkeletonTask.next_dispatch_at.asc(), SkeletonTask.id.asc())
        .limit(limit)
    )
    return list(db.execute(stmt).scalars().all())


def list_expired_running(
    db: Session, *, now: datetime, limit: int
) -> list[SkeletonTask]:
    stmt = (
        select(SkeletonTask)
        .where(
            SkeletonTask.status == "running",
            SkeletonTask.lease_expires_at.is_not(None),
            SkeletonTask.lease_expires_at <= now,
            SkeletonTask.is_deleted.is_(False),
        )
        .order_by(SkeletonTask.lease_expires_at.asc(), SkeletonTask.id.asc())
        .limit(limit)
    )
    return list(db.execute(stmt).scalars().all())


def record_dispatch_result(
    db: Session,
    task_id: int,
    *,
    sent: bool,
    at: datetime,
    next_dispatch_at: datetime,
    error_summary: dict | None,
) -> bool:
    """send 返回后写分发台账；成功覆盖 dispatched_at 并清摘要，失败保留最近确认时间。"""
    values: dict[str, Any] = {
        "dispatch_attempt_count": SkeletonTask.dispatch_attempt_count + 1,
        "next_dispatch_at": next_dispatch_at,
    }
    if sent:
        values["dispatched_at"] = at
        values["error_summary"] = None
    else:
        values["error_summary"] = error_summary
    result = db.execute(
        update(SkeletonTask)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.is_deleted.is_(False),
        )
        .values(**values)
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def reset_expired_to_pending(
    db: Session, task_id: int, *, now: datetime
) -> bool:
    """过期 running CAS 回 pending，清 lease/dispatched_at，next_dispatch_at=now。"""
    result = db.execute(
        update(SkeletonTask)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.status == "running",
            SkeletonTask.lease_expires_at.is_not(None),
            SkeletonTask.lease_expires_at <= now,
            SkeletonTask.is_deleted.is_(False),
        )
        .values(
            status="pending",
            lease_expires_at=None,
            dispatched_at=None,
            next_dispatch_at=now,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def fail_expired_task(
    db: Session, task_id: int, *, now: datetime, error_summary: dict
) -> bool:
    """过期 running CAS 为 failed，写入完成时间与失败摘要。"""
    result = db.execute(
        update(SkeletonTask)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.status == "running",
            SkeletonTask.lease_expires_at.is_not(None),
            SkeletonTask.lease_expires_at <= now,
            SkeletonTask.is_deleted.is_(False),
        )
        .values(
            status="failed",
            completed_at=now,
            error_summary=error_summary,
            lease_expires_at=None,
            next_dispatch_at=None,
        )
    )
    db.flush()
    return int(result.rowcount or 0) == 1


def has_non_terminal_classification(db: Session, *, run_id: int) -> bool:
    stmt = (
        select(SkeletonTask.id)
        .where(
            SkeletonTask.run_id == run_id,
            SkeletonTask.kind == "classification",
            SkeletonTask.status.in_(_NON_TERMINAL_TASK_STATUSES),
            SkeletonTask.is_deleted.is_(False),
        )
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none() is not None


def aggregate_terminal_counts(
    db: Session, *, run_id: int
) -> tuple[int, int, int, int]:
    """返回 (classification_succeeded, classification_failed, combo_succeeded_or_skipped, combo_failed)。"""
    rows = db.execute(
        select(SkeletonTask.kind, SkeletonTask.status, func.count())
        .where(
            SkeletonTask.run_id == run_id,
            SkeletonTask.is_deleted.is_(False),
            SkeletonTask.status.in_(_TERMINAL_TASK_STATUSES),
        )
        .group_by(SkeletonTask.kind, SkeletonTask.status)
    ).all()
    classification_succeeded = 0
    classification_failed = 0
    combo_succeeded_or_skipped = 0
    combo_failed = 0
    for kind, status, count in rows:
        n = int(count)
        if kind == "classification" and status == "succeeded":
            classification_succeeded = n
        elif kind == "classification" and status == "failed":
            classification_failed = n
        elif kind == "combo" and status == "succeeded":
            combo_succeeded_or_skipped = n
        elif kind == "combo" and status == "failed":
            combo_failed = n
    return (
        classification_succeeded,
        classification_failed,
        combo_succeeded_or_skipped,
        combo_failed,
    )
