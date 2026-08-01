"""统一的分析 Run 选择 Scope。

Expand 过渡期双路径（窗口感知）：
- 查询窗内存在新 schema eligible Run → 委托 ObservationScope 兼容 cohort；
- 否则（或 ObservationScope 空且窗内仍有 legacy 已分析 Run）回退 daily-latest / latest_run。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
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

ScopeMode = Literal["single_run", "latest_run", "daily_latest", "compatible_cohort"]

_ELIGIBLE_ANALYSIS = frozenset({"completed", "partial_success"})
_ELIGIBLE_STATUS = frozenset({"completed", "partial_success"})
_RUN_TERMINAL = frozenset({"completed", "partial_success", "failed", "cancelled"})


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
) -> AnalysisScope:
    project = require_active_project(db, project_id)
    _ensure_bounds_order(project, start_at, end_at)
    if run_id is not None:
        return _single_run_scope(db, project, run_id, start_at, end_at)

    use_observation = _window_has_new_schema_eligible(
        db,
        project,
        start_at=start_at,
        end_at=end_at,
        end_exclusive=end_exclusive,
    )
    if use_observation:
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
        if observation.eligible.run_ids or not _window_has_legacy_analyzed(
            db,
            project,
            start_at=start_at,
            end_at=end_at,
            end_exclusive=end_exclusive,
        ):
            return _from_observation(
                project=project,
                observation=observation,
                mode="compatible_cohort",
                requested_start_at=start_at,
                requested_end_at=end_at,
                answer_start_at=None,
                answer_end_at=None,
            )

    if start_at is None and end_at is None:
        return _latest_run_scope(db, project)
    return _daily_latest_scope(
        db, project, start_at=start_at, end_at=end_at, end_exclusive=end_exclusive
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

    use_observation = _window_has_new_schema_eligible(
        db,
        project,
        start_at=start_at,
        end_at=end_at,
        end_exclusive=False,
        collection_source=required_collection_source,
    )
    if use_observation:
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
        if observation.eligible.run_ids or not _window_has_legacy_analyzed(
            db,
            project,
            start_at=start_at,
            end_at=end_at,
            end_exclusive=False,
            collection_source=required_collection_source,
        ):
            return _from_observation(
                project=project,
                observation=observation,
                mode="compatible_cohort",
                requested_start_at=start_at,
                requested_end_at=end_at,
                answer_start_at=None,
                answer_end_at=None,
            )

    anchor = (
        _validated_anchor_run(db, project.id, anchor_run_id)
        if anchor_run_id is not None
        else _latest_eligible_anchor(
            db,
            project,
            start_at=start_at,
            end_at=end_at,
            required_collection_source=required_collection_source,
        )
    )
    return _daily_latest_scope(
        db,
        project,
        start_at=start_at,
        end_at=end_at,
        anchor=anchor,
        required_collection_source=required_collection_source,
    )


def _window_bounds(
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    normalized_start = (
        _normalize_bound(start_at, project.timezone) if start_at is not None else None
    )
    normalized_end = (
        _normalize_bound(end_at, project.timezone) if end_at is not None else None
    )
    return normalized_start, normalized_end


def _window_run_conditions(
    project_id: int,
    *,
    normalized_start: datetime | None,
    normalized_end: datetime | None,
    end_exclusive: bool,
    collection_source: str | None,
) -> list:
    conditions: list = [
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
        MonitorRun.analysis_status.in_(tuple(_ELIGIBLE_ANALYSIS)),
        MonitorRun.completed_at.is_not(None),
    ]
    if normalized_start is not None:
        conditions.append(MonitorRun.completed_at >= normalized_start)
    if normalized_end is not None:
        if end_exclusive:
            conditions.append(MonitorRun.completed_at < normalized_end)
        else:
            conditions.append(MonitorRun.completed_at <= normalized_end)
    if collection_source is not None:
        conditions.append(MonitorRun.collection_source == collection_source)
    return conditions


def _window_has_new_schema_eligible(
    db: Session,
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    end_exclusive: bool = False,
    collection_source: str | None = None,
) -> bool:
    """查询窗内是否存在可进入 ObservationScope 的新 schema Run。"""
    normalized_start, normalized_end = _window_bounds(
        project, start_at=start_at, end_at=end_at
    )
    conditions = _window_run_conditions(
        project.id,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        end_exclusive=end_exclusive,
        collection_source=collection_source,
    )
    conditions.extend(
        [
            MonitorRun.status.in_(tuple(_ELIGIBLE_STATUS)),
            MonitorRun.fact_integrity_status == "passed",
            MonitorRun.fact_schema_version.is_not(None),
        ]
    )
    found = db.execute(
        select(MonitorRun.id).where(*conditions).limit(1)
    ).scalar_one_or_none()
    return found is not None


def _window_has_legacy_analyzed(
    db: Session,
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    end_exclusive: bool = False,
    collection_source: str | None = None,
) -> bool:
    """查询窗内是否仍有 legacy（NULL fact_schema_version）已分析 Run。"""
    normalized_start, normalized_end = _window_bounds(
        project, start_at=start_at, end_at=end_at
    )
    conditions = _window_run_conditions(
        project.id,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        end_exclusive=end_exclusive,
        collection_source=collection_source,
    )
    conditions.append(MonitorRun.fact_schema_version.is_(None))
    found = db.execute(
        select(MonitorRun.id).where(*conditions).limit(1)
    ).scalar_one_or_none()
    return found is not None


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


def _select_latest_run(db: Session, project_id: int) -> MonitorRun | None:
    """与 dashboard._select_latest_run 等价：优先最新 analyzed，否则终态回退。"""
    analyzed = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.analysis_status.in_(tuple(_ELIGIBLE_ANALYSIS)),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if analyzed is not None:
        return analyzed

    return db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.status.in_(tuple(_RUN_TERMINAL)),
        )
        .order_by(MonitorRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _latest_run_scope(db: Session, project: MonitorProject) -> AnalysisScope:
    run = _select_latest_run(db, project.id)
    runs = [run] if run is not None else []
    return _build_scope(
        mode="latest_run",
        project=project,
        runs=runs,
        anchor=run,
        requested_start_at=None,
        requested_end_at=None,
        normalized_start=None,
        normalized_end=None,
        answer_start_at=None,
        answer_end_at=None,
        prompt_set_version=run.prompt_set_version if run is not None else None,
        collection_source=run.collection_source if run is not None else None,
    )


def _validated_anchor_run(
    db: Session, project_id: int, anchor_run_id: int
) -> MonitorRun:
    run = get_run(db, anchor_run_id)
    if run.project_id != project_id:
        raise BusinessException(code=40400, message="监测运行不存在")
    return run


def _eligible_run_filters(
    project_id: int,
    *,
    normalized_start: datetime | None,
    normalized_end: datetime | None,
    prompt_set_version: str | None = None,
    collection_source: str | None = None,
    end_exclusive: bool = False,
) -> list:
    conditions = [
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
        MonitorRun.analysis_status.in_(tuple(_ELIGIBLE_ANALYSIS)),
        MonitorRun.completed_at.is_not(None),
    ]
    if normalized_start is not None:
        conditions.append(MonitorRun.completed_at >= normalized_start)
    if normalized_end is not None:
        if end_exclusive:
            conditions.append(MonitorRun.completed_at < normalized_end)
        else:
            conditions.append(MonitorRun.completed_at <= normalized_end)
    if prompt_set_version is not None:
        conditions.append(MonitorRun.prompt_set_version == prompt_set_version)
    if collection_source is not None:
        conditions.append(MonitorRun.collection_source == collection_source)
    return conditions


def _fetch_eligible_runs(
    db: Session,
    project_id: int,
    *,
    normalized_start: datetime | None,
    normalized_end: datetime | None,
    prompt_set_version: str | None = None,
    collection_source: str | None = None,
    end_exclusive: bool = False,
) -> list[MonitorRun]:
    conditions = _eligible_run_filters(
        project_id,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        prompt_set_version=prompt_set_version,
        collection_source=collection_source,
        end_exclusive=end_exclusive,
    )
    return list(
        db.execute(
            select(MonitorRun)
            .where(*conditions)
            .order_by(MonitorRun.completed_at.desc(), MonitorRun.id.desc())
        )
        .scalars()
        .all()
    )


def _pick_daily_latest(
    runs: list[MonitorRun], timezone_name: str
) -> list[MonitorRun]:
    """按本地日去重：同日保留 (completed_at DESC, id DESC) 胜者；结果按日期升序。"""
    winners: dict[date, MonitorRun] = {}
    for run in runs:
        if run.completed_at is None:
            continue
        local_day = run_local_date(run.completed_at, timezone_name)
        current = winners.get(local_day)
        if current is None:
            winners[local_day] = run
            continue
        assert current.completed_at is not None
        if (run.completed_at, run.id) > (current.completed_at, current.id):
            winners[local_day] = run
    return [winners[day] for day in sorted(winners)]


def _latest_eligible_anchor(
    db: Session,
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    required_collection_source: str | None,
    end_exclusive: bool = False,
) -> MonitorRun | None:
    normalized_start = (
        _normalize_bound(start_at, project.timezone) if start_at is not None else None
    )
    normalized_end = (
        _normalize_bound(end_at, project.timezone) if end_at is not None else None
    )
    candidates = _fetch_eligible_runs(
        db,
        project.id,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        collection_source=required_collection_source,
        end_exclusive=end_exclusive,
    )
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda run: (run.completed_at or datetime.min, run.id),
    )


def _daily_latest_scope(
    db: Session,
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    anchor: MonitorRun | None = None,
    required_collection_source: str | None = None,
    end_exclusive: bool = False,
) -> AnalysisScope:
    """Cutover 前 legacy 路径：按日取最新 Run（仅无新 schema eligible 时启用）。"""
    normalized_start = (
        _normalize_bound(start_at, project.timezone) if start_at is not None else None
    )
    normalized_end = (
        _normalize_bound(end_at, project.timezone) if end_at is not None else None
    )

    if anchor is None:
        candidates = _fetch_eligible_runs(
            db,
            project.id,
            normalized_start=normalized_start,
            normalized_end=normalized_end,
            collection_source=required_collection_source,
            end_exclusive=end_exclusive,
        )
        if not candidates:
            return _build_scope(
                mode="daily_latest",
                project=project,
                runs=[],
                anchor=None,
                requested_start_at=start_at,
                requested_end_at=end_at,
                normalized_start=normalized_start,
                normalized_end=normalized_end,
                answer_start_at=None,
                answer_end_at=None,
                prompt_set_version=None,
                collection_source=required_collection_source,
            )
        anchor = max(
            candidates,
            key=lambda run: (run.completed_at or datetime.min, run.id),
        )

    collection_source = required_collection_source or anchor.collection_source
    filtered = _fetch_eligible_runs(
        db,
        project.id,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        prompt_set_version=anchor.prompt_set_version,
        collection_source=collection_source,
        end_exclusive=end_exclusive,
    )
    selected = _pick_daily_latest(filtered, project.timezone)
    return _build_scope(
        mode="daily_latest",
        project=project,
        runs=selected,
        anchor=anchor,
        requested_start_at=start_at,
        requested_end_at=end_at,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        answer_start_at=None,
        answer_end_at=None,
        prompt_set_version=anchor.prompt_set_version,
        collection_source=collection_source,
    )
