"""作品引用追踪 Dramatiq Actor。"""

from __future__ import annotations

import dramatiq

from app.core.database import SessionLocal
from app.geo_monitoring.services.run_citation_tracking import (
    claim_tracking_run,
    complete_tracking_run,
    fail_tracking_run,
    sanitize_tracking_error,
    start_tracking_snapshot,
)
from app.geo_monitoring.services.work_citation_tracking import (
    compute_run_citation_snapshot,
)
from app.geo_monitoring.services.work_link_checker import execute_work_link_check
from app.worker import broker as _broker  # noqa: F401


def _begin_consistent_tracking_transaction(db) -> None:
    """Start the Actor transaction before its claim establishes the snapshot."""
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    else:
        db.begin()


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def check_tracked_work_link(work_id: int, dispatch_token: str | None = None) -> None:
    """异步检查单个作品的 HTTP 状态并写回链接检查结果。"""
    execute_work_link_check(work_id, dispatch_token)


@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def track_run_citations(run_id: int, dispatch_token: str | None = None) -> None:
    """按精确 Run 事实与认领时可见作品库存计算确定性引用快照。"""
    with SessionLocal() as db:
        run = claim_tracking_run(
            db,
            run_id,
            record_started_at=False,
            dispatch_token=dispatch_token,
        )
        if run is None:
            return
        project_id = run.project_id
        tenant_id = run.tenant_id
        claimed_tracking = (run.result_json or {}).get("citation_tracking") or {}
        claimed_token = claimed_tracking.get("dispatch_token")
        inventory_evaluated_at = None
        try:
            _begin_consistent_tracking_transaction(db)
            snapshot_run = start_tracking_snapshot(
                db,
                run_id,
                dispatch_token=claimed_token,
            )
            if snapshot_run is None:  # pragma: no cover - Phase A claim contract
                db.rollback()
                return
            inventory_evaluated_at = snapshot_run.citation_tracking_started_at
            if inventory_evaluated_at is None:  # pragma: no cover - start contract
                raise RuntimeError("citation tracking snapshot has no start time")
            snapshot = compute_run_citation_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                tenant_id=tenant_id,
                inventory_evaluated_at=inventory_evaluated_at,
            )
            snapshot.update(
                algorithm_version="run_exact_v1",
                inventory_evaluated_at=inventory_evaluated_at.isoformat(),
            )
            complete_tracking_run(
                db,
                run_id,
                snapshot,
                dispatch_token=claimed_token,
            )
            db.commit()
        except Exception as exc:
            db.rollback()
            fail_tracking_run(
                db,
                run_id,
                str(exc),
                started_at=inventory_evaluated_at,
                dispatch_token=claimed_token,
            )
            db.commit()
            raise RuntimeError(sanitize_tracking_error(exc)) from None
