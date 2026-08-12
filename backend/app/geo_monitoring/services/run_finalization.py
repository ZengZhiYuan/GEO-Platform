"""Run workflow-finalization barrier and analysis advancement."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.adapters.errors import sanitize_message
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.services.collection_readiness import (
    inspect_collection_readiness,
)
from app.geo_monitoring.services.runs import (
    get_run,
    refresh_run_aggregation,
)

@dataclass(frozen=True)
class WorkflowFinalizeResult:
    run: MonitorRun
    analysis_queued: bool


def _locked_visible_run(db: Session, run_id: int) -> MonitorRun:
    # Preserve established tenant/deletion visibility before taking the lock;
    # the locked lookup repeats the undeleted predicate to close a delete race.
    get_run(db, run_id)
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)
    return run


def _record_dispatch_failure(
    db: Session,
    run_id: int,
    dispatch_token: str,
    error: Exception,
) -> None:
    from app.geo_monitoring.services.analysis import (
        FINALIZE_DISPATCH_FAILURE_KEY,
        FINALIZE_DISPATCH_TOKEN_KEY,
    )

    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        run is None
        or run.status == "cancelled"
        or run.workflow_finalized_at is None
        or run.analysis_status not in {"pending", "failed"}
    ):
        db.rollback()
        return

    result_json = dict(run.result_json or {})
    runtime = dict(result_json.get("analysis_runtime") or {})
    # 这是 finalize 派发失败的 CAS 凭证。Worker 认领 pending 后会原子清除；
    # token 不匹配表示状态已被其他派发或实际执行推进，禁止补偿覆盖。
    if runtime.get(FINALIZE_DISPATCH_TOKEN_KEY) != dispatch_token:
        db.rollback()
        return

    dispatch_failure = runtime.get(FINALIZE_DISPATCH_FAILURE_KEY)
    recorded_dispatch_failure = (
        isinstance(dispatch_failure, dict)
        and dispatch_failure.get("token") == dispatch_token
        and bool(dispatch_failure.get("message"))
    )
    if run.analysis_status == "failed" and not recorded_dispatch_failure:
        db.rollback()
        return

    runtime.pop(FINALIZE_DISPATCH_TOKEN_KEY, None)
    runtime.pop(FINALIZE_DISPATCH_FAILURE_KEY, None)
    if recorded_dispatch_failure:
        runtime["analysis_dispatch_error"] = str(dispatch_failure["message"])
    else:
        runtime["analysis_dispatch_error"] = sanitize_message(str(error))[:500]
    result_json["analysis_runtime"] = runtime

    run.analysis_status = "skipped"
    run.result_json = result_json
    db.commit()


def _finalize_collection(
    db: Session,
    run_id: int,
    *,
    trigger_source: str,
    raise_if_blocked: bool,
) -> MonitorRun | None:
    """Commit the collection fact boundary and return a Run ready for routing."""
    run = _locked_visible_run(db, run_id)
    if run.status == "cancelled":
        if not raise_if_blocked:
            db.rollback()
            return None
        raise BusinessException(
            message="已取消的运行不能执行项目流程收尾",
            code=40910,
            status_code=409,
        )

    refresh_run_aggregation(db, run)
    if run.status == "cancelled":
        if not raise_if_blocked:
            db.rollback()
            return None
        raise BusinessException(
            message="已取消的运行不能执行项目流程收尾",
            code=40910,
            status_code=409,
        )
    readiness = inspect_collection_readiness(db, run)
    if not readiness.collection_ready:
        if not raise_if_blocked:
            db.commit()
            return None
        raise BusinessException(
            message="采集前置任务尚未全部结束",
            code=40910,
            status_code=409,
            data=readiness.blockers_as_dict(),
        )

    if run.workflow_finalized_at is None:
        run.workflow_finalized_at = now_store()
        result_json = dict(run.result_json or {})
        result_json["workflow_finalize"] = {
            "trigger_source": trigger_source,
            "workflow_mode": run.workflow_mode,
            "finalized_at": run.workflow_finalized_at.isoformat(),
        }
        run.result_json = result_json
    db.commit()
    return run


def _dispatch_finalized_run(db: Session, run_id: int) -> WorkflowFinalizeResult:
    """Dispatch analysis for a full Run finalized through the recovery API."""
    run = db.get(MonitorRun, run_id)
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)
    if run.workflow_mode != "full":
        return WorkflowFinalizeResult(run=run, analysis_queued=False)
    from app.worker.actors.analysis import maybe_enqueue_run_analysis

    dispatch_token = uuid4().hex
    try:
        analysis_queued = maybe_enqueue_run_analysis(
            run_id,
            db=db,
            finalize_dispatch_token=dispatch_token,
        )
    except Exception as exc:
        _record_dispatch_failure(
            db,
            run_id,
            dispatch_token,
            exc,
        )
        raise BusinessException(
            message="分析任务投递失败",
            code=50303,
            status_code=503,
        ) from exc

    db.refresh(run)
    return WorkflowFinalizeResult(run=run, analysis_queued=analysis_queued)


def finalize_run_workflow(db: Session, run_id: int) -> WorkflowFinalizeResult:
    """Explicit idempotent recovery entry for collection finalization and routing."""
    run = _finalize_collection(
        db,
        run_id,
        trigger_source="api",
        raise_if_blocked=True,
    )
    assert run is not None
    return _dispatch_finalized_run(db, run.id)
