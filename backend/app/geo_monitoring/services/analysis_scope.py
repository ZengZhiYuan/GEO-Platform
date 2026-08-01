"""统一的分析 Run 选择 Scope：委托 ObservationScope 兼容 cohort。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import from_store
from app.geo_monitoring.models import MonitorProject
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

ScopeMode = Literal["single_run", "latest_run", "daily_latest", "compatible_cohort"]


@dataclass(frozen=True)
class AnalysisScope:
    mode: ScopeMode
    project_id: int
    tenant_id: int | None
    anchor_run_id: int | None
    run_ids: tuple[int, ...]
    run_dates: tuple[tuple[int, date], ...]
    requested_start_at: datetime | None
    requested_end_at: datetime | None
    answer_start_at: datetime | None
    answer_end_at: datetime | None
    timezone: str
    prompt_set_version: str | None
    collection_source: str | None
    selection_fingerprint: str


def run_local_date(completed_at: datetime, timezone_name: str) -> date:
    return from_store(completed_at).astimezone(ZoneInfo(timezone_name)).date()


def scope_payload(scope: AnalysisScope) -> dict[str, Any]:
    return {
        "mode": scope.mode,
        "anchor_run_id": scope.anchor_run_id,
        "run_ids": list(scope.run_ids),
        "run_count": len(scope.run_ids),
        "start_at": scope.requested_start_at,
        "end_at": scope.requested_end_at,
        "timezone": scope.timezone,
        "prompt_set_version": scope.prompt_set_version,
        "collection_source": scope.collection_source,
    }


def resolve_metric_scope(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
    end_exclusive: bool = False,
) -> AnalysisScope:
    project = require_active_project(db, project_id)
    _ensure_bounds_order(project, start_at, end_at)
    if run_id is not None:
        return _single_run_scope(db, project, run_id, start_at, end_at)

    latest_snapshot = start_at is None and end_at is None
    observation = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
            end_exclusive=end_exclusive,
            latest_snapshot=latest_snapshot,
        ),
    )
    return _from_observation(
        project=project,
        observation=observation,
        mode="compatible_cohort",
        requested_start_at=start_at,
        requested_end_at=end_at,
        answer_start_at=None,
        answer_end_at=None,
    )


def resolve_history_scope(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    anchor_run_id: int | None = None,
    required_collection_source: str | None = None,
) -> AnalysisScope:
    project = require_active_project(db, project_id)
    _ensure_bounds_order(project, start_at, end_at)
    observation = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
            anchor_run_id=anchor_run_id,
            required_collection_source=required_collection_source,
            latest_snapshot=False,
        ),
    )
    return _from_observation(
        project=project,
        observation=observation,
        mode="compatible_cohort",
        requested_start_at=start_at,
        requested_end_at=end_at,
        answer_start_at=None,
        answer_end_at=None,
    )


def _from_observation(
    *,
    project: MonitorProject,
    observation,
    mode: ScopeMode,
    requested_start_at: datetime | None,
    requested_end_at: datetime | None,
    answer_start_at: datetime | None,
    answer_end_at: datetime | None,
) -> AnalysisScope:
    versions = observation.eligible.versions
    return AnalysisScope(
        mode=mode,
        project_id=project.id,
        tenant_id=project.tenant_id,
        anchor_run_id=observation.eligible.anchor_run_id,
        run_ids=observation.eligible.run_ids,
        run_dates=observation.eligible.run_dates,
        requested_start_at=requested_start_at,
        requested_end_at=requested_end_at,
        answer_start_at=answer_start_at,
        answer_end_at=answer_end_at,
        timezone=project.timezone,
        prompt_set_version=(
            versions.prompt_set_version if versions is not None else None
        ),
        collection_source=(
            versions.collection_source if versions is not None else None
        ),
        selection_fingerprint=observation.data_fingerprint,
    )


def _ensure_bounds_order(
    project: MonitorProject,
    start_at: datetime | None,
    end_at: datetime | None,
) -> None:
    if start_at is None or end_at is None:
        return
    from app.core.timezone import to_store

    zone = ZoneInfo(project.timezone)

    def _norm(value: datetime) -> datetime:
        aware = (
            value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
        )
        return to_store(aware)

    if _norm(start_at) > _norm(end_at):
        raise BusinessException(code=422, message="start_at 不能晚于 end_at")


def _single_run_scope(
    db: Session,
    project: MonitorProject,
    run_id: int,
    start_at: datetime | None,
    end_at: datetime | None,
) -> AnalysisScope:
    import hashlib

    from app.core.timezone import to_store

    run = get_run(db, run_id)
    if run.project_id != project.id:
        raise BusinessException(code=40400, message="监测运行不存在")
    zone = ZoneInfo(project.timezone)

    def _norm(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        aware = (
            value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
        )
        return to_store(aware)

    normalized_start = _norm(start_at)
    normalized_end = _norm(end_at)
    run_dates = (
        ((run.id, run_local_date(run.completed_at, project.timezone)),)
        if run.completed_at is not None
        else ()
    )
    fingerprint = hashlib.sha256(
        f"{project.id}|single_run|{run.id}".encode("utf-8")
    ).hexdigest()
    return AnalysisScope(
        mode="single_run",
        project_id=project.id,
        tenant_id=project.tenant_id,
        anchor_run_id=run.id,
        run_ids=(run.id,),
        run_dates=run_dates,
        requested_start_at=start_at,
        requested_end_at=end_at,
        answer_start_at=normalized_start,
        answer_end_at=normalized_end,
        timezone=project.timezone,
        prompt_set_version=run.prompt_set_version,
        collection_source=run.collection_source,
        selection_fingerprint=fingerprint,
    )
