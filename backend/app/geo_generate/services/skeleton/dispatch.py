"""骨架分析 send-then-confirm 分发：broker send 在写事务外，按 kind 路由。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timezone import now_store
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary

logger = logging.getLogger(__name__)

_DISPATCH_RETRY_SECONDS = 60
_DEFAULT_CLASSIFY_LEASE_SECONDS = 1200
_DEFAULT_COMBO_LEASE_SECONDS = 2100


@dataclass(frozen=True, slots=True)
class DispatchResult:
    sent: int = 0
    failed: int = 0
    skipped: int = 0


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _lease_seconds(kind: str, settings: Any) -> int:
    if kind == "classification":
        raw = getattr(
            settings,
            "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS",
            _DEFAULT_CLASSIFY_LEASE_SECONDS,
        )
        return (
            _DEFAULT_CLASSIFY_LEASE_SECONDS if raw is None else int(raw)
        )
    raw = getattr(
        settings,
        "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS",
        _DEFAULT_COMBO_LEASE_SECONDS,
    )
    return _DEFAULT_COMBO_LEASE_SECONDS if raw is None else int(raw)


def _load_kind(
    session_factory: Callable[[], Session], task_id: int
) -> str | None:
    db = session_factory()
    try:
        row = tasks_repo.get_by_id(db, task_id)
        if row is None or row.is_deleted:
            return None
        return str(row.kind)
    finally:
        db.close()


def _confirm_dispatch(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    kind: str,
    sent: bool,
    exc: BaseException | None,
    settings: Any,
) -> None:
    now = now_store()
    if sent:
        next_dispatch_at = now + timedelta(seconds=_lease_seconds(kind, settings))
        summary = None
    else:
        next_dispatch_at = now + timedelta(seconds=_DISPATCH_RETRY_SECONDS)
        summary = build_error_summary(
            message="dispatch_failed",
            stage="dispatch",
            exc=exc,
        )
    db = session_factory()
    try:
        tasks_repo.record_dispatch_result(
            db,
            task_id,
            sent=sent,
            at=now,
            next_dispatch_at=next_dispatch_at,
            error_summary=summary,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def dispatch_task_ids(
    session_factory: Callable[[], Session],
    task_ids: Sequence[int],
    *,
    send_classification: Callable[[int], None],
    send_combo: Callable[[int], None],
    send_run_analysis: Callable[[int], None] | None = None,
    settings: Any | None = None,
) -> DispatchResult:
    """逐条 send，成功后再写 dispatched_at；单条失败不终止整批。

    ``send_run_analysis`` 缺失时 run_analysis task 保留 pending 并记跳过，
    由现有 reconciliation due 扫描在后续周期补投（旧调用方保持兼容）。
    """
    cfg = settings if settings is not None else get_settings()
    sent = 0
    failed = 0
    skipped = 0
    for raw_id in task_ids:
        if not _is_positive_int(raw_id):
            skipped += 1
            continue
        task_id = int(raw_id)
        try:
            kind = _load_kind(session_factory, task_id)
            if kind == "classification":
                send_fn = send_classification
            elif kind == "combo":
                send_fn = send_combo
            elif kind == "run_analysis" and send_run_analysis is not None:
                send_fn = send_run_analysis
            else:
                if kind == "run_analysis":
                    logger.warning(
                        "[骨架分析] run_analysis 缺少 sender，保留 pending "
                        "task_id=%s",
                        task_id,
                    )
                skipped += 1
                continue
            send_error: BaseException | None = None
            try:
                send_fn(task_id)
            except Exception as exc:
                send_error = exc
                logger.error(
                    "[骨架分析] 投递失败 task_id=%s kind=%s exc_type=%s",
                    task_id,
                    kind,
                    type(exc).__name__,
                )
            try:
                _confirm_dispatch(
                    session_factory,
                    task_id,
                    kind=kind,
                    sent=send_error is None,
                    exc=send_error,
                    settings=cfg,
                )
            except Exception:
                logger.exception(
                    "[骨架分析] 分发确认失败 task_id=%s sent=%s",
                    task_id,
                    send_error is None,
                )
            if send_error is None:
                sent += 1
            else:
                failed += 1
        except Exception:
            failed += 1
            logger.exception("[骨架分析] 分发异常 task_id=%s", task_id)
    return DispatchResult(sent=sent, failed=failed, skipped=skipped)


__all__ = ["DispatchResult", "dispatch_task_ids"]
