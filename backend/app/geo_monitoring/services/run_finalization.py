"""Run workflow-finalization barrier and analysis advancement."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.adapters.errors import sanitize_message
from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.services.collection import TERMINAL_BATCH_STATUSES
from app.geo_monitoring.services.runs import (
    RUN_TERMINAL_STATUSES,
    get_run,
    refresh_run_aggregation,
)

ACTIVE_OBSERVATION_STATUSES = frozenset({"pending", "running"})
ACTIVE_ATTEMPT_STATUSES = frozenset({"pending", "running", "submitted"})
TERMINAL_COLLECTION_STATUSES = RUN_TERMINAL_STATUSES


@dataclass(frozen=True)
class WorkflowBlockers:
    observation_count: int
    attempt_count: int
    provider_batch_count: int

    @property
    def blocked(self) -> bool:
        return any(
            (
                self.observation_count,
                self.attempt_count,
                self.provider_batch_count,
            )
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "observation_count": self.observation_count,
            "attempt_count": self.attempt_count,
            "provider_batch_count": self.provider_batch_count,
        }


@dataclass(frozen=True)
class WorkflowFinalizeResult:
    run: MonitorRun
    analysis_queued: bool


def _count_blockers(db: Session, run_id: int) -> WorkflowBlockers:
    # Child writers share the Run-row lock. Reading only after that lock makes
    # these counts a stable decision without trying to lock aggregate queries.
    provider_batch_count = int(
        db.scalar(
            select(func.count())
            .select_from(ProviderBatch)
            .where(
                ProviderBatch.run_id == run_id,
                ProviderBatch.status.notin_(TERMINAL_BATCH_STATUSES),
            )
        )
        or 0
    )
    observation_count = int(
        db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(
                Observation.run_id == run_id,
                Observation.status.in_(ACTIVE_OBSERVATION_STATUSES),
            )
        )
        or 0
    )
    attempt_count = int(
        db.scalar(
            select(func.count())
            .select_from(CollectionAttempt)
            .join(Observation, Observation.id == CollectionAttempt.observation_id)
            .where(
                Observation.run_id == run_id,
                CollectionAttempt.provider_status.in_(ACTIVE_ATTEMPT_STATUSES),
            )
        )
        or 0
    )
    return WorkflowBlockers(
        observation_count=observation_count,
        attempt_count=attempt_count,
        provider_batch_count=provider_batch_count,
    )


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

    tracking = dict(result_json.get("citation_tracking") or {})
    if (
        run.citation_tracking_status == "skipped"
        and tracking.get("skip_reason") == "analysis_failed"
    ):
        run.citation_tracking_status = "pending"
        run.citation_tracking_finished_at = None
        tracking["skip_reason"] = None
        tracking["last_error"] = None
        result_json["citation_tracking"] = tracking

    run.analysis_status = "skipped"
    run.result_json = result_json
    db.commit()


def _finalize_collection(
    db: Session,
    run_id: int,
    *,
    trigger_source: str,
    raise_if_blocked: bool,
    required_workflow_mode: str | None = None,
) -> MonitorRun | None:
    """Commit the collection fact boundary and return a Run ready for routing."""
    run = _locked_visible_run(db, run_id)
    if required_workflow_mode is not None and run.workflow_mode != required_workflow_mode:
        raise BusinessException(
            message="完整流程运行必须等待分析与事实完整性校验",
            code=40910,
            status_code=409,
        )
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
    blockers = _count_blockers(db, run_id)
    if blockers.blocked or run.collection_status not in TERMINAL_COLLECTION_STATUSES:
        if not raise_if_blocked:
            db.commit()
            return None
        raise BusinessException(
            message="采集前置任务尚未全部结束",
            code=40910,
            status_code=409,
            data=blockers.as_dict(),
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


def finalize_collection_for_tracking(db: Session, run_id: int) -> MonitorRun:
    """Finalize a collection-only Run without choosing a project call site."""
    run = _finalize_collection(
        db,
        run_id,
        trigger_source="citation_tracking_api",
        raise_if_blocked=True,
        required_workflow_mode="collection_only",
    )
    assert run is not None
    return run
