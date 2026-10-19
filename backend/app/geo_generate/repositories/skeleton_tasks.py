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

from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask

_TERMINAL_TASK_STATUSES = ("succeeded", "failed")
_NON_TERMINAL_TASK_STATUSES = ("pending", "running")


@dataclass(frozen=True, slots=True)
class ClaimedSkeletonTask:
    task_id: int
    run_id: int
    kind: Literal["classification", "combo", "run_analysis"]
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
    created = [SkeletonTask(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created


def insert_run_analysis_task(
    db: Session, *, run_id: int, tenant_id: int | None, now: datetime
) -> SkeletonTask:
    """创建 run 级整体分析 task（每 run 唯一）；flush 不 commit。

    重复插入由部分唯一索引 ``uq_geo_skeleton_task_run_analysis`` 拒绝；
    调用方须在自身事务内处理 IntegrityError 并整体回滚。
    """
    row = SkeletonTask(
        run_id=run_id,
        tenant_id=tenant_id,
        kind="run_analysis",
        normalized_domain="",
        article_type_code=None,
        article_subtype_code="",
        input_snapshot={
            "schema_version": 1,
            "run_id": run_id,
            "prompt_version": 1,
        },
        status="pending",
        # 对齐 combo：创建即可见 due 扫描（finalize 无首轮 dispatch 回调，
        # 补投完全依赖 reconciliation 的 due 扫描）
        next_dispatch_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def claim_run_analysis_task(
    db: Session,
    task_id: int,
    *,
    now: datetime,
    lease_expires_at: datetime,
    max_attempts: int,
) -> ClaimedSkeletonTask | None:
    """认领 run_analysis task：理由为空受模型阶段次数限制，理由非空不受限。

    SPEC §7.3：理由已保存后，过期 task 仍可认领以完成推送收尾；
    attempt_count 单调递增不归零。复用现有 CAS 字段与 fencing 语义。
    """
    task = db.get(SkeletonTask, task_id)
    if task is None or task.is_deleted or task.kind != "run_analysis":
        db.rollback()
        return None
    run = db.get(SkeletonAnalysisRun, int(task.run_id))
    reason_saved = bool(run is not None and not run.is_deleted
                        and (run.analysis_reason or "").strip())

    conditions = [
        SkeletonTask.id == task_id,
        SkeletonTask.kind == "run_analysis",
        SkeletonTask.status == "pending",
        SkeletonTask.is_deleted.is_(False),
    ]
    if not reason_saved:
        conditions.append(SkeletonTask.attempt_count < max_attempts)
    result = db.execute(
        update(SkeletonTask)
        .where(*conditions)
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
        db.rollback()
        return None
    db.flush()
    row = db.get(SkeletonTask, task_id)
    if row is None:
        return None
    db.refresh(row)
    return ClaimedSkeletonTask(
        task_id=task_id,
        run_id=int(row.run_id),
        kind="run_analysis",
        attempt_count=int(row.attempt_count),
    )


def is_current_run_analysis_attempt(
    db: Session, *, task_id: int, claimed_attempt: int, now: datetime
) -> bool:
    """fencing 检查：当前 running attempt 且 lease 未过期（推送/完成前短事务调用）。"""
    row = db.execute(
        select(SkeletonTask.id)
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.kind == "run_analysis",
            SkeletonTask.status == "running",
            SkeletonTask.attempt_count == claimed_attempt,
            SkeletonTask.lease_expires_at.is_not(None),
            SkeletonTask.lease_expires_at > now,
            SkeletonTask.is_deleted.is_(False),
        )
        .limit(1)
    ).scalar_one_or_none()
    return row is not None


def save_run_analysis_input(
    db: Session,
    *,
    task_id: int,
    claimed_attempt: int,
    snapshot: dict,
    now: datetime,
) -> bool:
    """fencing 保存不可变整体输入快照：当前 running attempt + 有效 lease 才写入。

    已有同类型快照时直接视为成功（恢复路径复用，不重写）。仅 flush 不 commit。
    """
    task = db.get(SkeletonTask, task_id)
    if task is None or task.is_deleted:
        return False
    existing = dict(task.input_snapshot or {})
    if existing.get("type") == "run_analysis_input" and "payload" in existing:
        return True
    if not is_current_run_analysis_attempt(
        db, task_id=task_id, claimed_attempt=claimed_attempt, now=now
    ):
        return False
    task.input_snapshot = snapshot
    db.flush()
    return True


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
