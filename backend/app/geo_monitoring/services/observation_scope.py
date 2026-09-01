"""ObservationScope：candidate eligible、版本 cohort、筛选校验与双指纹。"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import from_store, to_store
from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, MonitorRun
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationAnalysisState,
)
from app.geo_monitoring.services.brand_scope import (
    BrandComparisonScope,
    resolve_current_brand_comparison_scope,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.prompt_taxonomy_filter import (
    normalize_id_list,
    normalize_string_list,
    resolve_filtered_prompt_ids,
)
from app.geo_monitoring.services.runs import get_run
from zoneinfo import ZoneInfo

_ELIGIBLE_TERMINAL = frozenset({"completed", "partial_success"})
_IN_PROGRESS_STATUSES = frozenset(
    {"pending", "collecting", "analyzing", "reporting"}
)

# 强制再生专用：冻结数据范围已不可用的统一业务错误码（HTTP 409）
FROZEN_SCOPE_UNAVAILABLE_CODE = 40923
_FROZEN_SCOPE_UNAVAILABLE_MESSAGE = (
    "该历史报告没有可用于强制再生的完整冻结数据范围"
)


def _run_local_date(completed_at: datetime, timezone_name: str) -> date:
    return from_store(completed_at).astimezone(ZoneInfo(timezone_name)).date()


@dataclass(frozen=True)
class ScopeVersions:
    prompt_set_version: str
    target_scope_version: str | None
    collection_source: str
    normalization_version: int | None
    metric_version: int | None
    fact_schema_version: int | None
    sentiment_analysis_version: int | None = None


@dataclass(frozen=True)
class RunExclusionCounts:
    in_progress: int
    incompatible: int
    integrity_failed: int


@dataclass(frozen=True)
class EligibleRunScope:
    anchor_run_id: int | None
    run_ids: tuple[int, ...]
    run_dates: tuple[tuple[int, date], ...]
    versions: ScopeVersions | None
    exclusions: RunExclusionCounts
    data_fingerprint: str
    scope_meta_fingerprint: str


@dataclass(frozen=True)
class ObservationScope:
    project_id: int
    eligible: EligibleRunScope
    prompt_ids: tuple[int, ...] | None
    platform_codes: tuple[str, ...] | None
    configured_brand_ids: tuple[int, ...] | None
    # 附加品牌比较范围（当前解析或报告冻结）与指标定义指纹；
    # 手工构造平台/日期/Prompt 子 scope 时必须完整复制这两个字段。
    brand_comparison_scope: BrandComparisonScope | None = None
    metric_definition_fingerprint: str | None = None

    @property
    def data_fingerprint(self) -> str:
        return self.eligible.data_fingerprint

    @property
    def scope_meta_fingerprint(self) -> str:
        """公共 Run 范围 + 品牌比较指纹 + 指标定义指纹的统一 meta 指纹。

        未附加品牌范围时退化为公共 cohort meta 指纹（单品牌/目标品牌场景）。
        """
        if self.brand_comparison_scope is None and (
            self.metric_definition_fingerprint is None
        ):
            return self.eligible.scope_meta_fingerprint
        raw = "|".join(
            (
                self.eligible.scope_meta_fingerprint,
                self.brand_comparison_scope.fingerprint
                if self.brand_comparison_scope is not None
                else "",
                self.metric_definition_fingerprint or "",
            )
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ObservationScopeRequest:
    project_id: int
    run_id: int | None = None
    anchor_run_id: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    end_exclusive: bool = False
    prompt_ids: Collection[int] | None = None
    platform_codes: Collection[str] | None = None
    brand_ids: Collection[int] | None = None
    required_collection_source: str | None = None
    require_sentiment_compatible: bool = False
    latest_snapshot: bool = False


def resolve_eligible_runs(
    db: Session,
    request: ObservationScopeRequest,
) -> EligibleRunScope:
    project = require_active_project(db, request.project_id)
    _ensure_bounds_order(project, request.start_at, request.end_at)
    normalized_start = (
        _normalize_bound(request.start_at, project.timezone)
        if request.start_at is not None
        else None
    )
    normalized_end = (
        _normalize_bound(request.end_at, project.timezone)
        if request.end_at is not None
        else None
    )

    if request.run_id is not None:
        return _explicit_run_scope(
            db,
            project,
            run_id=request.run_id,
            require_sentiment_compatible=request.require_sentiment_compatible,
            prompt_ids=request.prompt_ids,
            platform_codes=request.platform_codes,
            brand_ids=request.brand_ids,
        )

    project_runs = _load_project_runs(
        db,
        project.id,
        normalized_start=normalized_start,
        normalized_end=normalized_end,
        end_exclusive=request.end_exclusive,
        collection_source=request.required_collection_source,
    )
    candidates = [run for run in project_runs if _is_candidate_eligible(run)]
    # 无时间边界时，锚点必须是当前 fact_schema_version 的最新 candidate。
    anchor_pool = candidates
    if request.start_at is None and request.end_at is None:
        anchor_pool = [
            run
            for run in candidates
            if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
        ]

    exclusions = _count_exclusions(project_runs, candidates=[])

    if request.anchor_run_id is not None:
        anchor = _require_anchor_run(db, project.id, request.anchor_run_id)
    elif not anchor_pool:
        empty = RunExclusionCounts(
            in_progress=exclusions.in_progress,
            incompatible=0,
            integrity_failed=exclusions.integrity_failed,
        )
        return _empty_eligible(empty)
    else:
        anchor = max(
            anchor_pool,
            key=lambda run: (run.completed_at or datetime.min, run.id),
        )

    sentiment_version = (
        _run_sentiment_version(db, anchor.id)
        if request.require_sentiment_compatible
        else None
    )
    versions = _versions_from_run(anchor, sentiment_analysis_version=sentiment_version)
    sentiment_by_run = (
        _sentiment_versions_for_runs(db, [run.id for run in candidates])
        if request.require_sentiment_compatible
        else {}
    )

    cohort: list[MonitorRun] = []
    incompatible = 0
    for run in candidates:
        if _is_version_compatible(
            run,
            versions,
            require_sentiment_compatible=request.require_sentiment_compatible,
            sentiment_version_by_run=sentiment_by_run,
        ):
            cohort.append(run)
        else:
            incompatible += 1

    exclusions = RunExclusionCounts(
        in_progress=exclusions.in_progress,
        incompatible=incompatible,
        integrity_failed=exclusions.integrity_failed,
    )

    # 最新值快照：仅锚点；历史/时间范围/显式锚点：完整兼容 cohort。
    if request.latest_snapshot:
        cohort = [anchor] if anchor in cohort else []

    cohort = sorted(cohort, key=lambda run: (run.completed_at or datetime.min, run.id))
    return _build_eligible(
        project=project,
        anchor=anchor,
        cohort=cohort,
        versions=versions,
        exclusions=exclusions,
        prompt_ids=request.prompt_ids,
        platform_codes=request.platform_codes,
        brand_ids=request.brand_ids,
        project_runs=project_runs,
    )


def resolve_observation_scope(
    db: Session,
    request: ObservationScopeRequest,
) -> ObservationScope:
    project = require_active_project(db, request.project_id)
    eligible = resolve_eligible_runs(db, request)
    prompt_ids = _resolve_prompt_filter(db, project.id, request.prompt_ids)
    platform_codes = _resolve_platform_filter(db, request.platform_codes)
    brand_ids = _resolve_brand_filter(db, project.id, request.brand_ids)
    # 筛选变化需写入 data_fingerprint：重新计算指纹。
    eligible = _rebuild_with_filters(
        eligible,
        project=project,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=brand_ids,
    )
    return ObservationScope(
        project_id=project.id,
        eligible=eligible,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        configured_brand_ids=brand_ids,
    )


def attach_brand_comparison_scope(
    db: Session,
    scope: ObservationScope,
    *,
    frozen_scope: BrandComparisonScope | None = None,
) -> ObservationScope:
    """在公共 cohort 之上附加品牌比较范围（两层范围，非两套查询引擎）。

    ``frozen_scope`` 为报告/重试传入的冻结范围；普通 API 缺省解析查询时
    当前生效的目标品牌 + active 未删除竞品。附加时同时冻结指标定义指纹，
    供缓存键与报告快照审计。
    """
    from app.geo_monitoring.analysis.metric_registry import (
        compute_metric_definition_fingerprint,
    )

    brand_scope = frozen_scope or resolve_current_brand_comparison_scope(
        db, scope.project_id
    )
    return dataclasses.replace(
        scope,
        brand_comparison_scope=brand_scope,
        metric_definition_fingerprint=(
            scope.metric_definition_fingerprint
            or compute_metric_definition_fingerprint()
        ),
    )


def resolve_brand_observation_scope(
    db: Session,
    request: ObservationScopeRequest,
    *,
    frozen_brand_scope: BrandComparisonScope | None = None,
) -> ObservationScope:
    """竞品指标统一入口：公共 cohort 解析 + 品牌比较范围附加。"""
    scope = resolve_observation_scope(db, request)
    return attach_brand_comparison_scope(
        db, scope, frozen_scope=frozen_brand_scope
    )


def resolve_frozen_observation_scope(
    db: Session,
    *,
    project_id: int,
    run_ids: Sequence[int],
    prompt_ids: Collection[int] | None = None,
    platform_codes: Collection[str] | None = None,
) -> ObservationScope:
    """从精确 Run ID 集合构建 ObservationScope（强制再生专用，不触发实时解析）。

    只按指定 Run ID 查询，并用项目归属与既有 Run 资格规则交叉校验；缺失、
    不归属项目或已不再合格的 Run 产生确定性 40923 领域错误，绝不静默替换为
    当前可用 Run。锚点取冻结集合内 (completed_at, id) 最大者，与实时路径
    的锚点选择规则一致，保证同一批 Run 得到等价 scope。
    """
    project = require_active_project(db, project_id)
    unique_ids = list(dict.fromkeys(int(rid) for rid in run_ids))
    if not unique_ids:
        raise BusinessException(
            message=_FROZEN_SCOPE_UNAVAILABLE_MESSAGE,
            code=FROZEN_SCOPE_UNAVAILABLE_CODE,
            status_code=409,
            data={"fields": ["run_ids"], "reason": "empty_run_ids"},
        )
    runs = list(
        db.execute(
            select(MonitorRun).where(MonitorRun.id.in_(tuple(unique_ids)))
        )
        .scalars()
        .all()
    )
    by_id = {run.id: run for run in runs}
    for run_id in unique_ids:
        run = by_id.get(run_id)
        # 错误详情不泄露 Run ID（安全边界）；缺失/越权/不合格统一 40923
        if run is None or run.project_id != project.id:
            raise BusinessException(
                message=_FROZEN_SCOPE_UNAVAILABLE_MESSAGE,
                code=FROZEN_SCOPE_UNAVAILABLE_CODE,
                status_code=409,
                data={"fields": ["run_ids"], "reason": "run_missing_or_not_in_project"},
            )
        if not _is_candidate_eligible(run):
            raise BusinessException(
                message=_FROZEN_SCOPE_UNAVAILABLE_MESSAGE,
                code=FROZEN_SCOPE_UNAVAILABLE_CODE,
                status_code=409,
                data={"fields": ["run_ids"], "reason": "run_no_longer_eligible"},
            )
    ordered = sorted(runs, key=lambda run: (run.completed_at or datetime.min, run.id))
    anchor = ordered[-1]
    versions = _versions_from_run(anchor)
    eligible = _build_eligible(
        project=project,
        anchor=anchor,
        cohort=ordered,
        versions=versions,
        exclusions=RunExclusionCounts(in_progress=0, incompatible=0, integrity_failed=0),
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=None,
        project_runs=ordered,
    )
    prompt_ids_resolved = _resolve_prompt_filter(db, project.id, prompt_ids)
    platform_codes_resolved = _resolve_platform_filter(db, platform_codes)
    brand_ids_resolved = _resolve_brand_filter(db, project.id, None)
    eligible = _rebuild_with_filters(
        eligible,
        project=project,
        prompt_ids=prompt_ids_resolved,
        platform_codes=platform_codes_resolved,
        brand_ids=brand_ids_resolved,
    )
    return ObservationScope(
        project_id=project.id,
        eligible=eligible,
        prompt_ids=prompt_ids_resolved,
        platform_codes=platform_codes_resolved,
        configured_brand_ids=brand_ids_resolved,
    )


def _explicit_run_scope(
    db: Session,
    project: MonitorProject,
    *,
    run_id: int,
    require_sentiment_compatible: bool,
    prompt_ids: Collection[int] | None,
    platform_codes: Collection[str] | None,
    brand_ids: Collection[int] | None,
) -> EligibleRunScope:
    run = get_run(db, run_id)
    if run.project_id != project.id:
        raise BusinessException(code=40400, message="监测运行不存在")
    if not _is_candidate_eligible(run):
        raise BusinessException(
            code=40910,
            message="监测运行尚未就绪",
            status_code=409,
        )
    sentiment_version = (
        _run_sentiment_version(db, run.id) if require_sentiment_compatible else None
    )
    versions = _versions_from_run(run, sentiment_analysis_version=sentiment_version)
    exclusions = RunExclusionCounts(in_progress=0, incompatible=0, integrity_failed=0)
    return _build_eligible(
        project=project,
        anchor=run,
        cohort=[run],
        versions=versions,
        exclusions=exclusions,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=brand_ids,
        project_runs=[run],
    )


def _is_candidate_eligible(run: MonitorRun) -> bool:
    return (
        not run.is_deleted
        and run.status in _ELIGIBLE_TERMINAL
        and run.analysis_status in _ELIGIBLE_TERMINAL
        and run.fact_integrity_status == "passed"
        and run.completed_at is not None
        and run.fact_schema_version is not None
        and run.metric_version is not None
        and run.normalization_version is not None
    )


def _count_exclusions(
    project_runs: Sequence[MonitorRun],
    *,
    candidates: Sequence[MonitorRun],
) -> RunExclusionCounts:
    in_progress = 0
    integrity_failed = 0
    for run in project_runs:
        if run.is_deleted:
            continue
        if run.status in _IN_PROGRESS_STATUSES or run.analysis_status in {
            "pending",
            "running",
        }:
            in_progress += 1
            continue
        if (
            run.status in _ELIGIBLE_TERMINAL
            and run.analysis_status in _ELIGIBLE_TERMINAL
            and run.fact_integrity_status == "failed"
        ):
            integrity_failed += 1
    return RunExclusionCounts(
        in_progress=in_progress,
        incompatible=0,
        integrity_failed=integrity_failed,
    )


def _is_version_compatible(
    run: MonitorRun,
    versions: ScopeVersions,
    *,
    require_sentiment_compatible: bool,
    sentiment_version_by_run: Mapping[int, int | None],
) -> bool:
    if (
        run.prompt_set_version != versions.prompt_set_version
        or run.target_scope_version != versions.target_scope_version
        or run.collection_source != versions.collection_source
        or run.normalization_version != versions.normalization_version
        or run.metric_version != versions.metric_version
    ):
        return False
    if require_sentiment_compatible:
        run_sentiment = sentiment_version_by_run.get(run.id)
        if (
            versions.sentiment_analysis_version is None
            or run_sentiment != versions.sentiment_analysis_version
        ):
            return False
    return True


def _versions_from_run(
    run: MonitorRun,
    *,
    sentiment_analysis_version: int | None = None,
) -> ScopeVersions:
    return ScopeVersions(
        prompt_set_version=run.prompt_set_version,
        target_scope_version=run.target_scope_version,
        collection_source=run.collection_source,
        normalization_version=run.normalization_version,
        metric_version=run.metric_version,
        fact_schema_version=run.fact_schema_version,
        sentiment_analysis_version=sentiment_analysis_version,
    )


def _load_project_runs(
    db: Session,
    project_id: int,
    *,
    normalized_start: datetime | None,
    normalized_end: datetime | None,
    end_exclusive: bool,
    collection_source: str | None,
) -> list[MonitorRun]:
    conditions: list[Any] = [
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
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
    # 运行中可能尚无 completed_at；时间范围查询仍需统计 in_progress。
    # 无时间边界时加载项目全部未删除 Run。
    if normalized_start is not None or normalized_end is not None:
        # 也纳入无 completed_at 的 in-progress（通过 OR 会复杂化）；简化：另查 in-progress。
        timed = list(
            db.execute(
                select(MonitorRun)
                .where(*conditions, MonitorRun.completed_at.is_not(None))
                .order_by(MonitorRun.completed_at.asc(), MonitorRun.id.asc())
            )
            .scalars()
            .all()
        )
        in_progress = list(
            db.execute(
                select(MonitorRun).where(
                    MonitorRun.project_id == project_id,
                    MonitorRun.is_deleted.is_(False),
                    MonitorRun.status.in_(tuple(_IN_PROGRESS_STATUSES)),
                )
            )
            .scalars()
            .all()
        )
        by_id = {run.id: run for run in timed}
        for run in in_progress:
            by_id.setdefault(run.id, run)
        return list(by_id.values())

    return list(
        db.execute(
            select(MonitorRun)
            .where(*conditions)
            .order_by(MonitorRun.completed_at.asc().nulls_last(), MonitorRun.id.asc())
        )
        .scalars()
        .all()
    )


def _require_anchor_run(db: Session, project_id: int, anchor_run_id: int) -> MonitorRun:
    run = get_run(db, anchor_run_id)
    if run.project_id != project_id:
        raise BusinessException(code=40400, message="监测运行不存在")
    if not _is_candidate_eligible(run):
        raise BusinessException(
            code=40910,
            message="监测运行尚未就绪",
            status_code=409,
        )
    return run


def _run_sentiment_version(db: Session, run_id: int) -> int | None:
    versions = _sentiment_versions_for_runs(db, [run_id])
    return versions.get(run_id)


def _sentiment_versions_for_runs(
    db: Session, run_ids: Sequence[int]
) -> dict[int, int | None]:
    if not run_ids:
        return {}
    rows = db.execute(
        select(Observation.run_id, ObservationAnalysisState.analysis_version)
        .join(
            ObservationAnalysisState,
            ObservationAnalysisState.observation_id == Observation.id,
        )
        .where(
            Observation.run_id.in_(tuple(run_ids)),
            ObservationAnalysisState.analyzer_code == "sentiment",
            ObservationAnalysisState.analysis_version.is_not(None),
        )
    ).all()
    result: dict[int, int | None] = {run_id: None for run_id in run_ids}
    for run_id, version in rows:
        if result.get(run_id) is None:
            result[int(run_id)] = int(version)
    return result


def _resolve_prompt_filter(
    db: Session, project_id: int, prompt_ids: Collection[int] | None
) -> tuple[int, ...] | None:
    if prompt_ids is None:
        return None
    normalized = normalize_id_list(prompt_ids)
    if normalized is None:
        return None
    if not normalized:
        return ()
    resolved = resolve_filtered_prompt_ids(db, project_id, prompt_ids=normalized)
    return tuple(resolved or [])


def _resolve_platform_filter(
    db: Session, platform_codes: Collection[str] | None
) -> tuple[str, ...] | None:
    if platform_codes is None:
        return None
    normalized = normalize_string_list(platform_codes)
    if normalized is None:
        return None
    if not normalized:
        return ()
    owned = set(
        db.execute(
            select(AIPlatform.platform_code).where(
                AIPlatform.platform_code.in_(tuple(normalized)),
                AIPlatform.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return tuple(code for code in normalized if code in owned)


def _resolve_brand_filter(
    db: Session, project_id: int, brand_ids: Collection[int] | None
) -> tuple[int, ...] | None:
    if brand_ids is None:
        return None
    normalized = normalize_id_list(brand_ids)
    if normalized is None:
        return None
    if not normalized:
        return ()
    owned = set(
        db.execute(
            select(Brand.id).where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
                Brand.id.in_(tuple(normalized)),
            )
        )
        .scalars()
        .all()
    )
    return tuple(brand_id for brand_id in normalized if brand_id in owned)


def _empty_eligible(exclusions: RunExclusionCounts) -> EligibleRunScope:
    fingerprints = _compute_fingerprints(
        project_id=0,
        anchor_run_id=None,
        run_ids=(),
        versions=None,
        exclusions=exclusions,
        prompt_ids=None,
        platform_codes=None,
        brand_ids=None,
        meta_runs=(),
    )
    return EligibleRunScope(
        anchor_run_id=None,
        run_ids=(),
        run_dates=(),
        versions=None,
        exclusions=exclusions,
        data_fingerprint=fingerprints[0],
        scope_meta_fingerprint=fingerprints[1],
    )


def _build_eligible(
    *,
    project: MonitorProject,
    anchor: MonitorRun,
    cohort: list[MonitorRun],
    versions: ScopeVersions,
    exclusions: RunExclusionCounts,
    prompt_ids: Collection[int] | None,
    platform_codes: Collection[str] | None,
    brand_ids: Collection[int] | None,
    project_runs: Sequence[MonitorRun],
) -> EligibleRunScope:
    run_ids = tuple(run.id for run in cohort)
    run_dates = tuple(
        (run.id, _run_local_date(run.completed_at, project.timezone))
        for run in cohort
        if run.completed_at is not None
    )
    fingerprints = _compute_fingerprints(
        project_id=project.id,
        anchor_run_id=anchor.id,
        run_ids=run_ids,
        versions=versions,
        exclusions=exclusions,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=brand_ids,
        meta_runs=project_runs,
    )
    return EligibleRunScope(
        anchor_run_id=anchor.id,
        run_ids=run_ids,
        run_dates=run_dates,
        versions=versions,
        exclusions=exclusions,
        data_fingerprint=fingerprints[0],
        scope_meta_fingerprint=fingerprints[1],
    )


def _rebuild_with_filters(
    eligible: EligibleRunScope,
    *,
    project: MonitorProject,
    prompt_ids: tuple[int, ...] | None,
    platform_codes: tuple[str, ...] | None,
    brand_ids: tuple[int, ...] | None,
) -> EligibleRunScope:
    fingerprints = _compute_fingerprints(
        project_id=project.id,
        anchor_run_id=eligible.anchor_run_id,
        run_ids=eligible.run_ids,
        versions=eligible.versions,
        exclusions=eligible.exclusions,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
        brand_ids=brand_ids,
        meta_runs=(),
        meta_seed=eligible.scope_meta_fingerprint,
    )
    return EligibleRunScope(
        anchor_run_id=eligible.anchor_run_id,
        run_ids=eligible.run_ids,
        run_dates=eligible.run_dates,
        versions=eligible.versions,
        exclusions=eligible.exclusions,
        data_fingerprint=fingerprints[0],
        scope_meta_fingerprint=fingerprints[1],
    )


def _compute_fingerprints(
    *,
    project_id: int,
    anchor_run_id: int | None,
    run_ids: tuple[int, ...],
    versions: ScopeVersions | None,
    exclusions: RunExclusionCounts,
    prompt_ids: Collection[int] | None | tuple[int, ...] | None,
    platform_codes: Collection[str] | None | tuple[str, ...] | None,
    brand_ids: Collection[int] | None | tuple[int, ...] | None,
    meta_runs: Sequence[MonitorRun],
    meta_seed: str | None = None,
) -> tuple[str, str]:
    version_part = ""
    if versions is not None:
        version_part = "|".join(
            [
                versions.prompt_set_version,
                versions.target_scope_version or "",
                versions.collection_source,
                str(versions.normalization_version or ""),
                str(versions.metric_version or ""),
                str(versions.fact_schema_version or ""),
                str(versions.sentiment_analysis_version or ""),
            ]
        )
    prompts_part = _sorted_join(prompt_ids)
    platforms_part = _sorted_join(platform_codes)
    brands_part = _sorted_join(brand_ids)
    data_raw = (
        f"{project_id}|{anchor_run_id or ''}|"
        f"{','.join(str(run_id) for run_id in run_ids)}|"
        f"{version_part}|{prompts_part}|{platforms_part}|{brands_part}"
    )
    data_fingerprint = hashlib.sha256(data_raw.encode("utf-8")).hexdigest()

    if meta_seed is not None:
        meta_raw = (
            f"{meta_seed}|{exclusions.in_progress}|"
            f"{exclusions.incompatible}|{exclusions.integrity_failed}"
        )
    else:
        meta_parts = sorted(
            (
                f"{run.id}:{run.status}:{run.analysis_status}:"
                f"{run.fact_integrity_status or ''}"
                for run in meta_runs
                if not run.is_deleted
            )
        )
        meta_raw = (
            f"{project_id}|{'|'.join(meta_parts)}|"
            f"{exclusions.in_progress}|{exclusions.incompatible}|"
            f"{exclusions.integrity_failed}"
        )
    scope_meta_fingerprint = hashlib.sha256(meta_raw.encode("utf-8")).hexdigest()
    return data_fingerprint, scope_meta_fingerprint


def _sorted_join(values: Collection[Any] | None) -> str:
    if values is None:
        return "*"
    return ",".join(str(item) for item in sorted(values, key=str))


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


def observation_scope_payload(
    scope: ObservationScope,
    *,
    mode: Literal["single_run", "latest_run", "daily_latest", "compatible_cohort"],
    timezone: str,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> dict[str, Any]:
    """Serialize ObservationScope into API ``data_scope`` envelope."""
    eligible = scope.eligible
    versions = eligible.versions
    return {
        "mode": mode,
        "anchor_run_id": eligible.anchor_run_id,
        "run_ids": list(eligible.run_ids),
        "run_count": len(eligible.run_ids),
        "start_at": start_at,
        "end_at": end_at,
        "timezone": timezone,
        "prompt_set_version": versions.prompt_set_version if versions else None,
        "target_scope_version": versions.target_scope_version if versions else None,
        "collection_source": versions.collection_source if versions else None,
        "normalization_version": versions.normalization_version if versions else None,
        "metric_version": versions.metric_version if versions else None,
        "fact_schema_version": versions.fact_schema_version if versions else None,
        "excluded_in_progress_run_count": eligible.exclusions.in_progress,
        "excluded_incompatible_run_count": eligible.exclusions.incompatible,
        "excluded_integrity_failed_run_count": eligible.exclusions.integrity_failed,
    }


def resolve_scope_mode(
    *,
    run_id: int | None,
    start_at: datetime | None,
    end_at: datetime | None,
    latest_snapshot: bool,
) -> Literal["single_run", "latest_run", "daily_latest", "compatible_cohort"]:
    if run_id is not None:
        return "single_run"
    if latest_snapshot or (start_at is None and end_at is None):
        return "latest_run"
    return "compatible_cohort"
