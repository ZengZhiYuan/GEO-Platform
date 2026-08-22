"""统一的分析 Run 选择 Scope（读取回退单一化：仅委托 ObservationScope）。

- run_id 显式 → 单 Run Scope；
- 否则委托 ObservationScope 解析 eligible run cohort（无时间边界时取最新快照）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from collections.abc import Collection

from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import from_store, to_store
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.runs import get_run

ScopeMode = Literal["single_run", "compatible_cohort"]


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
    excluded_in_progress_run_count: int = 0
    excluded_incompatible_run_count: int = 0
    excluded_integrity_failed_run_count: int = 0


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
        "excluded_in_progress_run_count": scope.excluded_in_progress_run_count,
        "excluded_incompatible_run_count": scope.excluded_incompatible_run_count,
        "excluded_integrity_failed_run_count": (
            scope.excluded_integrity_failed_run_count
        ),
    }


def resolve_metric_scope(
    db: Session,
    project_id: int,
    *,
    run_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
    end_exclusive: bool = False,
    prompt_ids: Collection[int] | None = None,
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
            prompt_ids=prompt_ids,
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
    exclusions = observation.eligible.exclusions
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
        excluded_in_progress_run_count=exclusions.in_progress,
        excluded_incompatible_run_count=exclusions.incompatible,
        excluded_integrity_failed_run_count=exclusions.integrity_failed,
    )


def _ensure_bounds_order(
    project: MonitorProject,
    start_at: datetime | None,
    end_at: datetime | None,
) -> None:
    if start_at is None or end_at is None:
        return
    if _normalize_bound(start_at, project.timezone) > _normalize_bound(
        end_at, project.timezone
    ):
        raise BusinessException(code=422, message="start_at 不能晚于 end_at")


def _normalize_bound(value: datetime, project_timezone: str) -> datetime:
    zone = ZoneInfo(project_timezone)
    if value.tzinfo is None:
        aware = value.replace(tzinfo=zone)
    else:
        aware = value.astimezone(zone)
    return to_store(aware)


def _format_bound(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.replace(tzinfo=None).isoformat(sep="T", timespec="seconds")


def _format_updated_at(value: datetime) -> str:
    return value.replace(tzinfo=None).isoformat(sep="T", timespec="seconds")


def _compute_fingerprint(
    *,
    project_id: int,
    mode: ScopeMode,
    normalized_start: datetime | None,
    normalized_end: datetime | None,
    project_timezone: str,
    prompt_set_version: str | None,
    collection_source: str | None,
    runs: list[MonitorRun],
) -> str:
    run_tuples = sorted(
        (
            (
                run.id,
                _format_bound(run.completed_at),
                run.analysis_status or "",
                _format_updated_at(run.updated_at),
            )
            for run in runs
        ),
        key=lambda item: item[0],
    )
    runs_part = "|".join(
        f"{run_id}:{completed}:{status}:{updated}"
        for run_id, completed, status, updated in run_tuples
    )
    raw = (
        f"{project_id}|{mode}|"
        f"{_format_bound(normalized_start)}|{_format_bound(normalized_end)}|"
        f"{project_timezone}|{prompt_set_version or ''}|"
        f"{collection_source or ''}|{runs_part}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _build_scope(
    *,
    mode: ScopeMode,
    project: MonitorProject,
    runs: list[MonitorRun],
    anchor: MonitorRun | None,
    requested_start_at: datetime | None,
    requested_end_at: datetime | None,
    normalized_start: datetime | None,
    normalized_end: datetime | None,
    answer_start_at: datetime | None,
    answer_end_at: datetime | None,
    prompt_set_version: str | None,
    collection_source: str | None,
) -> AnalysisScope:
    run_dates = tuple(
        (run.id, run_local_date(run.completed_at, project.timezone))
        for run in runs
        if run.completed_at is not None
    )
    return AnalysisScope(
        mode=mode,
        project_id=project.id,
        tenant_id=project.tenant_id,
        anchor_run_id=anchor.id if anchor is not None else None,
        run_ids=tuple(run.id for run in runs),
        run_dates=run_dates,
        requested_start_at=requested_start_at,
        requested_end_at=requested_end_at,
        answer_start_at=answer_start_at,
        answer_end_at=answer_end_at,
        timezone=project.timezone,
        prompt_set_version=prompt_set_version,
        collection_source=collection_source,
        selection_fingerprint=_compute_fingerprint(
            project_id=project.id,
            mode=mode,
            normalized_start=normalized_start,
            normalized_end=normalized_end,
            project_timezone=project.timezone,
            prompt_set_version=prompt_set_version,
            collection_source=collection_source,
            runs=runs,
        ),
        excluded_in_progress_run_count=0,
        excluded_incompatible_run_count=0,
        excluded_integrity_failed_run_count=0,
    )


def _single_run_scope(
    db: Session,
    project: MonitorProject,
    run_id: int,
    start_at: datetime | None,
    end_at: datetime | None,
) -> AnalysisScope:
    run = get_run(db, run_id)
    if run.project_id != project.id:
        raise BusinessException(code=40400, message="监测运行不存在")
    normalized_start = (
        _normalize_bound(start_at, project.timezone) if start_at is not None else None
    )
    normalized_end = (
        _normalize_bound(end_at, project.timezone) if end_at is not None else None
    )
    return _build_scope(
        mode="single_run",
        project=project,
        runs=[run],
        anchor=run,
        requested_start_at=start_at,
        requested_end_at=end_at,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        answer_start_at=normalized_start,
        answer_end_at=normalized_end,
        prompt_set_version=run.prompt_set_version,
        collection_source=run.collection_source,
    )
