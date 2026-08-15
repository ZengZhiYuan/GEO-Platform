"""优化分析批次仓储。"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.geo_generate.models import OptimizationAnalysis

_NON_FAILED_STATUSES = ("pending", "running", "succeeded")


def _not_deleted():
    return OptimizationAnalysis.is_deleted.is_(False)


def has_non_failed_analysis_in_week(
    db: Session,
    *,
    project_id: int,
    week_start: datetime,
) -> bool:
    """本周窗口内是否已有 pending/running/succeeded 未删除批次。"""
    exists = db.execute(
        select(OptimizationAnalysis.id)
        .where(
            OptimizationAnalysis.project_id == project_id,
            OptimizationAnalysis.period_end >= week_start,
            OptimizationAnalysis.status.in_(_NON_FAILED_STATUSES),
            _not_deleted(),
        )
        .limit(1)
    ).scalar_one_or_none()
    return exists is not None


def try_advisory_week_lock(
    db: Session,
    *,
    project_id: int,
    week_key: str,
) -> bool:
    """PG 下对 (project_id, week_key) 尝试事务级 advisory lock；非 PG 恒 True。"""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return True
    raw = f"opt-analysis:{int(project_id)}:{week_key}"
    lock_key = int.from_bytes(
        hashlib.sha256(raw.encode("utf-8")).digest()[:8],
        "big",
    ) & 0x7FFFFFFFFFFFFFFF
    return bool(
        db.execute(
            text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
            {"lock_key": lock_key},
        ).scalar()
    )


def get_by_id(
    db: Session,
    analysis_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    stmt = select(OptimizationAnalysis).where(
        OptimizationAnalysis.id == analysis_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(OptimizationAnalysis.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def create_analysis(db: Session, **fields) -> OptimizationAnalysis:
    row = OptimizationAnalysis(**fields)
    db.add(row)
    db.flush()
    return row


def update_analysis_fields(
    db: Session, analysis: OptimizationAnalysis, **fields
) -> OptimizationAnalysis:
    for key, value in fields.items():
        setattr(analysis, key, value)
    db.add(analysis)
    db.flush()
    return analysis


def claim_pending_analysis(
    db: Session,
    analysis_id: int,
    *,
    started_at: datetime,
) -> OptimizationAnalysis | None:
    """条件认领 pending → running；影响 0 行返回 None。"""
    result = db.execute(
        update(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.id == analysis_id,
            OptimizationAnalysis.status == "pending",
            _not_deleted(),
        )
        .values(status="running", started_at=started_at)
    )
    if int(result.rowcount or 0) == 0:
        return None
    db.flush()
    return get_by_id(db, analysis_id)


def fail_pending_analysis(
    db: Session,
    analysis_id: int,
    *,
    error_summary: dict,
    completed_at: datetime,
) -> bool:
    """条件置 failed：仅当 status='pending' 时更新；影响 0 行返回 False。

    用于投递失败收尾：pending 行可能已提交，需撤销为 failed；但消息也可能
    已入队并被 analyze actor 认领（pending→running），故用 compare-and-set
    只在仍为 pending 时置 failed，避免踩踏 actor 的处理结果。
    """
    result = db.execute(
        update(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.id == analysis_id,
            OptimizationAnalysis.status == "pending",
            _not_deleted(),
        )
        .values(
            status="failed",
            error_summary=error_summary,
            completed_at=completed_at,
        )
    )
    if int(result.rowcount or 0) == 0:
        return False
    db.flush()
    return True


def finalize_analysis_guarded(
    db: Session,
    analysis_id: int,
    *,
    expected_started_at: datetime,
    status: str,
    **fields: Any,
) -> bool:
    """条件终态写（CAS）：仅当批次仍由本次认领持有（status='running' 且
    started_at 与认领时一致）时更新终态字段。返回是否实际写入。

    长时间 await 后其他执行者可能已停止/回收/改写该批次；命中条件失败时
    不得覆盖新终态，调用方必须回滚本次业务写入（SPEC §8.1 终态守卫）。
    """
    result = db.execute(
        update(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.id == analysis_id,
            OptimizationAnalysis.status == "running",
            OptimizationAnalysis.started_at == expected_started_at,
            _not_deleted(),
        )
        .values(status=status, **fields)
    )
    if int(result.rowcount or 0) == 0:
        return False
    db.flush()
    return True


def get_latest_succeeded(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    stmt = (
        select(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.project_id == project_id,
            OptimizationAnalysis.status == "succeeded",
            _not_deleted(),
        )
        .order_by(
            OptimizationAnalysis.period_end.desc(),
            OptimizationAnalysis.completed_at.desc(),
            OptimizationAnalysis.id.desc(),
        )
        .limit(1)
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def get_latest_analysis(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    """项目最新未软删批次（任意状态），按创建时间与 id 取最新。"""
    stmt = (
        select(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.project_id == project_id,
            _not_deleted(),
        )
        .order_by(
            OptimizationAnalysis.created_at.desc(),
            OptimizationAnalysis.id.desc(),
        )
        .limit(1)
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def get_in_progress_analysis(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    """同项目未删除且 status∈{pending,running} 的最新一条（created_at desc, id desc）。"""
    stmt = (
        select(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.project_id == project_id,
            OptimizationAnalysis.status.in_(("pending", "running")),
            _not_deleted(),
        )
        .order_by(
            OptimizationAnalysis.created_at.desc(),
            OptimizationAnalysis.id.desc(),
        )
        .limit(1)
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_analyses(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[OptimizationAnalysis], int]:
    filters = [
        OptimizationAnalysis.project_id == project_id,
        _not_deleted(),
    ]
    if tenant_id is not None:
        filters.append(OptimizationAnalysis.tenant_id == tenant_id)
    if status is not None:
        filters.append(OptimizationAnalysis.status == status)

    total = db.execute(
        select(func.count()).select_from(OptimizationAnalysis).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(OptimizationAnalysis)
            .where(*filters)
            .order_by(
                OptimizationAnalysis.period_end.desc(),
                OptimizationAnalysis.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)
