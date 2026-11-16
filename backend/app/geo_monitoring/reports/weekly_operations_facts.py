"""周报运营复盘第 4～6 章：冻结基准与确定性事实构建。

职责边界：
- 受理阶段冻结自动来源或输入修订、报告周期及各基准 Run/Prompt/端点范围；
- 生成阶段按冻结范围一次性取数，复用现有品牌指标引擎、观察范围与作品引用
  读路径，输出可 JSON 序列化的版本化事实包；
- 所有比率由分子/分母重算，无分母返回 ``None``；百分点差在展示舍入前计算；
- 不调用 LLM、不写数据库、不读取生成域。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, exists, func, select
from sqlalchemy.orm import Session, aliased

from app.core.exceptions import BusinessException
from app.core.timezone import from_store, now_store, to_store
from app.geo_monitoring.models import (
    AIPlatform,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    TrackedWork,
    WorkCitationEvent,
)
from app.geo_monitoring.observation_models import (
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.reports.competitive_periodic_scope import (
    build_competitive_scope_snapshot_from_frozen,
    evaluate_scope_comparability,
    is_fresh_scope_snapshot,
)
from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_TIMEZONE,
    compute_previous_period,
)
from app.geo_monitoring.reports.report_source_optimization import canonical_json_hash
from app.geo_monitoring.reports.weekly_answer_elements import build_answer_element_hints, detect_answer_elements
from app.geo_monitoring.services.brand_scope import (
    BrandComparisonScope,
    configured_metric_key,
)
from app.geo_monitoring.services.metric_engine import (
    aggregate_brand_metrics_by_period_filters,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_frozen_observation_scope,
    resolve_observation_scope,
)
from app.geo_monitoring.services.work_citation_projection_read import (
    ResolvedCitationQueryScope,
    realtime_complete_scope,
    resolve_citation_query_scope,
)
from app.geo_monitoring.services.work_citation_tracking import (
    _projection_read_enabled,
)
from app.geo_monitoring.weekly_report_input_models import WeeklyReportInput

WEEKLY_OPERATIONS_SCOPE_SCHEMA_VERSION = 1
# v2：作品引用事实增加 actual_ 实际引用口径；范围 schema 不随本需求机械升级。
WEEKLY_OPERATIONS_FACTS_SCHEMA_VERSION = 2
WEEKLY_OPERATIONS_SNAPSHOT_SCHEMA_VERSION = 1

# 样本与选组上限（方案 §4.2）
MAX_AUTO_GROUPS = 4
MAX_TOTAL_GROUPS = 6
MAX_SAMPLES_PER_PERIOD = 12
MIN_PAIRED_SAMPLES_FOR_CONCLUSION = 5
MAX_OBSERVATION_EXCERPT_CHARS = 160

_METRIC_MENTION = "mention_rate"
_METRIC_TOP3 = "top3_rate"
_BASELINE_UNAVAILABLE = "baseline_unavailable"
_PERCENT_QUANT = Decimal("0.01")
_RATE_QUANT = Decimal("0.0001")
_UTC = ZoneInfo("UTC")

_TAG_LABELS = {
    "distance": "距离约束",
    "route": "路线",
    "age": "年龄",
    "budget": "预算",
    "season": "季节",
    "weather": "天气",
    "activity": "活动",
    "ticket": "门票",
    "poi_card": "POI 卡片",
    "other": "其他",
}
OWNER_ROLE_LABELS = {
    "brand_side": "品牌方",
    "optimization_team": "优化团队",
    "monitoring_team": "监测团队",
}
CLAIM_STATUS_LABELS = {
    "observed": "已观察",
    "hypothesis": "待验证假设",
    "platform_confirmed": "平台公开确认",
}


class WeeklyOperationsScopeError(BusinessException):
    """冻结范围或运营材料身份不合格（数据完整性错误，不静默回退）。"""

    def __init__(self, message: str, *, fields: list[str] | None = None) -> None:
        super().__init__(
            message=message,
            code=40928,
            status_code=409,
            data={"fields": fields} if fields else None,
        )


@dataclass(frozen=True)
class WeeklyOperationsBaseline:
    key: str
    label: str
    kind: str
    selector: str
    period_start: datetime
    period_end: datetime
    run_ids: tuple[int, ...]
    prompt_ids: tuple[int, ...] | None
    platform_codes: tuple[str, ...] | None
    comparable: bool
    reason_code: str | None
    reason_text: str | None
    data_completeness: str
    collection_modes_known: bool
    collection_mode_changed: bool
    region_code: str | None
    region_changed: bool

    def to_payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "selector": self.selector,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "run_ids": list(self.run_ids),
            "prompt_ids": list(self.prompt_ids) if self.prompt_ids else None,
            "platform_codes": (
                list(self.platform_codes) if self.platform_codes else None
            ),
            "comparable": self.comparable,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "data_completeness": self.data_completeness,
            "collection_modes_known": self.collection_modes_known,
            "collection_mode_changed": self.collection_mode_changed,
            "region_code": self.region_code,
            "region_changed": self.region_changed,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "WeeklyOperationsBaseline":
        return cls(
            key=str(payload["key"]),
            label=str(payload.get("label") or payload["key"]),
            kind=str(payload.get("kind") or "milestone"),
            selector=str(payload.get("selector") or "daily_latest"),
            period_start=datetime.fromisoformat(payload["period_start"]),
            period_end=datetime.fromisoformat(payload["period_end"]),
            run_ids=tuple(int(value) for value in payload.get("run_ids") or ()),
            prompt_ids=(
                tuple(int(value) for value in payload["prompt_ids"])
                if payload.get("prompt_ids")
                else None
            ),
            platform_codes=(
                tuple(str(value) for value in payload["platform_codes"])
                if payload.get("platform_codes")
                else None
            ),
            comparable=bool(payload.get("comparable")),
            reason_code=payload.get("reason_code"),
            reason_text=payload.get("reason_text"),
            data_completeness=str(payload.get("data_completeness") or "unavailable"),
            collection_modes_known=bool(payload.get("collection_modes_known")),
            collection_mode_changed=bool(payload.get("collection_mode_changed")),
            region_code=payload.get("region_code"),
            region_changed=bool(payload.get("region_changed")),
        )


@dataclass(frozen=True)
class WeeklyOperationsScope:
    schema_version: int
    report_id: int | None
    project_id: int
    generation_no: int
    report_type: str
    period_start: datetime
    period_end: datetime
    timezone: str
    input_revision_id: int | None
    input_revision_no: int | None
    input_hash: str
    cutoff_at: datetime
    current_run_ids: tuple[int, ...]
    current_prompt_ids: tuple[int, ...] | None
    current_platform_codes: tuple[str, ...] | None
    baselines: tuple[WeeklyOperationsBaseline, ...]
    cross_week_revisions: tuple[dict[str, Any], ...] = ()
    automatic_payload: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "report_id": self.report_id,
            "project_id": self.project_id,
            "generation_no": self.generation_no,
            "report_type": self.report_type,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "timezone": self.timezone,
            "input_revision_id": self.input_revision_id,
            "input_revision_no": self.input_revision_no,
            "input_hash": self.input_hash,
            "cutoff_at": self.cutoff_at.isoformat(),
            "current_run_ids": list(self.current_run_ids),
            "current_prompt_ids": (
                list(self.current_prompt_ids) if self.current_prompt_ids else None
            ),
            "current_platform_codes": (
                list(self.current_platform_codes)
                if self.current_platform_codes
                else None
            ),
            "baselines": [baseline.to_payload() for baseline in self.baselines],
            "cross_week_revisions": list(self.cross_week_revisions),
            "automatic_payload": self.automatic_payload,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "WeeklyOperationsScope":
        return cls(
            schema_version=int(payload["schema_version"]),
            report_id=payload.get("report_id"),
            project_id=int(payload["project_id"]),
            generation_no=int(payload.get("generation_no") or 1),
            report_type=str(payload.get("report_type") or "weekly"),
            period_start=datetime.fromisoformat(payload["period_start"]),
            period_end=datetime.fromisoformat(payload["period_end"]),
            timezone=str(payload.get("timezone") or PERIODIC_REPORT_TIMEZONE),
            input_revision_id=(
                int(payload["input_revision_id"])
                if payload["input_revision_id"] is not None else None
            ),
            input_revision_no=(
                int(payload["input_revision_no"])
                if payload["input_revision_no"] is not None else None
            ),
            input_hash=str(payload["input_hash"]),
            cutoff_at=datetime.fromisoformat(payload["cutoff_at"]),
            current_run_ids=tuple(int(v) for v in payload["current_run_ids"]),
            current_prompt_ids=(
                tuple(int(v) for v in payload["current_prompt_ids"])
                if payload.get("current_prompt_ids")
                else None
            ),
            current_platform_codes=(
                tuple(str(v) for v in payload["current_platform_codes"])
                if payload.get("current_platform_codes")
                else None
            ),
            baselines=tuple(
                WeeklyOperationsBaseline.from_payload(item)
                for item in payload.get("baselines") or ()
            ),
            cross_week_revisions=tuple(payload.get("cross_week_revisions") or ()),
            automatic_payload=payload.get("automatic_payload"),
        )


@dataclass(frozen=True)
class WeeklyOperationsFacts:
    payload: dict[str, Any]
    schema_version: int = WEEKLY_OPERATIONS_FACTS_SCHEMA_VERSION

    def to_payload(self) -> dict[str, Any]:
        return self.payload


# ---------- 受理冻结 ----------


def _project_timezone(db: Session, project_id: int) -> str:
    project = db.get(MonitorProject, project_id)
    if project is None:
        raise WeeklyOperationsScopeError("监测项目不存在", fields=["project_id"])
    return project.timezone or PERIODIC_REPORT_TIMEZONE


def _scope_runs(db: Session, run_ids: tuple[int, ...]) -> list[MonitorRun]:
    if not run_ids:
        return []
    rows = db.execute(
        select(MonitorRun).where(MonitorRun.id.in_(run_ids))
    ).scalars().all()
    by_id = {row.id: row for row in rows}
    return [by_id[run_id] for run_id in run_ids if run_id in by_id]


def _collection_modes(runs: list[MonitorRun]) -> dict[str, str]:
    modes: dict[str, str] = {}
    for run in runs:
        for code, mode in (run.provider_mode_by_platform or {}).items():
            if mode:
                modes.setdefault(str(code), str(mode))
    return modes


def _regions(runs: list[MonitorRun]) -> set[str]:
    return {str(run.region_code) for run in runs if run.region_code}


def _completeness(runs: list[MonitorRun]) -> str:
    if not runs:
        return "unavailable"
    if all(run.analysis_status == "completed" for run in runs):
        return "complete"
    return "partial"


def _summarize_scope(db: Session, scope: ObservationScope | None):
    if scope is None or not scope.eligible.run_ids or scope.eligible.anchor_run_id is None:
        return None
    from app.geo_monitoring.reports.competitive_periodic_scope import (
        _summarize_period_runs,
    )

    return _summarize_period_runs(db, scope)


def _baseline_from_scope(
    db: Session,
    *,
    key: str,
    label: str,
    kind: str,
    selector: str,
    period_start: datetime,
    period_end: datetime,
    scope: ObservationScope | None,
    current_summary,
    current_data_status: str,
    brand_scope: BrandComparisonScope | None,
    fallback_run_ids: tuple[int, ...] = (),
) -> WeeklyOperationsBaseline:
    run_ids = tuple(scope.eligible.run_ids) if scope is not None else fallback_run_ids
    runs = _scope_runs(db, run_ids)
    baseline_summary = _summarize_scope(db, scope)
    data_status = _completeness(runs)
    comparison = evaluate_scope_comparability(
        current_summary,
        baseline_summary,
        current_data_status=current_data_status,
        previous_data_status=(data_status if baseline_summary is not None else None),
    )
    collection_modes_known = bool(_collection_modes(runs))
    collection_mode_changed = False
    region_changed = False
    regions = _regions(runs)
    if comparison.comparable:
        current_modes = _collection_modes(
            _scope_runs(db, tuple(current_summary.run_ids)) if current_summary else []
        )
        if current_modes and collection_modes_known and current_modes != _collection_modes(runs):
            comparison = comparison.__class__(
                False, "collection_mode_changed", "两期可知的采集模式不一致，无法环比"
            )
            collection_mode_changed = True
        current_regions = _regions(
            _scope_runs(db, tuple(current_summary.run_ids)) if current_summary else []
        )
        if current_regions and regions and current_regions != regions:
            comparison = comparison.__class__(
                False, "region_changed", "两期可知的采集地区不一致，无法环比"
            )
            region_changed = True
        if scope is not None and brand_scope is not None:
            baseline_brand = getattr(scope, "brand_comparison_scope", None)
            if (
                baseline_brand is not None
                and baseline_brand.fingerprint != brand_scope.fingerprint
            ):
                comparison = comparison.__class__(
                    False, "brand_scope_changed", "两期品牌比较范围不一致，无法环比"
                )
    return WeeklyOperationsBaseline(
        key=key,
        label=label,
        kind=kind,
        selector=selector,
        period_start=period_start,
        period_end=period_end,
        run_ids=run_ids,
        prompt_ids=tuple(scope.prompt_ids) if scope and scope.prompt_ids else None,
        platform_codes=(
            tuple(scope.platform_codes) if scope and scope.platform_codes else None
        ),
        comparable=comparison.comparable,
        reason_code=comparison.reason_code,
        reason_text=comparison.reason_text,
        data_completeness=data_status,
        collection_modes_known=collection_modes_known,
        collection_mode_changed=collection_mode_changed,
        region_code=sorted(regions)[0] if len(regions) == 1 else None,
        region_changed=region_changed,
    )


def _resolve_current_scope(
    db: Session, report, report_type: str, timezone: str
) -> tuple[ObservationScope, BrandComparisonScope | None]:
    snapshot = report.data_scope_snapshot
    if is_fresh_scope_snapshot(snapshot):
        rebuilt = build_competitive_scope_snapshot_from_frozen(
            db, project_id=report.project_id, data_scope_snapshot=snapshot
        )
        if rebuilt.current_scope is None:
            raise WeeklyOperationsScopeError(
                "报告冻结范围缺少本期有效数据", fields=["data_scope_snapshot"]
            )
        return rebuilt.current_scope, rebuilt.brand_comparison_scope
    prompt_ids = None
    if isinstance(snapshot, dict) and snapshot.get("prompt_ids"):
        prompt_ids = tuple(int(pid) for pid in snapshot["prompt_ids"])
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=report.project_id,
            start_at=report.period_start,
            end_at=report.period_end,
            end_exclusive=True,
            prompt_ids=prompt_ids,
        ),
    )
    scope = attach_brand_comparison_scope(db, scope)
    return scope, scope.brand_comparison_scope


def _resolve_named_baseline_scope(
    db: Session,
    *,
    project_id: int,
    prompt_ids: tuple[int, ...] | None,
    platform_codes: tuple[str, ...] | None,
    start_at: datetime,
    end_at: datetime,
    fixed_run_ids: tuple[int, ...] | None,
) -> ObservationScope:
    if fixed_run_ids:
        return resolve_frozen_observation_scope(
            db,
            project_id=project_id,
            run_ids=fixed_run_ids,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
        )
    return resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
            end_exclusive=True,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
        ),
    )


def _weekly_input_weeks(
    start_at: datetime, end_at: datetime, timezone: str
) -> list[tuple[datetime, datetime]]:
    """把 [start_at, end_at) 按项目时区自然周切成 (UTC) 边界列表。"""
    zone = ZoneInfo(timezone)
    local_start = from_store(start_at).astimezone(zone)
    local_end = from_store(end_at).astimezone(zone)
    # 对齐到项目时区的自然周起点（周一 00:00），避免从专项任意起始日切出
    # 非自然周窗口而查不到相交周的运营材料。
    cursor = (local_start - timedelta(days=local_start.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    weeks: list[tuple[datetime, datetime]] = []
    while cursor < local_end and len(weeks) < 12:
        next_cursor = cursor + timedelta(days=7)
        # 相交周按完整自然周查询；材料行的周期边界也是完整自然周，
        # 不能用专项结束日截断周窗口，否则查不到该周已确认材料。
        weeks.append((cursor.astimezone(_UTC), next_cursor.astimezone(_UTC)))
        cursor = next_cursor
    return weeks


def _resolve_cross_week_revisions(
    db: Session,
    *,
    scope: WeeklyOperationsScope,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], ...]:
    from app.geo_monitoring.services.weekly_report_inputs import (
        get_latest_weekly_report_input,
    )

    current_start = scope.period_start
    current_end = scope.period_end
    wanted: dict[tuple[datetime, datetime], int] = {}
    for campaign in payload.get("campaigns") or []:
        start = datetime.fromisoformat(campaign["start_at"])
        end = datetime.fromisoformat(campaign["end_at"])
        for week_start, week_end in _weekly_input_weeks(start, end, scope.timezone):
            if week_start >= from_store(current_start) and week_end <= from_store(current_end):
                continue
            wanted.setdefault((week_start, week_end), 0)
    resolved: list[dict[str, Any]] = []
    for (week_start, week_end) in sorted(wanted):
        row = get_latest_weekly_report_input(
            db, scope.project_id, week_start, week_end
        )
        if row is None:
            resolved.append(
                {
                    "period_start": week_start.isoformat(),
                    "period_end": week_end.isoformat(),
                    "revision_id": None,
                    "revision_no": None,
                }
            )
        else:
            resolved.append(
                {
                    "period_start": week_start.isoformat(),
                    "period_end": week_end.isoformat(),
                    "revision_id": row.id,
                    "revision_no": row.revision_no,
                }
            )
    return tuple(resolved)


def _automatic_weekly_payload(db: Session, report) -> dict[str, Any]:
    """从本项目追踪作品组装事实；不创建人工材料或推断自有投放归属。"""
    works = db.execute(
        select(
            TrackedWork.id, TrackedWork.title, TrackedWork.source_url,
            TrackedWork.normalized_domain, TrackedWork.published_at,
        ).where(
            TrackedWork.project_id == report.project_id,
            TrackedWork.is_deleted.is_(False),
            (TrackedWork.published_at < report.period_end)
            | TrackedWork.published_at.is_(None),
        ).order_by(TrackedWork.id)
    ).all()
    publications = []
    historical_ids = []
    undated = 0
    for work in works:
        if work.published_at is None:
            undated += 1
            continue
        if from_store(work.published_at) < from_store(report.period_start):
            historical_ids.append(work.id)
            continue
        publications.append({
            "entry_key": f"tracked-work-{work.id}",
            "channel_code": work.normalized_domain,
            "title": work.title,
            "publication_url": work.source_url,
            "published_at": from_store(work.published_at).isoformat(),
            "status": "published",
            "tracked_work_id": work.id,
        })
    return {
        "publication_coverage": "partial",
        "publications": publications,
        "legacy_promoted_work_ids": historical_ids,
        "undated_work_count": undated,
    }


def freeze_weekly_operations_scope(
    db: Session,
    report,
    input_revision: WeeklyReportInput | None = None,
) -> WeeklyOperationsScope:
    """冻结自动数据库事实或兼容的人工修订、当前范围与全部基准（只读）。"""
    if input_revision is not None and input_revision.project_id != report.project_id:
        raise WeeklyOperationsScopeError(
            "运营材料不属于当前报告项目", fields=["input_revision_id"]
        )
    if input_revision is not None and (
        not _same_instant(input_revision.period_start, report.period_start)
        or not _same_instant(input_revision.period_end, report.period_end)
    ):
        raise WeeklyOperationsScopeError(
            "运营材料周期与报告周期不一致", fields=["period_start", "period_end"]
        )
    timezone = _project_timezone(db, report.project_id)
    report_type = report.report_type
    current_scope, brand_scope = _resolve_current_scope(
        db, report, report_type, timezone
    )
    current_summary = _summarize_scope(db, current_scope)
    if current_summary is None:
        raise WeeklyOperationsScopeError(
            "报告周期无有效监测数据", fields=["current.run_ids"]
        )
    current_data_status = _completeness(_scope_runs(db, current_summary.run_ids))
    prompt_ids = (
        tuple(int(pid) for pid in report.data_scope_snapshot.get("prompt_ids"))
        if isinstance(report.data_scope_snapshot, dict)
        and report.data_scope_snapshot.get("prompt_ids")
        else None
    )
    current_platform_codes = (
        tuple(sorted(current_scope.platform_codes))
        if current_scope.platform_codes
        else None
    )

    previous_start, previous_end = compute_previous_period(
        report_type, report.period_start
    )
    baselines: list[WeeklyOperationsBaseline] = []
    payload = (
        input_revision.payload or {} if input_revision is not None
        else _automatic_weekly_payload(db, report)
    )
    refs = list(payload.get("baseline_refs") or [])
    previous_ref = next(
        (ref for ref in refs if ref.get("kind") == "previous" or ref.get("key") == "previous"),
        None,
    )
    previous_fixed = (
        tuple(int(rid) for rid in previous_ref.get("run_ids") or ())
        if previous_ref and previous_ref.get("selector") == "fixed_runs"
        else None
    )
    previous_scope = None
    previous_reason = None
    if previous_fixed:
        try:
            previous_scope = _resolve_named_baseline_scope(
                db,
                project_id=report.project_id,
                prompt_ids=prompt_ids,
                platform_codes=None,
                start_at=previous_start,
                end_at=previous_end,
                fixed_run_ids=previous_fixed,
            )
        except BusinessException:
            previous_reason = "baseline_unavailable"
    else:
        # 紧邻上期优先使用本报告已冻结的 v4 范围，避免 Worker 与受理时重选 Run。
        frozen_previous = None
        if is_fresh_scope_snapshot(report.data_scope_snapshot):
            previous_ids = report.data_scope_snapshot.get("previous", {}).get(
                "run_ids"
            ) or []
            if previous_ids:
                frozen_previous = tuple(int(rid) for rid in previous_ids)
        if frozen_previous:
            try:
                previous_scope = resolve_frozen_observation_scope(
                    db,
                    project_id=report.project_id,
                    run_ids=frozen_previous,
                    prompt_ids=prompt_ids,
                )
            except BusinessException:
                previous_reason = "baseline_unavailable"
        else:
            previous_scope = resolve_observation_scope(
                db,
                ObservationScopeRequest(
                    project_id=report.project_id,
                    start_at=previous_start,
                    end_at=previous_end,
                    end_exclusive=True,
                    prompt_ids=prompt_ids,
                ),
            )
    if previous_scope is not None:
        previous_scope = attach_brand_comparison_scope(
            db, previous_scope, frozen_scope=brand_scope
        )
    previous_baseline = _baseline_from_scope(
        db,
        key="previous",
        label=(previous_ref or {}).get("label") or "紧邻上期",
        kind="previous",
        selector="fixed_runs" if previous_fixed else "daily_latest",
        period_start=previous_start,
        period_end=previous_end,
        scope=previous_scope,
        current_summary=current_summary,
        current_data_status=current_data_status,
        brand_scope=brand_scope,
        fallback_run_ids=previous_fixed or (),
    )
    if previous_reason is not None:
        previous_baseline = _replace_baseline_reason(
            previous_baseline, previous_reason, "上期冻结数据范围已不可用"
        )
    baselines.append(previous_baseline)

    for ref in refs:
        key = str(ref.get("key") or "")
        if not key or key == "previous" or ref.get("kind") == "previous":
            continue
        start = datetime.fromisoformat(ref["start_at"])
        end = datetime.fromisoformat(ref["end_at"])
        fixed = (
            tuple(int(rid) for rid in ref.get("run_ids") or ())
            if ref.get("selector") == "fixed_runs"
            else None
        )
        baseline_scope = None
        unavailable = False
        try:
            baseline_scope = _resolve_named_baseline_scope(
                db,
                project_id=report.project_id,
                prompt_ids=prompt_ids,
                platform_codes=(
                    tuple(ref["platform_codes"]) if ref.get("platform_codes") else None
                ),
                start_at=start,
                end_at=end,
                fixed_run_ids=fixed,
            )
        except BusinessException:
            unavailable = True
        if baseline_scope is not None:
            baseline_scope = attach_brand_comparison_scope(
                db, baseline_scope, frozen_scope=brand_scope
            )
        baseline = _baseline_from_scope(
            db,
            key=key,
            label=str(ref.get("label") or key),
            kind=str(ref.get("kind") or "milestone"),
            selector=str(ref.get("selector") or "daily_latest"),
            period_start=start,
            period_end=end,
            scope=baseline_scope,
            current_summary=current_summary,
            current_data_status=current_data_status,
            brand_scope=brand_scope,
            fallback_run_ids=fixed or (),
        )
        if unavailable:
            baseline = _replace_baseline_reason(
                baseline, _BASELINE_UNAVAILABLE, "基准数据范围已不可用"
            )
        elif fixed and baseline_scope is None:
            baseline = _replace_baseline_reason(
                baseline, _BASELINE_UNAVAILABLE, "基准 Run 已不可用"
            )
        baselines.append(baseline)

    scope = WeeklyOperationsScope(
        schema_version=WEEKLY_OPERATIONS_SCOPE_SCHEMA_VERSION if input_revision else 2,
        report_id=getattr(report, "id", None),
        project_id=report.project_id,
        generation_no=int(getattr(report, "generation_no", 1) or 1),
        report_type=report_type,
        period_start=to_store(report.period_start),
        period_end=to_store(report.period_end),
        timezone=timezone,
        input_revision_id=input_revision.id if input_revision else None,
        input_revision_no=input_revision.revision_no if input_revision else None,
        input_hash=(input_revision.payload_hash if input_revision else canonical_json_hash(payload)),
        cutoff_at=now_store(),
        current_run_ids=tuple(current_summary.run_ids),
        current_prompt_ids=prompt_ids,
        current_platform_codes=current_platform_codes,
        baselines=tuple(baselines),
        automatic_payload=payload if input_revision is None else None,
    )
    cross = _resolve_cross_week_revisions(db, scope=scope, payload=payload)
    return WeeklyOperationsScope(
        **{**scope.__dict__, "cross_week_revisions": cross}
    )


def _replace_baseline_reason(
    baseline: WeeklyOperationsBaseline, reason_code: str, reason_text: str
) -> WeeklyOperationsBaseline:
    return WeeklyOperationsBaseline(
        **{
            **baseline.__dict__,
            "comparable": False,
            "reason_code": reason_code,
            "reason_text": reason_text,
        }
    )


def _same_instant(left: datetime, right: datetime) -> bool:
    return to_store(left) == to_store(right)


# ---------- 事实构建 ----------


def _rate_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(_RATE_QUANT), "f")


def _pp_delta(current: Decimal | None, baseline: Decimal | None) -> str | None:
    if current is None or baseline is None:
        return None
    delta = ((current - baseline) * 100).quantize(_PERCENT_QUANT, rounding=ROUND_HALF_UP)
    if delta == 0:
        return "0.00"
    return f"{'+' if delta > 0 else ''}{delta}"


def _target_aggregates(
    db: Session,
    scope: ObservationScope,
    period_key: str,
) -> dict[tuple[Any, Any], dict[str, Any]]:
    """每核心词 × 平台的目标品牌指标（复用统一指标引擎）。"""
    if not scope.eligible.run_ids:
        return {}
    brand_scope = scope.brand_comparison_scope
    if brand_scope is None:
        return {}
    target_key = configured_metric_key(brand_scope.target.brand_id)
    grouped = aggregate_brand_metrics_by_period_filters(
        db,
        scope,
        [_METRIC_MENTION, _METRIC_TOP3],
        group_by=("core_keyword_id", "platform_code"),
        period_of_run={run_id: period_key for run_id in scope.eligible.run_ids},
    )
    out: dict[tuple[Any, Any], dict[str, Any]] = {}
    for cell, aggregates in grouped.items():
        entry = out.setdefault(
            cell,
            {
                "mention_rate": None,
                "mention_numerator": None,
                "mention_denominator": None,
                "top3_rate": None,
                "top3_numerator": None,
                "top3_denominator": None,
                "data_status": "unavailable",
            },
        )
        for aggregate in aggregates:
            if aggregate.group_key[-1] != target_key:
                continue
            if aggregate.metric_code == _METRIC_MENTION:
                entry.update(
                    mention_rate=aggregate.metric_value,
                    mention_numerator=_int_or_none(aggregate.numerator),
                    mention_denominator=_int_or_none(aggregate.denominator),
                )
            elif aggregate.metric_code == _METRIC_TOP3:
                entry.update(
                    top3_rate=aggregate.metric_value,
                    top3_numerator=_int_or_none(aggregate.numerator),
                    top3_denominator=_int_or_none(aggregate.denominator),
                    data_status=aggregate.data_status,
                )
        if entry["mention_denominator"] is None and entry["mention_numerator"] is None:
            entry["data_status"] = "unavailable"
    return out


def _int_or_none(value: Decimal | None) -> int | None:
    if value is None:
        return None
    return int(value)


def _load_labels(db: Session, project_id: int, rows) -> tuple[dict[int, str], dict[str, str]]:
    keyword_ids = {
        row[0] for row in rows if row[0] is not None
    }
    keyword_map = {}
    if keyword_ids:
        keyword_map = {
            item.id: item.keyword
            for item in db.execute(
                select(CoreKeyword).where(CoreKeyword.id.in_(tuple(keyword_ids)))
            ).scalars().all()
        }
    platform_codes = {str(row[1]) for row in rows}
    platform_map = {}
    if platform_codes:
        platform_map = {
            item.platform_code: item.platform_name
            for item in db.execute(
                select(AIPlatform).where(AIPlatform.platform_code.in_(tuple(platform_codes)))
            ).scalars().all()
        }
    return keyword_map, platform_map


def _scope_for_baseline(db: Session, project_id: int, baseline, brand_scope):
    if not baseline.run_ids:
        return None
    try:
        scope = resolve_frozen_observation_scope(
            db,
            project_id=project_id,
            run_ids=baseline.run_ids,
            prompt_ids=baseline.prompt_ids,
            platform_codes=baseline.platform_codes,
        )
    except BusinessException:
        return None
    return attach_brand_comparison_scope(db, scope, frozen_scope=brand_scope)


def _baseline_metric_rows(
    db: Session,
    scope: WeeklyOperationsScope,
    *,
    current_scope: ObservationScope,
    brand_scope: BrandComparisonScope | None,
) -> list[dict[str, Any]]:
    current_metrics = _target_aggregates(db, current_scope, "current")
    baseline_metrics: dict[str, dict[tuple[Any, Any], dict[str, Any]]] = {}
    baseline_available: dict[str, bool] = {}
    for baseline in scope.baselines:
        baseline_scope = _scope_for_baseline(db, scope.project_id, baseline, brand_scope)
        baseline_available[baseline.key] = baseline_scope is not None
        baseline_metrics[baseline.key] = (
            _target_aggregates(db, baseline_scope, baseline.key)
            if baseline_scope is not None
            else {}
        )
    cells = set(current_metrics)
    for metrics in baseline_metrics.values():
        cells |= set(metrics)
    keyword_map, platform_map = _load_labels(
        db, scope.project_id, [(cell[0], cell[1]) for cell in cells]
    )
    rows: list[dict[str, Any]] = []
    for baseline in scope.baselines:
        for cell in sorted(
            cells,
            key=lambda item: (
                (1, "") if item[0] is None else (0, str(item[0])),
                str(item[1]),
            ),
        ):
            current = current_metrics.get(cell) or {}
            baseline_values = baseline_metrics[baseline.key].get(cell) or {}
            # 冻结后基准 Run 若不再可用，按不可比处理，不以缺失值静默参与差值
            available = baseline_available[baseline.key]
            comparable = baseline.comparable and (
                available or not baseline.run_ids
            )
            reason_code = baseline.reason_code
            reason_text = baseline.reason_text
            if baseline.run_ids and not available:
                comparable = False
                reason_code = _BASELINE_UNAVAILABLE
                reason_text = "基准数据范围已不可用"
            delta_mention = (
                _pp_delta(current.get("mention_rate"), baseline_values.get("mention_rate"))
                if comparable
                else None
            )
            delta_top3 = (
                _pp_delta(current.get("top3_rate"), baseline_values.get("top3_rate"))
                if comparable
                else None
            )
            rows.append(
                {
                    "fact_key": (
                        f"metric:{cell[0] if cell[0] is not None else 'unclassified'}:"
                        f"{cell[1]}:{baseline.key}"
                    ),
                    "core_keyword_id": cell[0],
                    "core_keyword": keyword_map.get(cell[0], "未归类"),
                    "platform_code": str(cell[1]),
                    "platform_name": platform_map.get(str(cell[1]), str(cell[1])),
                    "baseline_key": baseline.key,
                    "baseline_label": baseline.label,
                    "current": {
                        "mention_rate": _rate_text(current.get("mention_rate")),
                        "mention_numerator": current.get("mention_numerator"),
                        "mention_denominator": current.get("mention_denominator"),
                        "top3_rate": _rate_text(current.get("top3_rate")),
                        "top3_numerator": current.get("top3_numerator"),
                        "top3_denominator": current.get("top3_denominator"),
                        "data_status": current.get("data_status", "unavailable"),
                    },
                    "baseline": {
                        "mention_rate": _rate_text(baseline_values.get("mention_rate")),
                        "mention_numerator": baseline_values.get("mention_numerator"),
                        "mention_denominator": baseline_values.get("mention_denominator"),
                        "top3_rate": _rate_text(baseline_values.get("top3_rate")),
                        "top3_numerator": baseline_values.get("top3_numerator"),
                        "top3_denominator": baseline_values.get("top3_denominator"),
                        "data_status": baseline_values.get("data_status", "unavailable"),
                    },
                    # 扁平字段便于模板与断言（值为基准期）
                    "mention_rate": _rate_text(baseline_values.get("mention_rate")),
                    "top3_rate": _rate_text(baseline_values.get("top3_rate")),
                    "denominator": baseline_values.get("mention_denominator"),
                    "delta_mention_pp": delta_mention,
                    "delta_top3_pp": delta_top3,
                    "comparable": comparable,
                    "reason_code": reason_code,
                    "reason_text": reason_text,
                    "data_completeness": baseline.data_completeness,
                }
            )
    return rows


# ---------- 发布台账与交叉统计 ----------


def _published_entries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for item in payload.get("publications") or []
        if item.get("status") == "published"
    ]


def _entry_identity(item: dict[str, Any]) -> tuple[str, str]:
    channel = str(item.get("channel_code") or "")
    if item.get("platform_post_id"):
        return (channel, f"post:{item['platform_post_id']}")
    if item.get("publication_url"):
        return (channel, f"url:{item['publication_url']}")
    return (channel, f"entry:{item.get('entry_key')}")


def _cross_week_payloads(
    db: Session, scope: WeeklyOperationsScope
) -> tuple[list[dict[str, Any]], set[tuple[datetime, datetime]]]:
    payloads: list[dict[str, Any]] = []
    missing: set[tuple[datetime, datetime]] = set()
    for item in scope.cross_week_revisions:
        if item.get("revision_id") is None:
            missing.add(
                (
                    datetime.fromisoformat(item["period_start"]),
                    datetime.fromisoformat(item["period_end"]),
                )
            )
            continue
        row = db.get(WeeklyReportInput, int(item["revision_id"]))
        if row is None or row.project_id != scope.project_id:
            missing.add(
                (
                    datetime.fromisoformat(item["period_start"]),
                    datetime.fromisoformat(item["period_end"]),
                )
            )
            continue
        payloads.append(row.payload or {})
    return payloads, missing


def _publication_facts(
    db: Session,
    scope: WeeklyOperationsScope,
    payload: dict[str, Any],
    cross_payloads: list[dict[str, Any]],
    missing_cross_weeks: set[tuple[datetime, datetime]],
    *,
    promoted_work_ids: list[int],
    cited_work_count: int,
    actual_cited_work_count: int,
    matched_answer_count: int,
    actual_matched_answer_count: int | None,
) -> dict[str, Any]:
    published = _published_entries(payload)
    coverage = str(payload.get("publication_coverage") or "unknown")
    published_total = len(published)
    automatic = scope.automatic_payload is not None
    if automatic:
        headline = f"本周已登记追踪作品 {published_total} 篇"
    elif coverage == "complete" and published_total == 0:
        headline = "本周发布 0 篇"
    elif coverage == "unknown":
        headline = "投放量待核实"
    elif coverage == "partial":
        headline = f"已登记 {published_total} 篇"
    else:
        headline = f"本周发布 {published_total} 篇"

    channel_counts: dict[str, int] = {}
    for item in published:
        channel = str(item.get("channel_code") or "unknown")
        channel_counts[channel] = channel_counts.get(channel, 0) + 1
    channel_distribution = [
        {"channel_code": channel, "count": count}
        for channel, count in sorted(channel_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    all_payloads = [payload, *cross_payloads]
    campaign_names = {
        str(campaign.get("campaign_key")): str(campaign.get("name") or campaign.get("campaign_key"))
        for candidate in all_payloads
        for campaign in candidate.get("campaigns") or []
        if campaign.get("campaign_key")
    }
    campaign_distribution: list[dict[str, Any]] = []
    for campaign in payload.get("campaigns") or []:
        campaign_key = str(campaign.get("campaign_key"))
        current_entries = [
            item for item in published if campaign_key in (item.get("campaign_keys") or [])
        ]
        deduped_current = {_entry_identity(item) for item in current_entries}
        cross_entries: dict[tuple[str, str], dict[str, Any]] = {}
        for candidate in cross_payloads:
            for item in _published_entries(candidate):
                if campaign_key not in (item.get("campaign_keys") or []):
                    continue
                cross_entries[_entry_identity(item)] = item
        campaign_start = datetime.fromisoformat(campaign["start_at"])
        campaign_end = datetime.fromisoformat(campaign["end_at"])
        needed_weeks = {
            (start, end)
            for start, end in _weekly_input_weeks(
                campaign_start, campaign_end, scope.timezone
            )
            if not (
                start >= to_store(scope.period_start)
                and end <= to_store(scope.period_end)
            )
        }
        range_complete = not (needed_weeks & missing_cross_weeks)
        union = set(deduped_current) | set(cross_entries)
        campaign_distribution.append(
            {
                "campaign_key": campaign_key,
                "name": campaign_names.get(campaign_key, campaign_key),
                "count": len(deduped_current),
                "cross_week_count": len(union) if range_complete else None,
                "range_complete": range_complete,
            }
        )

    trackable = sum(1 for item in published if item.get("tracked_work_id"))
    return {
        "source": "database" if automatic else "confirmed_input",
        "undated_work_count": payload.get("undated_work_count", 0),
        "coverage": coverage,
        "headline": headline,
        "published_total": published_total,
        "channel_distribution": channel_distribution,
        "campaign_distribution": campaign_distribution,
        "trackable_publication_count": trackable,
        "promoted_work_count": len(promoted_work_ids),
        "cited_work_count": cited_work_count,
        "actual_cited_work_count": actual_cited_work_count,
        "matched_answer_count": matched_answer_count,
        "actual_matched_answer_count": actual_matched_answer_count,
    }


def _resolve_projection_scope(
    db: Session, project_id: int, period_start: datetime, period_end: datetime
) -> ResolvedCitationQueryScope:
    if not _projection_read_enabled():
        return realtime_complete_scope(period_start, period_end)
    return resolve_citation_query_scope(db, project_id, period_start, period_end)


def _cross_stats(
    db: Session,
    *,
    project_id: int,
    scope: WeeklyOperationsScope,
    current_scope: ObservationScope,
    target_brand_id: int | None,
    promoted_work_ids: list[int],
) -> dict[str, Any]:
    projection = _resolve_projection_scope(
        db, project_id, scope.period_start, scope.period_end
    )
    if projection.status == "unavailable":
        return {
            "denominator": None,
            "top3_numerator": None,
            "matched_top3": None,
            "matched_not_top3": None,
            "unmatched_top3": None,
            "unmatched_not_top3": None,
            "actual_matched_top3": None,
            "actual_matched_not_top3": None,
            "actual_matched_count": None,
            "matched_rate": None,
            "matched_top3_rate": None,
            "top3_rate": None,
            "projection_status": "unavailable",
            "coverage": "unavailable",
            "calculated_through": None,
        }

    BrandState = aliased(ObservationAnalysisState)
    TargetScope = aliased(RunBrandScope)
    TargetBrand = aliased(ObservationBrand)
    matched_exists = exists(
        select(WorkCitationEvent.id).where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.observation_id == Observation.id,
            WorkCitationEvent.work_id.in_(tuple(promoted_work_ids) or (-1,)),
        )
    )
    actual_matched_exists = exists(
        select(WorkCitationEvent.id).where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.observation_id == Observation.id,
            WorkCitationEvent.work_id.in_(tuple(promoted_work_ids) or (-1,)),
            WorkCitationEvent.actual_matched_citation_count > 0,
        )
    )
    top3_expr = case(
        (
            and_(
                TargetBrand.is_mentioned.is_(True),
                TargetBrand.rank_no.is_not(None),
                TargetBrand.rank_no <= 3,
            ),
            1,
        ),
        else_=0,
    )
    conditions = [
        Observation.project_id == project_id,
        Observation.run_id.in_(tuple(current_scope.eligible.run_ids) or (-1,)),
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.contains_brand.is_(False),
        BrandState.status == "success",
    ]
    if current_scope.prompt_ids:
        conditions.append(Observation.prompt_id.in_(tuple(current_scope.prompt_ids)))
    if current_scope.platform_codes:
        conditions.append(Observation.platform_code.in_(tuple(current_scope.platform_codes)))
    if projection.status == "partial" and projection.calculated_end is not None:
        conditions.append(Observation.collected_at < projection.calculated_end)
    join_conditions = [
        BrandState.observation_id == Observation.id,
        BrandState.analyzer_code == "brand",
        BrandState.observation_brand_id.is_(None),
    ]
    rows = db.execute(
        select(
            Observation.id,
            top3_expr.label("top3"),
            case((matched_exists, 1), else_=0).label("matched"),
            case((actual_matched_exists, 1), else_=0).label("actual_matched"),
        )
        .select_from(Observation)
        .join(BrandState, and_(*join_conditions))
        .outerjoin(
            TargetScope,
            and_(
                TargetScope.run_id == Observation.run_id,
                TargetScope.brand_role == "target",
                (
                    TargetScope.configured_brand_id_snapshot == target_brand_id
                    if target_brand_id is not None
                    else True
                ),
            ),
        )
        .outerjoin(
            TargetBrand,
            and_(
                TargetBrand.observation_id == Observation.id,
                TargetBrand.run_brand_scope_id == TargetScope.id,
            ),
        )
        .where(*conditions)
    ).all()
    matched_top3 = sum(
        1 for _obs_id, top3, matched, _actual in rows if matched and top3
    )
    matched_not_top3 = sum(
        1 for _obs_id, top3, matched, _actual in rows if matched and not top3
    )
    unmatched_top3 = sum(
        1 for _obs_id, top3, matched, _actual in rows if not matched and top3
    )
    unmatched_not_top3 = sum(
        1 for _obs_id, top3, matched, _actual in rows if not matched and not top3
    )
    actual_matched_top3 = sum(
        1 for _obs_id, top3, _matched, actual in rows if actual and top3
    )
    actual_matched_not_top3 = sum(
        1 for _obs_id, top3, _matched, actual in rows if actual and not top3
    )
    denominator = len(rows)
    top3_numerator = matched_top3 + unmatched_top3
    matched_total = matched_top3 + matched_not_top3
    coverage = (
        "complete"
        if projection.status == "complete"
        else ("partial" if projection.status == "partial" else projection.status)
    )
    return {
        "denominator": denominator,
        "top3_numerator": top3_numerator,
        "matched_top3": matched_top3,
        "matched_not_top3": matched_not_top3,
        "unmatched_top3": unmatched_top3,
        "unmatched_not_top3": unmatched_not_top3,
        "actual_matched_top3": actual_matched_top3,
        "actual_matched_not_top3": actual_matched_not_top3,
        "actual_matched_count": actual_matched_top3 + actual_matched_not_top3,
        "matched_rate": _rate_text(
            Decimal(matched_total) / Decimal(denominator) if denominator else None
        ),
        "matched_top3_rate": _rate_text(
            Decimal(matched_top3) / Decimal(matched_total) if matched_total else None
        ),
        "top3_rate": _rate_text(
            Decimal(top3_numerator) / Decimal(denominator) if denominator else None
        ),
        "projection_status": projection.status,
        "coverage": coverage,
        "calculated_through": (
            projection.calculated_through.isoformat()
            if projection.calculated_through is not None
            else None
        ),
    }


def _cited_work_count(
    db: Session,
    project_id: int,
    scope: WeeklyOperationsScope,
    promoted_work_ids: list[int],
    *,
    actual_only: bool = False,
) -> int:
    if not promoted_work_ids:
        return 0
    statement = (
        select(WorkCitationEvent.work_id)
        .where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.work_id.in_(tuple(promoted_work_ids)),
            WorkCitationEvent.run_id.in_(tuple(scope.current_run_ids) or (-1,)),
        )
        .distinct()
    )
    if actual_only:
        statement = statement.where(
            WorkCitationEvent.actual_matched_citation_count > 0
        )
    return len(db.execute(statement).scalars().all())


# ---------- 第 5 章样本 ----------


def _sanitize_excerpt(value: str | None) -> str:
    if not value:
        return ""
    cleaned = "".join(
        char for char in value if char.isprintable() or char in "\n\t"
    )
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > MAX_OBSERVATION_EXCERPT_CHARS:
        cleaned = cleaned[: MAX_OBSERVATION_EXCERPT_CHARS - 1] + "…"
    return cleaned


def _cell_prompt_ids(
    db: Session, project_id: int, core_keyword_id: int | None
) -> tuple[int, ...]:
    conditions = [
        Prompt.is_deleted.is_(False),
    ]
    if core_keyword_id is None:
        conditions.append(Prompt.core_keyword_id.is_(None))
    else:
        conditions.append(Prompt.core_keyword_id == core_keyword_id)
    from app.geo_monitoring.models import PromptSet

    rows = db.execute(
        select(Prompt.id)
        .join(PromptSet, Prompt.prompt_set_id == PromptSet.id)
        .where(PromptSet.project_id == project_id, *conditions)
    ).scalars().all()
    return tuple(sorted(int(pid) for pid in rows))


def _observation_samples(
    db: Session,
    *,
    project_id: int,
    run_ids: tuple[int, ...],
    prompt_ids: tuple[int, ...] | None,
    platform_code: str | None,
    target_brand_id: int | None,
    platform_codes: tuple[str, ...] | None = None,
    include_elements: bool = False,
) -> list[dict[str, Any]]:
    if not run_ids or prompt_ids == ():
        return []
    BrandState = aliased(ObservationAnalysisState)
    TargetScope = aliased(RunBrandScope)
    TargetBrand = aliased(ObservationBrand)
    citation_domain = func.lower(func.coalesce(ObservationCitation.normalized_domain, ObservationCitation.domain, ""))
    baidu_reference = exists(select(ObservationCitation.id).where(
        ObservationCitation.observation_id == Observation.id,
        ObservationCitation.is_citation.is_(True),
        (citation_domain == "map.baidu.com") | citation_domain.endswith(".map.baidu.com"),
    )) if include_elements else False
    rows = db.execute(
        select(
            Observation.id,
            Observation.prompt_id,
            Observation.normalized_text,
            Observation.raw_text,
            Observation.collected_at,
            TargetBrand.is_mentioned,
            TargetBrand.rank_no,
            Observation.platform_code,
            baidu_reference,
        )
        .select_from(Observation)
        .join(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
                BrandState.status == "success",
            ),
        )
        .outerjoin(
            TargetScope,
            and_(
                TargetScope.run_id == Observation.run_id,
                TargetScope.brand_role == "target",
                (
                    TargetScope.configured_brand_id_snapshot == target_brand_id
                    if target_brand_id is not None
                    else True
                ),
            ),
        )
        .outerjoin(
            TargetBrand,
            and_(
                TargetBrand.observation_id == Observation.id,
                TargetBrand.run_brand_scope_id == TargetScope.id,
            ),
        )
        .where(
            Observation.project_id == project_id,
            Observation.run_id.in_(tuple(run_ids)),
            Observation.prompt_id.in_(prompt_ids) if prompt_ids else True,
            Observation.platform_code == platform_code if platform_code else True,
            Observation.platform_code.in_(platform_codes) if platform_codes else True,
            Observation.status == "success",
            Observation.is_valid.is_(True),
            Observation.contains_brand.is_(False),
        )
        .order_by(Observation.prompt_id, Observation.collected_at, Observation.id)
    ).all()
    samples: list[dict[str, Any]] = []
    for obs_id, prompt_id, normalized, raw, collected_at, mentioned, rank_no, code, baidu in rows:
        is_mentioned = bool(mentioned)
        top3 = bool(is_mentioned and rank_no is not None and rank_no <= 3)
        if is_mentioned and top3:
            reason = "提及且进入 Top3"
        elif is_mentioned:
            reason = "提及但未进 Top3"
        else:
            reason = "未提及目标品牌"
        samples.append(
            {
                "evidence_key": f"observation:{obs_id}",
                "observation_id": obs_id,
                "prompt_id": prompt_id,
                "platform_code": code,
                "elements": [
                    {**element, "excerpt": _sanitize_excerpt(element["excerpt"])}
                    for element in (detect_answer_elements(normalized or raw or "", bool(baidu)) if include_elements else [])
                ],
                "mentioned": is_mentioned,
                "top3": top3,
                "excerpt": _sanitize_excerpt(normalized or raw),
                "sample_reason": reason,
                "collected_at": collected_at.isoformat() if collected_at else None,
            }
        )
    return samples


def _cap_samples(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按四类代表样本各取至多 3 条，再用稳定顺序补足 12 条。"""
    buckets: dict[tuple[bool, bool], list[dict[str, Any]]] = {}
    for sample in samples:
        buckets.setdefault((sample["mentioned"], sample["top3"]), []).append(sample)
    selected: list[dict[str, Any]] = []
    for key in ((True, True), (True, False), (False, False)):
        selected.extend(buckets.get(key, [])[:3])
    seen = {sample["evidence_key"] for sample in selected}
    for sample in samples:
        if len(selected) >= MAX_SAMPLES_PER_PERIOD:
            break
        if sample["evidence_key"] in seen:
            continue
        selected.append(sample)
        seen.add(sample["evidence_key"])
    return selected[:MAX_SAMPLES_PER_PERIOD]


def _group_samples(
    db: Session,
    *,
    scope: WeeklyOperationsScope,
    baseline,
    core_keyword_id: int | None,
    platform_code: str,
    target_brand_id: int | None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    prompt_ids = _cell_prompt_ids(db, scope.project_id, core_keyword_id)
    if not prompt_ids:
        return {"current": [], "baseline": []}, {
            "current": 0,
            "baseline": 0,
            "paired": 0,
        }
    current_all = _observation_samples(
        db,
        project_id=scope.project_id,
        run_ids=scope.current_run_ids,
        prompt_ids=prompt_ids,
        platform_code=platform_code,
        target_brand_id=target_brand_id,
    )
    baseline_run_ids = tuple(baseline.run_ids)
    baseline_all = _observation_samples(
        db,
        project_id=scope.project_id,
        run_ids=baseline_run_ids,
        prompt_ids=prompt_ids,
        platform_code=platform_code,
        target_brand_id=target_brand_id,
    )
    current_prompts = {sample["prompt_id"] for sample in current_all}
    baseline_prompts = {sample["prompt_id"] for sample in baseline_all}
    paired_prompts = current_prompts & baseline_prompts
    paired = len(paired_prompts)
    if paired_prompts:
        # 只展示两期可配对的 Prompt 样本；端点已由平台分组固定。
        current_all = [
            sample for sample in current_all if sample["prompt_id"] in paired_prompts
        ]
        baseline_all = [
            sample for sample in baseline_all if sample["prompt_id"] in paired_prompts
        ]
    return (
        {
            "current": _cap_samples(current_all),
            "baseline": _cap_samples(baseline_all),
        },
        {
            "current": len(current_all),
            "baseline": len(baseline_all),
            "paired": paired,
        },
    )


def _group_key(core_keyword_id: int | None, platform_code: str) -> str:
    keyword = core_keyword_id if core_keyword_id is not None else "unclassified"
    return f"group:{keyword}:{platform_code}"


def _select_chapter5_groups(
    db: Session,
    *,
    scope: WeeklyOperationsScope,
    baseline_rows: list[dict[str, Any]],
    payload: dict[str, Any],
    target_brand_id: int | None,
) -> list[dict[str, Any]]:
    by_cell: dict[tuple[Any, str], list[dict[str, Any]]] = {}
    for row in baseline_rows:
        by_cell.setdefault(
            (row["core_keyword_id"], row["platform_code"]), []
        ).append(row)

    def best_row(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        """按有序基准列表选择首个可比基准；无可用基准时退回首行。"""
        rows_by_baseline = {row["baseline_key"]: row for row in rows}
        for baseline in scope.baselines:
            candidate = rows_by_baseline.get(baseline.key)
            if (
                candidate is not None
                and candidate["comparable"]
                and candidate["delta_mention_pp"] is not None
            ):
                return candidate
        return rows[0] if rows else None

    ranked = []
    for cell, rows in by_cell.items():
        row = best_row(rows)
        if row is None or row["delta_mention_pp"] is None:
            continue
        ranked.append((cell, row, abs(Decimal(row["delta_mention_pp"]))))
    ranked.sort(key=lambda item: (-item[2], str(item[0][1]), str(item[0][0])))
    selected_cells = [item[0] for item in ranked[:MAX_AUTO_GROUPS]]

    # 没有可比上期时仍选取当前有样本的组，供模型归纳单期可见现象。
    if scope.automatic_payload is not None:
        for cell in sorted(by_cell, key=lambda key: (str(key[1]), str(key[0]))):
            if len(selected_cells) >= MAX_AUTO_GROUPS:
                break
            row = best_row(by_cell[cell])
            if cell not in selected_cells and row and row["current"].get("mention_denominator"):
                selected_cells.append(cell)

    # 运营标记重点组：观察关联了 Prompt 与平台
    focus_keys: list[tuple[Any, str]] = []
    prompt_ids = {
        int(item["prompt_id"])
        for item in payload.get("observations") or []
        if item.get("prompt_id")
    }
    prompt_keyword: dict[int, int | None] = {}
    if prompt_ids:
        prompt_keyword = {
            prompt.id: prompt.core_keyword_id
            for prompt in db.execute(
                select(Prompt).where(Prompt.id.in_(tuple(prompt_ids)))
            ).scalars().all()
        }
    for item in payload.get("observations") or []:
        prompt_id = item.get("prompt_id")
        if not prompt_id:
            continue
        cell = (prompt_keyword.get(int(prompt_id)), str(item.get("platform_code")))
        if cell in by_cell and cell not in focus_keys:
            focus_keys.append(cell)
    for cell in focus_keys:
        if len(selected_cells) >= MAX_TOTAL_GROUPS:
            break
        if cell not in selected_cells:
            selected_cells.append(cell)
    selected_cells = selected_cells[:MAX_TOTAL_GROUPS]

    groups: list[dict[str, Any]] = []
    for cell in selected_cells:
        rows = by_cell[cell]
        row = best_row(rows)
        baseline = next(
            (item for item in scope.baselines if item.key == row["baseline_key"]),
            scope.baselines[0],
        )
        samples, sample_counts = _group_samples(
            db,
            scope=scope,
            baseline=baseline,
            core_keyword_id=cell[0],
            platform_code=cell[1],
            target_brand_id=target_brand_id,
        )
        direction_allowed = (
            row["comparable"]
            and sample_counts["paired"] >= MIN_PAIRED_SAMPLES_FOR_CONCLUSION
        )
        groups.append(
            {
                "group_key": _group_key(cell[0], cell[1]),
                "core_keyword_id": cell[0],
                "core_keyword": row["core_keyword"],
                "platform_code": cell[1],
                "platform_name": row["platform_name"],
                "baseline_key": row["baseline_key"],
                "baseline_label": row["baseline_label"],
                "current": row["current"],
                "baseline": row["baseline"],
                "delta_mention_pp": row["delta_mention_pp"],
                "delta_top3_pp": row["delta_top3_pp"],
                "comparable": row["comparable"],
                "reason_code": row["reason_code"],
                "reason_text": row["reason_text"],
                "samples": samples,
                "sample_counts": sample_counts,
                "direction_conclusion_allowed": direction_allowed,
                "fact_key": row["fact_key"],
            }
        )
    return groups


# ---------- 第 6 章行动 ----------


def _confirmed_actions(payload: dict[str, Any]) -> list[dict[str, Any]]:
    actions = []
    for item in payload.get("confirmed_actions") or []:
        actions.append(
            {
                "action_key": item["action_key"],
                "finding_key": item.get("finding_key"),
                "owner_role": item["owner_role"],
                "owner_role_label": OWNER_ROLE_LABELS[item["owner_role"]],
                "owner_name": item.get("owner_name"),
                "deliverable": item["deliverable"],
                "due_at": item.get("due_at"),
                "dependencies": list(item.get("dependencies") or []),
                "retest_metric": item["retest_metric"],
                "status": "confirmed",
            }
        )
    actions.sort(
        key=lambda item: (
            item["due_at"] is None,
            item["due_at"] or "",
            item["action_key"],
        )
    )
    return actions


def _suggested_actions(
    groups: list[dict[str, Any]],
    *,
    cross_stats: dict[str, Any],
    publication_facts: dict[str, Any],
    confirmed: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    confirmed_keys = {
        (item.get("finding_key"), item["deliverable"]) for item in confirmed
    }

    def add(
        *,
        finding_key: str | None,
        owner_role: str,
        deliverable: str,
        retest_metric: str,
    ) -> None:
        if (finding_key, deliverable) in confirmed_keys:
            return
        suggestion_key = f"suggestion:{len(suggestions) + 1}:{finding_key or 'general'}"
        suggestions.append(
            {
                "suggestion_key": suggestion_key,
                "finding_key": finding_key,
                "owner_role": owner_role,
                "owner_role_label": OWNER_ROLE_LABELS[owner_role],
                "owner_name": None,
                "deliverable": deliverable,
                "due_at": None,
                "dependencies": [],
                "retest_metric": retest_metric,
                "status": "suggested",
            }
        )

    for group in groups:
        delta = group.get("delta_mention_pp")
        if delta is None:
            continue
        if Decimal(delta) <= Decimal("-1.00"):
            add(
                finding_key=group["fact_key"],
                owner_role="optimization_team",
                deliverable=(
                    f"补齐「{group['core_keyword']}」在 {group['platform_name']} "
                    f"的回答覆盖内容"
                ),
                retest_metric=(
                    f"「{group['core_keyword']}」在 {group['platform_name']} 的"
                    "品牌提及率与 Top3 提及率"
                ),
            )
    matched_rate = cross_stats.get("matched_rate")
    automatic = publication_facts.get("source") == "database"
    if cross_stats.get("denominator") and matched_rate is not None:
        if Decimal(matched_rate) < Decimal("0.5"):
            add(
                finding_key="cross_stats.matched_rate",
                owner_role="brand_side",
                deliverable=("核查追踪作品的可引用性与落地页信息完整性" if automatic
                             else "核查投放稿的可引用性与落地页信息完整性"),
                retest_metric=("匹配追踪作品的回答 Top3 占比" if automatic
                               else "匹配投放稿的回答 Top3 占比"),
            )
    if not automatic and publication_facts["coverage"] in {"partial", "unknown"}:
        add(
            finding_key="publication.coverage",
            owner_role="monitoring_team",
            deliverable="补齐本周发布凭证与渠道台账",
            retest_metric="发布台账可核验率",
        )
    if not suggestions and not confirmed:
        add(
            finding_key=None,
            owner_role="monitoring_team",
            deliverable=("持续监测重点问题与追踪作品的引用表现" if automatic
                         else "补充本周运营证据，继续观察"),
            retest_metric="下一周期品牌提及率与 Top3 提及率",
        )
    return suggestions


# ---------- 主构建入口 ----------


def build_weekly_operations_facts(
    db: Session,
    report,
    frozen_scope: WeeklyOperationsScope,
    context: dict[str, Any],
) -> WeeklyOperationsFacts:
    """按冻结范围构建第 4～6 章确定性事实（只读，不写库）。"""
    if frozen_scope.project_id != report.project_id:
        raise WeeklyOperationsScopeError("冻结范围与报告项目不一致")
    if frozen_scope.report_id is not None and report.id is not None:
        if frozen_scope.report_id != report.id:
            raise WeeklyOperationsScopeError("冻结范围与报告不一致")
    if frozen_scope.input_revision_id is None:
        payload = frozen_scope.automatic_payload
        if not isinstance(payload, dict) or canonical_json_hash(payload) != frozen_scope.input_hash:
            raise WeeklyOperationsScopeError("自动来源与冻结 hash 不一致", fields=["input_hash"])
    else:
        input_row = db.get(WeeklyReportInput, frozen_scope.input_revision_id)
        if input_row is None or input_row.project_id != report.project_id:
            raise WeeklyOperationsScopeError(
                "运营材料修订不存在或不属于当前项目", fields=["input_revision_id"]
            )
        if input_row.payload_hash != frozen_scope.input_hash:
            raise WeeklyOperationsScopeError(
                "运营材料内容与冻结 hash 不一致", fields=["input_hash"]
            )
        payload = input_row.payload or {}

    current_scope, brand_scope = _resolve_current_scope(
        db, report, frozen_scope.report_type, frozen_scope.timezone
    )
    target_brand_id = brand_scope.target.brand_id if brand_scope is not None else None
    baseline_rows = _baseline_metric_rows(
        db, frozen_scope, current_scope=current_scope, brand_scope=brand_scope
    )

    published_work_ids = {
        int(item["tracked_work_id"])
        for item in _published_entries(payload)
        if item.get("tracked_work_id")
    }
    legacy_work_ids = {
        int(value) for value in payload.get("legacy_promoted_work_ids") or []
    }
    promoted_work_ids = sorted(published_work_ids | legacy_work_ids)

    cross_stats = _cross_stats(
        db,
        project_id=report.project_id,
        scope=frozen_scope,
        current_scope=current_scope,
        target_brand_id=target_brand_id,
        promoted_work_ids=promoted_work_ids,
    )
    cross_payloads, missing_cross_weeks = _cross_week_payloads(db, frozen_scope)
    cited_work_count = _cited_work_count(
        db, report.project_id, frozen_scope, promoted_work_ids
    )
    actual_cited_work_count = _cited_work_count(
        db,
        report.project_id,
        frozen_scope,
        promoted_work_ids,
        actual_only=True,
    )
    matched_answers = (
        (cross_stats["matched_top3"] + cross_stats["matched_not_top3"])
        if cross_stats["matched_top3"] is not None
        and cross_stats["matched_not_top3"] is not None
        else None
    )
    actual_matched_answers = cross_stats.get("actual_matched_count")
    publication_facts = _publication_facts(
        db,
        frozen_scope,
        payload,
        cross_payloads,
        missing_cross_weeks,
        promoted_work_ids=promoted_work_ids,
        cited_work_count=cited_work_count,
        actual_cited_work_count=actual_cited_work_count,
        matched_answer_count=matched_answers,
        actual_matched_answer_count=actual_matched_answers,
    )

    groups = _select_chapter5_groups(
        db,
        scope=frozen_scope,
        baseline_rows=baseline_rows,
        payload=payload,
        target_brand_id=target_brand_id,
    )
    previous = next((b for b in frozen_scope.baselines if b.key == "previous"), None)
    current_answers = _observation_samples(
        db, project_id=report.project_id, run_ids=tuple(current_scope.eligible.run_ids),
        prompt_ids=frozen_scope.current_prompt_ids, platform_code=None, target_brand_id=target_brand_id,
        platform_codes=frozen_scope.current_platform_codes, include_elements=True,
    )
    previous_answers = _observation_samples(
        db, project_id=report.project_id, run_ids=previous.run_ids if previous else (),
        prompt_ids=frozen_scope.current_prompt_ids, platform_code=None, target_brand_id=target_brand_id,
        platform_codes=frozen_scope.current_platform_codes, include_elements=True,
    )
    platform_codes = {item["platform_code"] for item in current_answers}
    names = {
        p.platform_code: p.platform_name for p in db.scalars(
            select(AIPlatform).where(AIPlatform.platform_code.in_(platform_codes))
        ).all()
    } if platform_codes else {}
    answer_elements = build_answer_element_hints(
        current_answers, previous_answers, bool(previous and previous.comparable), names,
    )
    confirmed = _confirmed_actions(payload)
    suggested = _suggested_actions(
        groups,
        cross_stats=cross_stats,
        publication_facts=publication_facts,
        confirmed=confirmed,
    )
    previous_updates = [
        {
            "previous_report_id": item["previous_report_id"],
            "action_key": item["action_key"],
            "status": item["status"],
            "note": item.get("note"),
            "evidence_ref": item.get("evidence_ref"),
        }
        for item in payload.get("previous_action_updates") or []
    ]
    observations = [
        {
            "observation_key": item["observation_key"],
            "platform_code": item["platform_code"],
            "observation_kind": item["observation_kind"],
            "claim_status": item["claim_status"],
            "claim_status_label": CLAIM_STATUS_LABELS[item["claim_status"]],
            "description": item["description"],
            "observed_at": item["observed_at"],
            "evidence_ref": item.get("evidence_ref"),
            "observation_id": item.get("observation_id"),
            "screenshot_ref": item.get("screenshot_ref"),
            "poi_id": item.get("poi_id"),
        }
        for item in payload.get("observations") or []
    ]

    facts = {
        "schema_version": WEEKLY_OPERATIONS_FACTS_SCHEMA_VERSION,
        "report": {
            "report_id": report.id,
            "project_id": report.project_id,
            "generation_no": int(getattr(report, "generation_no", 1) or 1),
            "report_type": report.report_type,
            "period_start": to_store(report.period_start).isoformat(),
            "period_end": to_store(report.period_end).isoformat(),
            "timezone": frozen_scope.timezone,
        },
        "input": {
            "source": "database" if frozen_scope.automatic_payload is not None else "confirmed_input",
            "revision_id": frozen_scope.input_revision_id,
            "revision_no": frozen_scope.input_revision_no,
            "input_hash": frozen_scope.input_hash,
            "cutoff_at": frozen_scope.cutoff_at.isoformat(),
            "publication_coverage": payload.get("publication_coverage"),
        },
        "baselines": [baseline.to_payload() for baseline in frozen_scope.baselines],
        "chapter4": {
            "baseline_metrics": baseline_rows,
            "publications": publication_facts,
            "cross_stats": {
                **cross_stats,
                "promoted_work_ids": promoted_work_ids,
            },
            "observations": observations,
            "answer_elements": answer_elements,
            "fact_keys": sorted(
                {"publication.week_total", "publication.coverage"}
                | {row["fact_key"] for row in baseline_rows}
                | {hint["fact_key"] for hint in answer_elements}
                | {"cross_stats.matched_rate"}
            ),
        },
        "chapter5": {
            "groups": groups,
            "selection": {
                "max_auto_groups": MAX_AUTO_GROUPS,
                "max_total_groups": MAX_TOTAL_GROUPS,
                "max_samples_per_period": MAX_SAMPLES_PER_PERIOD,
                "min_paired_samples": MIN_PAIRED_SAMPLES_FOR_CONCLUSION,
            },
            "allowed_tags": sorted(_TAG_LABELS),
            "tag_labels": _TAG_LABELS,
        },
        "chapter6": {
            "confirmed_actions": confirmed,
            "suggested_actions": suggested,
            "previous_action_updates": previous_updates,
        },
        # 前序行动更新校验的快捷入口
        "actions": {"confirmed": confirmed, "suggested": suggested},
    }
    return WeeklyOperationsFacts(payload=facts)
