"""骨架分析 reconciliation：补投、lease 回收、stale Planner、计数修复、遗漏 finalize。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, exists, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.classification_execution import (
    persist_lease_exhausted_failure as persist_expired_classification,
)
from app.geo_generate.services.skeleton.combo_execution import (
    persist_lease_exhausted_failure as persist_expired_combo,
)
from app.geo_generate.services.skeleton.run_analysis_execution import (
    persist_lease_exhausted_failure as persist_expired_run_analysis,
)

logger = logging.getLogger(__name__)

_DEFAULT_TASK_MAX_ATTEMPTS = 2
_STALE_PLANNER_SECONDS = 300


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    dispatched: int = 0
    reset_expired: int = 0
    failed_expired: int = 0
    planners_dispatched: int = 0
    counters_repaired: int = 0
    runs_finalized: int = 0


def _settings_int(name: str, default: int) -> int:
    raw = getattr(get_settings(), name, default)
    return default if raw is None else int(raw)


def _max_attempts() -> int:
    return _settings_int(
        "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS", _DEFAULT_TASK_MAX_ATTEMPTS
    )


def _open(session_factory: Callable[[], Session]) -> Session:
    return session_factory()


def _scan_expired(
    session_factory: Callable[[], Session], *, now: datetime, limit: int
) -> list[tuple[int, str, int]]:
    db = _open(session_factory)
    try:
        rows = tasks_repo.list_expired_running(db, now=now, limit=limit)
        return [(int(row.id), str(row.kind), int(row.attempt_count)) for row in rows]
    finally:
        db.close()


def _run_analysis_reason_saved(
    session_factory: Callable[[], Session], task_id: int
) -> bool:
    """run_analysis 过期恢复分支前置检查：run 上理由已保存时禁止按次数失败。"""
    db = _open(session_factory)
    try:
        row = db.execute(
            select(SkeletonAnalysisRun.analysis_reason)
            .join(
                SkeletonTask,
                SkeletonTask.run_id == SkeletonAnalysisRun.id,
            )
            .where(SkeletonTask.id == task_id)
            .limit(1)
        ).scalar_one_or_none()
        return bool((row or "").strip())
    finally:
        db.close()


def _scan_due(
    session_factory: Callable[[], Session], *, now: datetime, limit: int
) -> list[int]:
    db = _open(session_factory)
    try:
        rows = tasks_repo.list_due_dispatch(db, now=now, limit=limit)
        return [int(row.id) for row in rows]
    finally:
        db.close()


def _scan_pending_without_tasks(
    session_factory: Callable[[], Session], *, limit: int
) -> list[tuple[int, datetime | None]]:
    has_task = exists(
        select(SkeletonTask.id).where(
            SkeletonTask.run_id == SkeletonAnalysisRun.id,
            SkeletonTask.is_deleted.is_(False),
        )
    )
    db = _open(session_factory)
    try:
        rows = db.execute(
            select(SkeletonAnalysisRun.id, SkeletonAnalysisRun.started_at)
            .where(
                SkeletonAnalysisRun.status == "pending",
                SkeletonAnalysisRun.is_deleted.is_(False),
                ~has_task,
            )
            .order_by(SkeletonAnalysisRun.id.asc())
            .limit(limit)
        ).all()
        return [(int(run_id), started_at) for run_id, started_at in rows]
    finally:
        db.close()


def _scan_running_run_ids(
    session_factory: Callable[[], Session], *, limit: int
) -> list[int]:
    db = _open(session_factory)
    try:
        rows = db.execute(
            select(SkeletonAnalysisRun.id)
            .where(
                SkeletonAnalysisRun.status == "running",
                SkeletonAnalysisRun.is_deleted.is_(False),
            )
            .order_by(SkeletonAnalysisRun.id.asc())
            .limit(limit)
        ).scalars()
        return [int(run_id) for run_id in rows]
    finally:
        db.close()


def _reset_expired(
    session_factory: Callable[[], Session], task_id: int, *, now: datetime
) -> bool:
    db = _open(session_factory)
    try:
        ok = tasks_repo.reset_expired_to_pending(db, task_id, now=now)
        if ok:
            db.commit()
        else:
            db.rollback()
        return ok
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _clear_stale_started_at(
    session_factory: Callable[[], Session], run_id: int, *, cutoff: datetime
) -> bool:
    db = _open(session_factory)
    try:
        ok = skeleton_repo.clear_stale_planner_started_at(
            db, run_id=run_id, cutoff=cutoff
        )
        if ok:
            db.commit()
        else:
            db.rollback()
        return ok
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _compute_counters(db: Session, run_id: int) -> dict[str, int]:
    fetch_succeeded, fetch_failed, classified, failed = db.execute(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (SkeletonUrlClassification.fetch_status == "succeeded", 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (SkeletonUrlClassification.fetch_status == "failed", 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (SkeletonUrlClassification.article_type_code.is_not(None), 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (SkeletonUrlClassification.article_type_code.is_(None), 1),
                        else_=0,
                    )
                ),
                0,
            ),
        ).where(
            SkeletonUrlClassification.run_id == run_id,
            SkeletonUrlClassification.is_deleted.is_(False),
        )
    ).one()
    combo_total = int(
        db.execute(
            select(func.count())
            .select_from(SkeletonTask)
            .where(
                SkeletonTask.run_id == run_id,
                SkeletonTask.kind == "combo",
                SkeletonTask.is_deleted.is_(False),
            )
        ).scalar_one()
        or 0
    )
    combo_failed = int(
        db.execute(
            select(func.count())
            .select_from(SkeletonTask)
            .where(
                SkeletonTask.run_id == run_id,
                SkeletonTask.kind == "combo",
                SkeletonTask.status == "failed",
                SkeletonTask.is_deleted.is_(False),
            )
        ).scalar_one()
        or 0
    )
    # combo succeeded/skipped 通过 skeleton_task_id JOIN task 过滤 run，
    # 不再从 guide 上已删除的 run_id 读取。
    succeeded, skipped = db.execute(
        select(
            func.coalesce(
                func.sum(case((SkeletonArticleGuide.status == "succeeded", 1), else_=0)),
                0,
            ),
            func.coalesce(
                func.sum(case((SkeletonArticleGuide.status == "skipped", 1), else_=0)),
                0,
            ),
        )
        .join(
            SkeletonTask,
            SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
        )
        .where(
            SkeletonTask.run_id == run_id,
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
            SkeletonArticleGuide.is_deleted.is_(False),
        )
    ).one()
    return {
        "url_fetch_succeeded": int(fetch_succeeded or 0),
        "url_fetch_failed": int(fetch_failed or 0),
        "url_classified": int(classified or 0),
        "url_classification_failed": int(failed or 0),
        "combo_total": combo_total,
        "combo_succeeded": int(succeeded or 0),
        "combo_skipped": int(skipped or 0),
        "combo_failed": combo_failed,
    }


def _validate_run_integrity(db: Session, run_id: int) -> tuple[str, ...]:
    """只读逻辑关联检查：返回受控错误 code，不自动修复关联。

    覆盖 SPEC §8.3：succeeded task 缺 guide、failed task 挂 guide、
    task 与 run 租户不一致、guide 与 task 租户不一致、guide 指向非 combo task。
    """
    issues: list[str] = []
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is None or run.is_deleted:
        return tuple(issues)
    run_tenant = run.tenant_id
    rows = db.execute(
        select(
            SkeletonTask.id,
            SkeletonTask.status,
            SkeletonTask.tenant_id,
            SkeletonArticleGuide.id,
            SkeletonArticleGuide.tenant_id,
        )
        .outerjoin(
            SkeletonArticleGuide,
            SkeletonArticleGuide.skeleton_task_id == SkeletonTask.id,
        )
        .where(
            SkeletonTask.run_id == run_id,
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
        )
    ).all()
    for task_id, task_status, task_tenant, guide_id, guide_tenant in rows:
        if task_status == "succeeded" and guide_id is None:
            issues.append("succeeded_task_without_guide")
        if task_status == "failed" and guide_id is not None:
            issues.append("failed_task_with_guide")
        if run_tenant is not None and task_tenant is not None and run_tenant != task_tenant:
            issues.append("tenant_mismatch")
        if (
            guide_id is not None
            and task_tenant is not None
            and guide_tenant is not None
            and task_tenant != guide_tenant
        ):
            issues.append("guide_task_tenant_mismatch")

    guide_rows = db.execute(
        select(SkeletonArticleGuide.id, SkeletonTask.kind)
        .join(
            SkeletonTask,
            SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
        )
        .where(
            SkeletonTask.run_id == run_id,
            SkeletonArticleGuide.is_deleted.is_(False),
        )
    ).all()
    for _guide_id, task_kind in guide_rows:
        if task_kind != "combo":
            issues.append("guide_task_not_combo")
    return tuple(issues)


def _count_orphan_guides(db: Session) -> int:
    """guide 指向不存在或已软删除 task 的数量（全局扫描，只统计不修复）。"""
    stmt = (
        select(func.count())
        .select_from(SkeletonArticleGuide)
        .outerjoin(
            SkeletonTask,
            (SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id)
            & (SkeletonTask.is_deleted.is_(False)),
        )
        .where(
            SkeletonTask.id.is_(None),
            SkeletonArticleGuide.is_deleted.is_(False),
        )
    )
    return int(db.execute(stmt).scalar_one() or 0)


def _count_orphan_tasks(db: Session) -> int:
    """task 指向不存在或已软删除 run 的数量（全局扫描，只统计不修复）。"""
    stmt = (
        select(func.count())
        .select_from(SkeletonTask)
        .outerjoin(
            SkeletonAnalysisRun,
            (SkeletonAnalysisRun.id == SkeletonTask.run_id)
            & (SkeletonAnalysisRun.is_deleted.is_(False)),
        )
        .where(
            SkeletonTask.is_deleted.is_(False),
            SkeletonAnalysisRun.id.is_(None),
        )
    )
    return int(db.execute(stmt).scalar_one() or 0)


def _counters_differ(run: SkeletonAnalysisRun, counters: dict[str, int]) -> bool:
    return (
        int(run.url_fetch_succeeded) != counters["url_fetch_succeeded"]
        or int(run.url_fetch_failed) != counters["url_fetch_failed"]
        or int(run.url_classified) != counters["url_classified"]
        or int(run.url_classification_failed) != counters["url_classification_failed"]
        or int(run.combo_total) != counters["combo_total"]
        or int(run.combo_succeeded) != counters["combo_succeeded"]
        or int(run.combo_skipped) != counters["combo_skipped"]
        or int(run.combo_failed) != counters["combo_failed"]
    )


def _repair_and_finalize(
    session_factory: Callable[[], Session], run_id: int, *, now: datetime
) -> tuple[bool, bool]:
    db = _open(session_factory)
    try:
        run = db.execute(
            select(SkeletonAnalysisRun).where(
                SkeletonAnalysisRun.id == run_id,
                SkeletonAnalysisRun.status == "running",
                SkeletonAnalysisRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            db.rollback()
            return False, False
        issues = _validate_run_integrity(db, run_id)
        if issues:
            logger.error(
                "[skeleton_reconciliation] integrity violation run_id=%s issues=%s",
                run_id,
                list(issues),
            )
            db.rollback()
            return False, False
        counters = _compute_counters(db, run_id)
        repaired = False
        if _counters_differ(run, counters):
            expected = {
                "url_fetch_succeeded": int(run.url_fetch_succeeded),
                "url_fetch_failed": int(run.url_fetch_failed),
                "url_classified": int(run.url_classified),
                "url_classification_failed": int(run.url_classification_failed),
                "combo_total": int(run.combo_total),
                "combo_succeeded": int(run.combo_succeeded),
                "combo_skipped": int(run.combo_skipped),
                "combo_failed": int(run.combo_failed),
            }
            if not skeleton_repo.replace_running_counters(
                db, run_id=run_id, counters=counters, expected=expected
            ):
                db.rollback()
                return False, False
            repaired = True
        terminal = skeleton_repo.try_finalize_run(db, run_id=run_id, now=now)
        db.commit()
        # 兜底路径同样触发周配置推送（commit 后；failed 记录不阻断重试）
        week_push.maybe_push_after_finalize(db, run_id=run_id, terminal=terminal, now=now)
        return repaired, terminal is not None
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def reconcile_skeleton_tasks(
    session_factory: Callable[[], Session],
    *,
    now: datetime,
    dispatch_tasks: Callable[[Sequence[int]], None],
    dispatch_planner: Callable[[int], None],
    task_limit: int,
    run_limit: int,
) -> ReconciliationResult:
    dispatched = 0
    reset_expired = 0
    failed_expired = 0
    planners_dispatched = 0
    counters_repaired = 0
    runs_finalized = 0
    max_attempts = _max_attempts()

    for task_id, kind, attempt_count in _scan_expired(
        session_factory, now=now, limit=task_limit
    ):
        try:
            if attempt_count < max_attempts:
                if _reset_expired(session_factory, task_id, now=now):
                    reset_expired += 1
                continue
            if kind == "run_analysis" and _run_analysis_reason_saved(
                session_factory, task_id
            ):
                # 理由已保存：恢复收尾路径不受模型阶段次数限制，
                # 回 pending 由 due 扫描补投完成推送，禁止按次数耗尽失败
                if _reset_expired(session_factory, task_id, now=now):
                    reset_expired += 1
                continue
            if kind == "classification":
                ok = persist_expired_classification(
                    session_factory, task_id, now=now
                )
            elif kind == "combo":
                ok = persist_expired_combo(session_factory, task_id, now=now)
            elif kind == "run_analysis":
                ok = persist_expired_run_analysis(session_factory, task_id, now=now)
            else:
                ok = False
            if ok:
                failed_expired += 1
        except Exception:
            logger.exception("[骨架分析] reconciliation 过期 task 处理失败 task_id=%s", task_id)

    due_ids = _scan_due(session_factory, now=now, limit=task_limit)
    if due_ids:
        try:
            dispatch_tasks(due_ids)
            dispatched += len(due_ids)
        except Exception:
            logger.exception("[骨架分析] reconciliation 补投失败 task_ids=%s", due_ids)

    cutoff = now - timedelta(seconds=_STALE_PLANNER_SECONDS)
    pending_runs = _scan_pending_without_tasks(session_factory, limit=run_limit)
    for run_id, started_at in pending_runs:
        try:
            if started_at is None:
                dispatch_planner(run_id)
                planners_dispatched += 1
                continue
            if started_at > cutoff:
                continue
            if not _clear_stale_started_at(session_factory, run_id, cutoff=cutoff):
                continue
            dispatch_planner(run_id)
            planners_dispatched += 1
        except Exception:
            logger.exception("[骨架分析] reconciliation Planner 补投失败 run_id=%s", run_id)

    for run_id in _scan_running_run_ids(session_factory, limit=run_limit):
        try:
            repaired, finalized = _repair_and_finalize(
                session_factory, run_id, now=now
            )
            if repaired:
                counters_repaired += 1
            if finalized:
                runs_finalized += 1
        except Exception:
            logger.exception("[骨架分析] reconciliation 父 run 修复失败 run_id=%s", run_id)

    # 全局孤立关联扫描：只记录数量，不基于旧三列猜测修复。
    db = _open(session_factory)
    try:
        orphan_guides = _count_orphan_guides(db)
        orphan_tasks = _count_orphan_tasks(db)
    finally:
        db.close()
    if orphan_guides or orphan_tasks:
        logger.warning(
            "[骨架分析] reconciliation 孤立关联 orphan_guides=%s orphan_tasks=%s",
            orphan_guides,
            orphan_tasks,
        )

    return ReconciliationResult(
        dispatched=dispatched,
        reset_expired=reset_expired,
        failed_expired=failed_expired,
        planners_dispatched=planners_dispatched,
        counters_repaired=counters_repaired,
        runs_finalized=runs_finalized,
    )


__all__ = ["ReconciliationResult", "reconcile_skeleton_tasks"]
