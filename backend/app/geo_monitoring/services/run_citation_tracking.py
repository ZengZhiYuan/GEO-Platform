"""Run-scoped citation-tracking stage state transitions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.adapters.errors import sanitize_message
from app.geo_monitoring.models import MonitorProject, MonitorRun


READY_ANALYSIS = frozenset({"completed", "partial_success"})
_TRACKING_ERROR_LIMIT = 500
_TRACKING_LIFECYCLE_FIELDS = frozenset(
    {
        "attempt_count",
        "status",
        "started_at",
        "finished_at",
        "last_error",
        "skip_reason",
        "invalidated_at",
        "dispatch_token",
        "dispatch_state",
        "dispatch_owned_at",
        "dispatch_queued_at",
        "dispatch_claimed_at",
        "dispatch_history",
    }
)
_TRACKING_RESULT_FIELDS = (
    "algorithm_version",
    "source_run_id",
    "inventory_evaluated_at",
    "tracked_work_count",
    "cited_work_count",
    "citation_count",
    "citing_prompt_count",
)


@dataclass(frozen=True)
class TrackingReadiness:
    """Mode-aware upstream gate for the shared citation tracker."""

    ready: bool
    terminal_skip_reason: str | None = None
    data_basis: str | None = None


class TrackingDispatchError(RuntimeError):
    """Raised after a Broker dispatch failure has been persisted safely."""


def sanitize_tracking_error(error: object) -> str:
    """Return the only error text safe for persistence, logs, and re-raise."""
    return sanitize_message(str(error))[:_TRACKING_ERROR_LIMIT]


def _tracking_result(run: MonitorRun) -> dict[str, Any]:
    result_json = run.result_json if isinstance(run.result_json, dict) else {}
    tracking = result_json.get("citation_tracking")
    return dict(tracking) if isinstance(tracking, dict) else {}


def is_revoked_tracking_snapshot(run: MonitorRun) -> bool:
    """Return whether GET may expose the persisted integrity-revoked terminal state."""
    return (
        run.citation_tracking_status == "skipped"
        and _tracking_result(run).get("skip_reason") == "fact_integrity_revoked"
    )


def _merge_tracking_result(run: MonitorRun, **updates: Any) -> None:
    result_json = dict(run.result_json or {})
    tracking = dict(result_json.get("citation_tracking") or {})
    tracking.update(updates)
    result_json["citation_tracking"] = tracking
    run.result_json = result_json


def _new_dispatch_token() -> str:
    return uuid4().hex


def _install_dispatch_owner(run: MonitorRun) -> str:
    token = _new_dispatch_token()
    _merge_tracking_result(
        run,
        dispatch_token=token,
        dispatch_state="dispatching",
        dispatch_owned_at=now_store().isoformat(),
        dispatch_queued_at=None,
        dispatch_claimed_at=None,
    )
    return token


def _archive_and_clear_dispatch_owner(run: MonitorRun, outcome: str) -> None:
    tracking = _tracking_result(run)
    token = tracking.get("dispatch_token")
    if token:
        history = [
            dict(item)
            for item in (tracking.get("dispatch_history") or [])
            if isinstance(item, dict)
        ]
        history.append(
            {
                "token": token,
                "state": tracking.get("dispatch_state"),
                "owned_at": tracking.get("dispatch_owned_at"),
                "queued_at": tracking.get("dispatch_queued_at"),
                "claimed_at": tracking.get("dispatch_claimed_at"),
                "finished_at": now_store().isoformat(),
                "outcome": outcome,
            }
        )
    else:
        history = tracking.get("dispatch_history")
    _merge_tracking_result(
        run,
        dispatch_token=None,
        dispatch_state=None,
        dispatch_owned_at=None,
        dispatch_queued_at=None,
        dispatch_claimed_at=None,
        dispatch_history=history,
    )


def _locked_run(db: Session, run_id: int) -> MonitorRun | None:
    return db.execute(
        select(MonitorRun)
        .where(MonitorRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def tracking_readiness(run: MonitorRun) -> TrackingReadiness:
    """Return the one upstream decision shared by both workflow modes."""
    if run.is_deleted or run.status == "cancelled":
        return TrackingReadiness(False, "run_cancelled")
    if run.workflow_finalized_at is None:
        return TrackingReadiness(False, "workflow_not_finalized")
    if int(run.valid_answer_count or 0) == 0:
        return TrackingReadiness(False, "no_valid_answers")
    if run.workflow_mode == "collection_only":
        return TrackingReadiness(True, data_basis="collection")
    if run.analysis_status == "failed":
        return TrackingReadiness(False, "analysis_failed")
    if run.fact_integrity_status == "failed":
        return TrackingReadiness(False, "fact_integrity_failed")
    if (
        run.analysis_status in READY_ANALYSIS
        and run.fact_integrity_status == "passed"
    ):
        return TrackingReadiness(True, data_basis="analysis")
    return TrackingReadiness(False)


def build_tracking_payload(run: MonitorRun) -> dict[str, Any]:
    """Serialize the Run-scoped tracking state without mutating the Run."""
    tracking = _tracking_result(run)
    result = {
        key: tracking[key]
        for key in _TRACKING_RESULT_FIELDS
        if key in tracking
    }
    if tracking.get("skip_reason") == "fact_integrity_revoked":
        result = {}
    return {
        "run_id": run.id,
        "project_id": run.project_id,
        "status": run.citation_tracking_status,
        "workflow_mode": run.workflow_mode,
        "workflow_finalized_at": run.workflow_finalized_at,
        "analysis_status": run.analysis_status,
        "fact_integrity_status": run.fact_integrity_status,
        "started_at": run.citation_tracking_started_at,
        "finished_at": run.citation_tracking_finished_at,
        "result": result or None,
        "queued": False,
        # Compatibility keys for existing internal consumers. The public
        # response schema exposes the stable aliases above.
        "citation_tracking_status": run.citation_tracking_status,
        "citation_tracking_started_at": run.citation_tracking_started_at,
        "citation_tracking_finished_at": run.citation_tracking_finished_at,
        "attempt_count": int(tracking.get("attempt_count") or 0),
        "citation_count": int(tracking.get("citation_count") or 0),
        "last_error": tracking.get("last_error"),
        "skip_reason": tracking.get("skip_reason"),
        "invalidated_at": tracking.get("invalidated_at"),
    }


def mark_tracking_skipped(db: Session, run: MonitorRun, reason: str) -> None:
    run.citation_tracking_status = "skipped"
    run.citation_tracking_finished_at = now_store()
    _archive_and_clear_dispatch_owner(run, "skipped")
    _merge_tracking_result(run, skip_reason=reason, last_error=None)
    db.flush()


def claim_tracking_run(
    db: Session,
    run_id: int,
    *,
    commit: bool = True,
    record_started_at: bool = True,
    dispatch_token: str | None = None,
) -> MonitorRun | None:
    """Atomically transition exactly one pending tracking stage to running."""
    run = _locked_run(db, run_id)
    if run is None or run.citation_tracking_status != "pending":
        return None
    readiness = tracking_readiness(run)
    if not readiness.ready:
        if readiness.terminal_skip_reason is not None:
            mark_tracking_skipped(db, run, readiness.terminal_skip_reason)
            if commit:
                db.commit()
        return None

    tracking = _tracking_result(run)
    current_token = tracking.get("dispatch_token")
    if current_token is not None and dispatch_token != current_token:
        return None
    if current_token is None and dispatch_token is not None:
        return None
    if current_token is None:
        current_token = f"legacy-{_new_dispatch_token()}"
        _merge_tracking_result(
            run,
            dispatch_token=current_token,
            dispatch_state="claimed",
            dispatch_owned_at=now_store().isoformat(),
            dispatch_queued_at=None,
            dispatch_claimed_at=now_store().isoformat(),
        )
    else:
        _merge_tracking_result(
            run,
            dispatch_state="claimed",
            dispatch_claimed_at=now_store().isoformat(),
        )
    tracking = _tracking_result(run)
    run.citation_tracking_status = "running"
    run.citation_tracking_started_at = now_store() if record_started_at else None
    run.citation_tracking_finished_at = None
    _merge_tracking_result(
        run,
        attempt_count=int(tracking.get("attempt_count") or 0) + 1,
        last_error=None,
        skip_reason=None,
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return run


def start_tracking_snapshot(db: Session, run_id: int) -> MonitorRun | None:
    """Set the authoritative inventory boundary inside the snapshot transaction."""
    run = _locked_run(db, run_id)
    if run is None or run.citation_tracking_status != "running":
        return None
    run.citation_tracking_started_at = now_store()
    db.flush()
    return run


def reset_failed_tracking_for_retry(db: Session, run: MonitorRun) -> None:
    """Reset only a failed tracking stage for an explicitly requested retry."""
    locked = _locked_run(db, run.id)
    if locked is None or locked.citation_tracking_status != "failed":
        return

    locked.citation_tracking_status = "pending"
    locked.citation_tracking_started_at = None
    locked.citation_tracking_finished_at = None
    _archive_and_clear_dispatch_owner(locked, "reset")
    _merge_tracking_result(locked, last_error=None, skip_reason=None)
    db.flush()


def complete_tracking_run(db: Session, run_id: int, snapshot: dict[str, Any]) -> None:
    """Publish a deterministic snapshot only while upstream Run gates still hold."""
    run = _locked_run(db, run_id)
    if run is None or run.citation_tracking_status != "running":
        return

    readiness = tracking_readiness(run)
    if not readiness.ready:
        skip_reason = readiness.terminal_skip_reason
        if skip_reason is None and run.workflow_finalized_at is None:
            skip_reason = "workflow_not_finalized"
        mark_tracking_skipped(
            db,
            run,
            skip_reason or "workflow_not_ready",
        )
        return

    updates = {
        key: value
        for key, value in snapshot.items()
        if key not in _TRACKING_LIFECYCLE_FIELDS
    }
    updates.update(
        last_error=None,
        skip_reason=None,
        data_basis=readiness.data_basis,
    )
    run.citation_tracking_status = "completed"
    run.citation_tracking_finished_at = now_store()
    _archive_and_clear_dispatch_owner(run, "completed")
    _merge_tracking_result(run, **updates)
    db.flush()


def fail_tracking_run(
    db: Session,
    run_id: int,
    error: str,
    *,
    started_at: datetime | None = None,
) -> None:
    """Persist a bounded, sanitized tracking failure for the current attempt."""
    run = _locked_run(db, run_id)
    if run is None or run.citation_tracking_status not in {"pending", "running"}:
        return

    run.citation_tracking_status = "failed"
    if started_at is not None:
        run.citation_tracking_started_at = started_at
    run.citation_tracking_finished_at = now_store()
    _archive_and_clear_dispatch_owner(run, "failed")
    _merge_tracking_result(
        run,
        last_error=sanitize_tracking_error(error),
        skip_reason=None,
    )
    db.flush()


def fail_tracking_dispatch(
    db: Session,
    run_id: int,
    error: str,
    *,
    dispatch_token: str,
) -> bool:
    """Fail only the pending stage still owned by this dispatch attempt."""
    run = _locked_run(db, run_id)
    if run is None or run.citation_tracking_status != "pending":
        return False
    tracking = _tracking_result(run)
    if tracking.get("dispatch_token") != dispatch_token:
        return False

    run.citation_tracking_status = "failed"
    run.citation_tracking_finished_at = now_store()
    _archive_and_clear_dispatch_owner(run, "dispatch_failed")
    _merge_tracking_result(
        run,
        last_error=sanitize_tracking_error(error),
        skip_reason=None,
    )
    db.flush()
    return True


def maybe_enqueue_tracking(
    db: Session,
    run_id: int,
    *,
    dispatch: Callable[[int, str], object] | None = None,
    allow_failed: bool = False,
) -> bool:
    """Persist the stage decision, then dispatch one ready pending Run."""
    visible_run = db.get(MonitorRun, run_id)
    if visible_run is None:
        return False

    if allow_failed and visible_run.citation_tracking_status == "failed":
        project = db.execute(
            select(MonitorProject)
            .where(
                MonitorProject.id == visible_run.project_id,
                MonitorProject.is_deleted.is_(False),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if project is None:
            return False
        run = _locked_run(db, run_id)
        if run is None:
            return False
        if run.citation_tracking_status == "failed":
            from app.geo_monitoring.services.runs import find_blocking_project_run

            blocking = find_blocking_project_run(
                db,
                run.project_id,
                exclude_run_id=run.id,
            )
            if blocking is not None:
                raise BusinessException(
                    message="同一项目存在未结束的运行",
                    code=40910,
                    status_code=409,
                )
    else:
        run = _locked_run(db, run_id)
    if run is None or run.is_deleted or run.workflow_finalized_at is None:
        return False
    if run.citation_tracking_status in {"running", "completed", "skipped"}:
        return False
    if run.citation_tracking_status == "failed" and not allow_failed:
        return False
    readiness = tracking_readiness(run)
    if not readiness.ready:
        if readiness.terminal_skip_reason is not None:
            mark_tracking_skipped(db, run, readiness.terminal_skip_reason)
            db.commit()
        return False
    if not get_settings().WORK_CITATION_TRACKING_ENABLED:
        mark_tracking_skipped(db, run, "feature_disabled")
        db.commit()
        return False
    if run.citation_tracking_status == "failed" and allow_failed:
        reset_failed_tracking_for_retry(db, run)
        run = _locked_run(db, run_id)
        if run is None:
            return False
    if run.citation_tracking_status != "pending":
        return False
    tracking = _tracking_result(run)
    if tracking.get("dispatch_token") is not None:
        return False
    dispatch_token = _install_dispatch_owner(run)
    db.commit()

    if dispatch is None:
        from app.worker.actors.work_tracking import track_run_citations

        dispatch = track_run_citations.send
    try:
        dispatch(run_id, dispatch_token)
    except Exception as exc:
        fail_tracking_dispatch(
            db,
            run_id,
            str(exc),
            dispatch_token=dispatch_token,
        )
        db.commit()
        raise TrackingDispatchError(sanitize_tracking_error(exc)) from None
    run = _locked_run(db, run_id)
    if run is not None and run.citation_tracking_status == "pending":
        tracking = _tracking_result(run)
        if tracking.get("dispatch_token") == dispatch_token:
            _merge_tracking_result(
                run,
                dispatch_state="queued",
                dispatch_queued_at=now_store().isoformat(),
            )
    db.commit()
    return True
