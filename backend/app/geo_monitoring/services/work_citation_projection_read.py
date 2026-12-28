"""作品引用投影读取层。

仅在 ``WORK_CITATION_PROJECTION_READ_ENABLED=true`` 时由查询服务切换使用；
关闭时完整保留旧实时实现作为灰度回滚路径。读取只用事件表与日表，不再对
``geo_observation_citation`` 做全链路实时聚合。``eligible_*`` 等数据范围指标
继续读取监测事实，不从命中事件反推。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
import logging
import time
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    TrackedWork,
    WorkCitationEvent,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.work_citation_matching import (
    MATCHING_REBUILD_PENDING_REASON,
    WorkCitationMatchPolicy,
    load_work_citation_match_policy,
)
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
    _PENDING,
    _DISPATCHED,
    _RUNNING,
    _COMPLETED,
    _STALE,
    _FAILED,
    _EMPTY,
    _to_store_naive,
    projection_state_is_current,
)

_UTC = ZoneInfo("UTC")
logger = logging.getLogger(__name__)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_UTC)
    return value


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _aware(value).isoformat()


def _boundary_utc(value: datetime) -> datetime:
    """把 _resolve_period 返回的 naive 存储边界转为 aware UTC（比较 TIMESTAMPTZ）。"""
    return store_to_utc(value)


@dataclass(frozen=True, slots=True)
class ResolvedCitationQueryScope:
    """项目级共享统计范围（内部不可变对象；设计 §6/§7.1）。

    携带可直接用于 SQL 比较的 aware UTC 时间边界；``to_payload`` 是唯一的公共
    序列化入口，产出 ``CitationQueryScope`` 响应契约。
    """

    requested_start: datetime
    requested_end: datetime
    calculated_start: datetime | None
    calculated_end: datetime | None
    status: str
    reason: str | None
    calculated_through: datetime | None
    # 内部核对证据，不进入公开响应；作品用它验证初始化之后是否有漏投影。
    run_check_start: datetime | None = None
    run_check_end: datetime | None = None
    unprojected_run_times: tuple[datetime, ...] = ()
    run_projection_scope: dict | None = None

    @property
    def is_complete(self) -> bool:
        return self.status == "complete"

    @property
    def has_calculated_period(self) -> bool:
        return self.calculated_start is not None and self.calculated_end is not None

    def to_payload(self) -> dict:
        return {
            "requested_period": {
                "start_at": _iso_utc(self.requested_start),
                "end_at": _iso_utc(self.requested_end),
            },
            "calculated_period": (
                {
                    "start_at": _iso_utc(self.calculated_start),
                    "end_at": _iso_utc(self.calculated_end),
                }
                if self.has_calculated_period
                else None
            ),
            "status": self.status,
            "is_complete": self.is_complete,
            "reason": self.reason,
            "calculated_through": _iso_utc(self.calculated_through),
        }


_RESOLVE_REASON_BY_RUN_STATUS = {
    _PENDING: "projection_pending",
    _STALE: "projection_stale",
}


def matching_unavailable_scope(
    requested_start: datetime,
    requested_end: datetime,
    reason: str,
) -> ResolvedCitationQueryScope:
    """匹配规则不可用时的统一范围：无实际区间、null 统计。"""
    return ResolvedCitationQueryScope(
        requested_start=_boundary_utc(requested_start),
        requested_end=_boundary_utc(requested_end),
        calculated_start=None,
        calculated_end=None,
        status="unavailable",
        reason=reason,
        calculated_through=None,
    )


def matching_policy_gate_reason(
    db: Session, policy: WorkCitationMatchPolicy
) -> str | None:
    """读取门禁：配置不一致优先，其次重建未发布；结束前复核代次。"""
    if policy.unavailable_reason is not None:
        return policy.unavailable_reason
    current = load_work_citation_match_policy(db, policy.project_id)
    if not policy.same_snapshot(current):
        return MATCHING_REBUILD_PENDING_REASON
    return current.unavailable_reason


def resolve_realtime_citation_query_scope(
    db: Session,
    project_id: int,
    requested_start: datetime,
    requested_end: datetime,
    *,
    policy: WorkCitationMatchPolicy | None = None,
) -> ResolvedCitationQueryScope:
    """实时读路径的同一匹配门禁；可用时返回 complete 等效范围。"""
    if policy is None:
        policy = load_work_citation_match_policy(db, project_id)
    reason = matching_policy_gate_reason(db, policy)
    if reason is not None:
        return matching_unavailable_scope(
            requested_start, requested_end, reason
        )
    return realtime_complete_scope(requested_start, requested_end)


def resolve_citation_query_scope(
    db: Session,
    project_id: int,
    requested_start: datetime,
    requested_end: datetime,
) -> ResolvedCitationQueryScope:
    """解析本次统计唯一的项目级共享范围（设计 §6.1）。

    复用 ``get_projection_scope`` 的 Run 水位输入；判定顺序：
    1. 请求范围内没有合格 Run（含全部未通过完整性门禁）→ ``complete`` 完整空集；
    2. 本次时刻前范围内所有 Run 已完成且无版本/来源失配 → ``complete``；
    3. 水位落在请求区间内部 → ``partial``，实际区间为请求前缀；
    4. 无水位或水位不超过请求开始点 → ``unavailable``，实际区间为 ``None``。

    出口记录一次结构化范围事件（设计 §9）：只含项目/范围/状态字段与耗时，
    不记录 URL、Prompt 正文、用户输入或凭证。
    """
    started_at = time.monotonic()
    matching_policy = load_work_citation_match_policy(db, project_id)
    gate_reason = matching_policy_gate_reason(db, matching_policy)
    if gate_reason is not None:
        # 规则/代次不可用：不读取任何旧汇总，也不伪造零值。
        return matching_unavailable_scope(
            requested_start, requested_end, gate_reason
        )
    run_scope = get_projection_scope(
        db, project_id, start_at=requested_start, end_at=requested_end
    )
    start_utc = _boundary_utc(requested_start)
    end_utc = _boundary_utc(requested_end)
    run_status = run_scope["status"]
    calculated_through = run_scope["calculated_through"]
    if calculated_through is not None:
        calculated_through = _aware(calculated_through)
    evidence = {
        "run_check_start": run_scope.get("run_check_start"),
        "run_check_end": run_scope.get("run_check_end"),
        "unprojected_run_times": run_scope.get("unprojected_run_times", ()),
        "run_projection_scope": run_scope,
    }
    confirmed_end = run_scope.get("run_check_end")

    if run_status == _EMPTY and confirmed_end is not None and confirmed_end < end_utc:
        has_prefix = confirmed_end > start_utc
        resolved = ResolvedCitationQueryScope(
            requested_start=start_utc,
            requested_end=end_utc,
            calculated_start=start_utc if has_prefix else None,
            calculated_end=confirmed_end if has_prefix else None,
            status="partial" if has_prefix else "unavailable",
            reason="projection_range_incomplete"
            if has_prefix
            else "projection_unavailable",
            calculated_through=confirmed_end,
            **evidence,
        )
    elif run_status == _EMPTY:
        # 完整空集是终态事实而非未计算：范围统计可安全为真实 0
        resolved = ResolvedCitationQueryScope(
            requested_start=start_utc,
            requested_end=end_utc,
            calculated_start=start_utc,
            calculated_end=end_utc,
            status="complete",
            reason=None,
            calculated_through=None,
            **evidence,
        )
    elif calculated_through is None or calculated_through <= start_utc:
        resolved = ResolvedCitationQueryScope(
            requested_start=start_utc,
            requested_end=end_utc,
            calculated_start=None,
            calculated_end=None,
            status="unavailable",
            reason="projection_unavailable",
            calculated_through=calculated_through,
            **evidence,
        )
    elif calculated_through >= end_utc and run_status == _COMPLETED:
        resolved = ResolvedCitationQueryScope(
            requested_start=start_utc,
            requested_end=end_utc,
            calculated_start=start_utc,
            calculated_end=end_utc,
            status="complete",
            reason=None,
            calculated_through=calculated_through,
            **evidence,
        )
    else:
        resolved = ResolvedCitationQueryScope(
            requested_start=start_utc,
            requested_end=end_utc,
            calculated_start=start_utc,
            calculated_end=calculated_through,
            status="partial",
            reason=_RESOLVE_REASON_BY_RUN_STATUS.get(
                run_status, "projection_range_incomplete"
            ),
            calculated_through=calculated_through,
            **evidence,
        )
    final_reason = matching_policy_gate_reason(db, matching_policy)
    if final_reason is not None:
        # 一次多查询请求结束前复核：期间规则/代次变化则丢弃本次统计。
        resolved = matching_unavailable_scope(
            requested_start, requested_end, final_reason
        )
    duration_ms = int((time.monotonic() - started_at) * 1000)
    lag_seconds = (
        max(
            0,
            int((resolved.requested_end - resolved.calculated_through).total_seconds()),
        )
        if resolved.calculated_through is not None
        else None
    )
    logger.info(
        "event=work_citation_query_scope_resolved project_id=%s "
        "requested_start=%s requested_end=%s calculated_start=%s calculated_end=%s "
        "status=%s reason=%s calculated_through=%s duration_ms=%s "
        "watermark_lag_seconds=%s",
        project_id,
        _iso_utc(resolved.requested_start),
        _iso_utc(resolved.requested_end),
        _iso_utc(resolved.calculated_start),
        _iso_utc(resolved.calculated_end),
        resolved.status,
        resolved.reason,
        _iso_utc(resolved.calculated_through),
        duration_ms,
        lag_seconds,
    )
    return resolved


def realtime_complete_scope(
    requested_start: datetime,
    requested_end: datetime,
) -> ResolvedCitationQueryScope:
    """投影读开关关闭时构造 complete 等效 scope（calculated=requested）。

    保留实时读路径响应形状一致；``calculated_through`` 无 Run 水位，恒为 ``None``。
    """
    start_utc = _boundary_utc(requested_start)
    end_utc = _boundary_utc(requested_end)
    return ResolvedCitationQueryScope(
        requested_start=start_utc,
        requested_end=end_utc,
        calculated_start=start_utc,
        calculated_end=end_utc,
        status="complete",
        reason=None,
        calculated_through=None,
    )


def _event_range_conditions(
    project_id: int,
    *,
    scope: ResolvedCitationQueryScope,
    platform_codes: list[str] | None,
    work_ids: list[int] | None = None,
    run_ids: Collection[int] | None = None,
) -> list:
    """唯一的事件关系条件构造器；仅在 ``has_calculated_period`` 时调用。

    禁止读取服务自行拼装 ``business_at`` 边界；``unavailable`` 由调用方显式跳过
    聚合，绝不把无实际区间退化为请求全区间。
    ``run_ids`` 非空时（强制再生冻结模式）额外按来源 Run 集合过滤事件，
    周期内新增 Run 的引用事实不会混入再生报告。
    """
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    if platform_codes:
        conditions.append(WorkCitationEvent.platform_code.in_(platform_codes))
    if work_ids is not None:
        if not work_ids:
            return conditions + [WorkCitationEvent.id.is_(None)]
        conditions.append(WorkCitationEvent.work_id.in_(work_ids))
    return conditions


def get_projection_scope(
    db: Session,
    project_id: int,
    *,
    start_at: datetime,
    end_at: datetime,
) -> dict:
    """评估本次查询业务时间范围内可发布 Run 的投影状态与水位。

    范围覆盖「分析就绪 + 当前事实版本 + 未删除」的 Run（不按完整性过滤），
    这样完整性审计把 Run 从 passed 降级为 failed/stale 后，其 stale 状态仍能被
    水位识别，避免返回 empty/completed 且 has_stale_projection=false。
    """
    from app.geo_monitoring.services.work_citation_projection_state import (
        _load_project_source_generation,
    )

    start_utc = _boundary_utc(start_at)
    confirmed_end = min(_boundary_utc(end_at), now_utc())
    generation = _load_project_source_generation(db, project_id)
    # 同时检查作品初始化至查询起点之间的历史，不能漏掉查询区间外的缺口。
    baseline_start = db.scalar(
        select(func.min(WorkCitationWorkProjectionState.coverage_start_at))
        .join(TrackedWork, TrackedWork.id == WorkCitationWorkProjectionState.work_id)
        .where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            WorkCitationWorkProjectionState.project_id == project_id,
            WorkCitationWorkProjectionState.status == _COMPLETED,
            WorkCitationWorkProjectionState.completed_generation > 0,
            WorkCitationWorkProjectionState.completed_generation
            == WorkCitationWorkProjectionState.requested_generation,
            WorkCitationWorkProjectionState.completed_projection_version
            == CURRENT_WORK_CITATION_PROJECTION_VERSION,
            WorkCitationWorkProjectionState.coverage_through_at.is_not(None),
        )
    )
    check_start = (
        min(start_utc, _aware(baseline_start)) if baseline_start else start_utc
    )
    checked_runs = db.execute(
        select(
            MonitorRun.id,
            MonitorRun.fact_integrity_status,
            MonitorRun.fact_schema_version,
            MonitorRun.fact_integrity_checked_at,
            MonitorRun.completed_at,
            WorkCitationProjectionState.run_id,
            WorkCitationProjectionState.status,
            WorkCitationProjectionState.projection_version,
            WorkCitationProjectionState.source_fact_schema_version,
            WorkCitationProjectionState.source_integrity_checked_at,
            WorkCitationProjectionState.project_timezone_snapshot,
            WorkCitationProjectionState.processed_at,
        )
        .outerjoin(
            WorkCitationProjectionState,
            and_(
                WorkCitationProjectionState.run_id == MonitorRun.id,
                WorkCitationProjectionState.project_id == project_id,
            ),
        )
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.completed_at.is_not(None),
            MonitorRun.completed_at >= _to_store_naive(check_start),
            MonitorRun.completed_at < _to_store_naive(confirmed_end),
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        )
        .order_by(MonitorRun.completed_at, MonitorRun.id)
    ).all()
    run_meta = {
        int(row[0]): {
            "integrity_status": row[1],
            "fact_schema_version": row[2],
            "fact_integrity_checked_at": row[3],
        }
        for row in checked_runs
    }
    # 只读取判定需要的列，不加载完整 ORM 状态，也不构造全历史 ID 大 IN。
    state_by_run = {int(row[0]): row for row in checked_runs if row.run_id is not None}
    relevant_ids = {
        int(row[0])
        for row in checked_runs
        if row[1] == "passed" or int(row[0]) in state_by_run
    }
    # 从未可发布且无投影的失败 Run 不构成缺口；已有状态的降级仍须阻断。
    range_runs = [
        row
        for row in checked_runs
        if int(row[0]) in relevant_ids and _aware(row[4]) >= start_utc
    ]
    range_ids = {int(row[0]) for row in range_runs}
    passed_ids = {
        run_id
        for run_id in range_ids
        if run_meta[run_id]["integrity_status"] == "passed"
    }
    states = list(state_by_run.values())

    # 项目当前时区；与投影快照不一致时按 stale 处理，禁止静默混用两种日桶
    current_timezone = db.scalar(
        select(MonitorProject.timezone).where(MonitorProject.id == project_id)
    )
    ready_ids = {
        state.run_id
        for state in states
        if state.status == _COMPLETED
        and state.processed_at is not None
        and run_meta[state.run_id]["integrity_status"] == "passed"
        and _completed_state_is_current(state, run_meta[state.run_id], current_timezone)
    }

    stale_run_ids: set[int] = set()
    pending_run_ids: set[int] = set()
    completed_processed: list[datetime] = []

    for state in state_by_run.values():
        if state.run_id not in range_ids:
            continue
        meta = run_meta.get(state.run_id)
        if state.status in (_STALE, _FAILED):
            stale_run_ids.add(state.run_id)
        elif state.status == _COMPLETED:
            if not _completed_state_is_current(state, meta, current_timezone):
                # 旧投影（版本/来源事实版本/完整性时间/时区不一致）视为需重建
                stale_run_ids.add(state.run_id)
            elif meta is not None and meta["integrity_status"] != "passed":
                stale_run_ids.add(state.run_id)
            else:
                if state.processed_at is not None:
                    completed_processed.append(_aware(state.processed_at))
        elif state.status in (_PENDING, _DISPATCHED, _RUNNING):
            pending_run_ids.add(state.run_id)

    # 可发布但无状态行的 Run 视为 pending（等待 Scheduler 补建）
    for run_id in passed_ids:
        if run_id not in state_by_run or (
            state_by_run[run_id].status == _COMPLETED
            and state_by_run[run_id].processed_at is None
        ):
            pending_run_ids.add(run_id)

    has_stale = bool(stale_run_ids)
    if has_stale:
        status = _STALE
    elif pending_run_ids:
        status = _PENDING
    elif not passed_ids:
        status = _EMPTY
    else:
        status = _COMPLETED

    updated_at = max(completed_processed) if completed_processed else None

    # 连续完成水位：按 Run 顺序，遇到非当前 completed 或无状态即停止
    calculated_through = None
    for row in range_runs:
        run_id = int(row[0])
        if run_id not in ready_ids:
            if calculated_through is not None:
                # 较早 Run 的重处理时间可能晚于后一个待处理 Run；不能跨过缺口。
                calculated_through = min(
                    calculated_through, _aware(row[4]), confirmed_end
                )
            break
        state = state_by_run[run_id]
        processed = _aware(state.processed_at) if state.processed_at else None
        if processed is None:
            break
        if calculated_through is None or processed > calculated_through:
            calculated_through = processed
    if status == _COMPLETED and range_ids <= ready_ids:
        # 全部现有合格 Run 已核对，空闲时间不应被处理完成时间永久截断。
        calculated_through = confirmed_end
    elif calculated_through is not None:
        calculated_through = min(calculated_through, confirmed_end)

    evidence = {
        "run_check_start": check_start,
        "run_check_end": confirmed_end,
        "unprojected_run_times": tuple(
            _aware(row[4])
            for row in checked_runs
            if int(row[0]) in relevant_ids and int(row[0]) not in ready_ids
        ),
    }
    if generation != _load_project_source_generation(db, project_id):
        # READ COMMITTED 下核对期间可能有新事实发布；不混合两代事实宣称完整。
        status, calculated_through = _PENDING, None
        evidence = {}

    return {
        "status": status,
        "version": CURRENT_WORK_CITATION_PROJECTION_VERSION,
        "updated_at": updated_at,
        "calculated_through": calculated_through,
        "has_stale_projection": has_stale,
        **evidence,
    }


def _completed_state_is_current(state, meta, current_timezone: str | None) -> bool:
    """completed 状态是否对应当前投影算法版本、来源事实版本与完整性水位。"""
    if meta is None:
        return False
    return projection_state_is_current(
        state,
        fact_schema_version=meta["fact_schema_version"],
        fact_integrity_checked_at=meta["fact_integrity_checked_at"],
        project_timezone=current_timezone,
    )


def _snapshot_is_current_version(state: WorkCitationWorkProjectionState) -> bool:
    return (
        state.completed_projection_version == CURRENT_WORK_CITATION_PROJECTION_VERSION
    )


def _map_work_projection_status(
    state: WorkCitationWorkProjectionState, has_snapshot: bool
) -> str:
    """设计 §13.1 状态映射：当前代且成功快照为当前算法版本→completed；
    失败区分 failed/failed_stale；其余有旧快照→stale，无快照→processing。

    新请求只更新 ``projection_version``（请求版本），不得把旧成功快照冒充为
    新口径：completed 判定必须同时核对 ``completed_projection_version``。
    """
    if (
        state.completed_generation == state.requested_generation
        and _snapshot_is_current_version(state)
    ):
        return _COMPLETED
    if state.status == _FAILED:
        return "failed_stale" if has_snapshot else "failed"
    return _STALE if has_snapshot else "processing"


def resolve_projection_coverage(
    state: WorkCitationWorkProjectionState | None,
    *,
    period_start: datetime,
    period_end: datetime,
    query_scope: ResolvedCitationQueryScope,
) -> dict:
    """作品级投影读状态（设计 §13.1）；只序列化行级诊断，不再裁剪共享统计。

    - ``has_snapshot`` 只看 ``completed_generation > 0``，绝不从事件行反推；
    - ``coverage_start_at`` 来自最近成功 Work 初始化；
    - ``coverage_through_at`` 合并成功初始化与已逐 Run 核对的增量上界；
      没有增量核对证据时保留原扫描边界，``window_start_at`` 不替代它；
    - ``is_current`` 同时要求作品当前代完成且项目范围内无 pending/stale/失配；
    - 统计数字一律由调用方按共享 ``query_scope`` 计算；本函数不再产出
      ``summary_mode`` / ``calculated_period``，也不允许覆盖 ``citation_summary``。
    """
    if state is None:
        return {
            "status": "processing",
            "operation": "rebuild",
            "has_snapshot": False,
            "is_current": False,
            "is_complete": False,
            "window_start_at": None,
            "coverage_start_at": None,
            "coverage_through_at": None,
            "requested_at": None,
            "completed_at": None,
            "projected_event_count": None,
            "error_code": None,
        }

    has_snapshot = state.completed_generation > 0
    status = _map_work_projection_status(state, has_snapshot)
    is_current = (
        state.completed_generation == state.requested_generation
        and _snapshot_is_current_version(state)
        and (
            query_scope.is_complete
            or query_scope.reason == "projection_range_incomplete"
        )
    )

    start_utc = _boundary_utc(period_start)
    end_utc = _boundary_utc(period_end)
    coverage_start_at = (
        _aware(state.coverage_start_at)
        if has_snapshot and state.coverage_start_at is not None
        else None
    )
    # 保留成功扫描的基线；只有核对过基线至查询末端的全部 Run 后才合并增量。
    coverage_through_at = (
        _aware(state.coverage_through_at)
        if has_snapshot and state.coverage_through_at is not None
        else None
    )
    if (
        is_current
        and state.status == _COMPLETED
        and coverage_start_at is not None
        and coverage_through_at is not None
        and coverage_start_at < coverage_through_at
        and query_scope.calculated_end is not None
        and query_scope.run_check_start is not None
        and query_scope.run_check_end is not None
        and query_scope.run_check_start <= coverage_start_at
        and query_scope.calculated_end <= query_scope.run_check_end
        and not any(
            coverage_start_at <= business_at < query_scope.calculated_end
            for business_at in query_scope.unprojected_run_times
        )
    ):
        coverage_through_at = max(coverage_through_at, query_scope.calculated_end)
    if coverage_through_at is not None and query_scope.calculated_through is not None:
        coverage_through_at = min(coverage_through_at, query_scope.calculated_through)

    range_incomplete = False
    if has_snapshot:
        range_incomplete = (
            not _snapshot_is_current_version(state)
            or coverage_start_at is None
            or coverage_through_at is None
            or start_utc < coverage_start_at
            or end_utc > coverage_through_at
            or query_scope.status != "complete"
        )
    error_code = state.error_code
    if range_incomplete:
        error_code = "projection_range_incomplete"

    return {
        "status": status,
        "operation": state.operation,
        "has_snapshot": has_snapshot,
        "is_current": is_current,
        "is_complete": not range_incomplete and has_snapshot,
        "window_start_at": _iso_utc(state.window_start_at),
        "coverage_start_at": _iso_utc(coverage_start_at),
        "coverage_through_at": _iso_utc(coverage_through_at),
        "requested_at": _iso_utc(state.requested_at),
        "completed_at": (_iso_utc(state.completed_at) if has_snapshot else None),
        "projected_event_count": (
            state.projected_event_count if has_snapshot else None
        ),
        "error_code": error_code,
    }


def serialize_work_projection_read(coverage: dict) -> dict:
    """WorkProjectionRead 序列化；coverage 内部字段（summary_mode/calculated_period）不输出。"""
    return {
        "status": coverage["status"],
        "operation": coverage["operation"],
        "has_snapshot": coverage["has_snapshot"],
        "is_current": coverage["is_current"],
        "is_complete": coverage["is_complete"],
        "window_start_at": coverage["window_start_at"],
        "coverage_start_at": coverage["coverage_start_at"],
        "coverage_through_at": coverage["coverage_through_at"],
        "requested_at": coverage["requested_at"],
        "completed_at": coverage["completed_at"],
        "projected_event_count": coverage["projected_event_count"],
        "error_code": coverage["error_code"],
    }


def serialize_projection_scope(scope: dict) -> dict:
    return {
        "projection_status": scope["status"],
        "projection_version": scope["version"],
        "projection_updated_at": (
            scope["updated_at"].isoformat() if scope["updated_at"] else None
        ),
        "calculated_through": (
            scope["calculated_through"].isoformat()
            if scope["calculated_through"]
            else None
        ),
        "has_stale_projection": scope["has_stale_projection"],
    }


def get_projected_summary(
    db: Session,
    project_id: int,
    *,
    scope: ResolvedCitationQueryScope,
    platform_codes: list[str] | None,
) -> dict:
    """投影读路径概览：仅聚合共享 scope 实际区间内的事件关系 E。

    ``scope`` 为 ``unavailable`` 时范围统计统一为 ``null``（不查询、不伪造零值），
    信源排行仍按作品库存输出，仅范围计数为空。
    """
    if scope.has_calculated_period:
        conditions = _event_range_conditions(
            project_id,
            scope=scope,
            platform_codes=platform_codes,
        )
        # 概览计数必须排除已软删除作品的残留事件（异步 purge 完成前的窗口）
        actual_event = WorkCitationEvent.actual_matched_citation_count > 0
        (
            citation_count,
            actual_citation_count,
            cited_work_count,
            actual_cited_work_count,
            citing_prompt_count,
            actual_citing_prompt_count,
        ) = db.execute(
            select(
                func.count(WorkCitationEvent.id),
                func.sum(case((actual_event, 1), else_=0)),
                func.count(func.distinct(WorkCitationEvent.work_id)),
                func.count(
                    func.distinct(case((actual_event, WorkCitationEvent.work_id)))
                ),
                func.count(func.distinct(WorkCitationEvent.prompt_id)),
                func.count(
                    func.distinct(case((actual_event, WorkCitationEvent.prompt_id)))
                ),
            )
            .select_from(WorkCitationEvent)
            .join(TrackedWork, TrackedWork.id == WorkCitationEvent.work_id)
            .where(*conditions, TrackedWork.is_deleted.is_(False))
        ).one()
        # 空结果集时 SUM 返回 NULL，而 CITATION 区间完整（complete）必须是真实零值；
        # 仅 unavailable 才允许 null。与实时回退路径保持一致，逐项归一到整数。
        citation_count = int(citation_count or 0)
        actual_citation_count = int(actual_citation_count or 0)
        cited_work_count = int(cited_work_count or 0)
        actual_cited_work_count = int(actual_cited_work_count or 0)
        citing_prompt_count = int(citing_prompt_count or 0)
        actual_citing_prompt_count = int(actual_citing_prompt_count or 0)

        event_source_rows = db.execute(
            select(
                TrackedWork.normalized_domain,
                func.count(WorkCitationEvent.id),
                func.count(func.distinct(WorkCitationEvent.work_id)),
                func.sum(case((actual_event, 1), else_=0)),
                func.count(
                    func.distinct(case((actual_event, WorkCitationEvent.work_id)))
                ),
            )
            .select_from(WorkCitationEvent)
            .join(TrackedWork, TrackedWork.id == WorkCitationEvent.work_id)
            .where(*conditions, TrackedWork.is_deleted.is_(False))
            .group_by(TrackedWork.normalized_domain)
        ).all()
        event_by_domain = {
            str(domain): (
                int(events),
                int(cited_works),
                int(actual_events or 0),
                int(actual_cited_works or 0),
            )
            for domain, events, cited_works, actual_events, actual_cited_works in (
                event_source_rows
            )
        }
    else:
        citation_count = None
        actual_citation_count = None
        cited_work_count = None
        actual_cited_work_count = None
        citing_prompt_count = None
        actual_citing_prompt_count = None
        event_by_domain = {}

    work_conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
    ]
    ranked_source = (
        select(
            TrackedWork.normalized_domain.label("normalized_domain"),
            TrackedWork.source_name.label("source_name"),
            TrackedWork.source_type.label("source_type"),
            func.row_number()
            .over(
                partition_by=TrackedWork.normalized_domain,
                order_by=(
                    case(
                        (
                            and_(
                                TrackedWork.source_name.is_not(None),
                                TrackedWork.source_name
                                != TrackedWork.normalized_domain,
                            ),
                            0,
                        ),
                        else_=1,
                    ),
                    TrackedWork.last_checked_at.desc().nullslast(),
                    TrackedWork.id.asc(),
                ),
            )
            .label("row_no"),
        )
        .where(*work_conditions)
        .subquery()
    )
    inventory_rows = db.execute(
        select(
            TrackedWork.normalized_domain,
            ranked_source.c.source_name,
            ranked_source.c.source_type,
            func.count(TrackedWork.id),
        )
        .join(
            ranked_source,
            and_(
                ranked_source.c.normalized_domain == TrackedWork.normalized_domain,
                ranked_source.c.row_no == 1,
            ),
        )
        .where(*work_conditions)
        .group_by(
            TrackedWork.normalized_domain,
            ranked_source.c.source_name,
            ranked_source.c.source_type,
        )
    ).all()
    by_domain: dict[str, dict] = {}
    for domain, source_name, source_type, published_works in inventory_rows:
        display_type, display_type_label = resolve_display_source_type(source_type)
        domain_key = str(domain)
        if scope.has_calculated_period:
            (
                domain_events,
                domain_cited_works,
                domain_actual_events,
                domain_actual_cited_works,
            ) = event_by_domain.get(domain_key, (0, 0, 0, 0))
        else:
            domain_events = None
            domain_cited_works = None
            domain_actual_events = None
            domain_actual_cited_works = None
        by_domain[domain_key] = {
            "source_name": source_name or domain_key,
            "normalized_domain": domain_key,
            "source_type": display_type,
            "source_type_label": display_type_label,
            "published_work_count": int(published_works),
            "cited_work_count": domain_cited_works,
            "actual_cited_work_count": domain_actual_cited_works,
            "citation_count": domain_events,
            "actual_citation_count": domain_actual_events,
        }
    if scope.has_calculated_period:
        sources = sorted(
            by_domain.values(),
            key=lambda item: (
                -item["citation_count"],
                -item["cited_work_count"],
                -item["published_work_count"],
                item["normalized_domain"],
            ),
        )
    else:
        # unavailable：范围计数为空，排行按库存排序
        sources = sorted(
            by_domain.values(),
            key=lambda item: (
                -item["published_work_count"],
                item["normalized_domain"],
            ),
        )
    for rank_no, item in enumerate(sources, start=1):
        item["rank_no"] = rank_no
        item["source_domain"] = item["normalized_domain"]
        item["source_type_name"] = item["source_type_label"]

    return {
        "overview": {
            "cited_work_count": cited_work_count,
            "actual_cited_work_count": actual_cited_work_count,
            "citation_count": citation_count,
            "actual_citation_count": actual_citation_count,
            "citing_prompt_count": citing_prompt_count,
            "actual_citing_prompt_count": actual_citing_prompt_count,
        },
        "source_performance": sources,
    }


def load_projected_work_analytics(
    db: Session,
    works: list[TrackedWork],
    *,
    project_id: int,
    scope: ResolvedCitationQueryScope,
    platform_codes: list[str] | None,
    run_ids: Collection[int] | None = None,
) -> dict[int, dict]:
    """投影读路径作品页批量统计：一次查询，不按作品逐行。

    仅对共享 ``scope`` 的实际区间聚合事件关系 E；调用方必须在
    ``has_calculated_period`` 时使用，``unavailable`` 由调用方跳过聚合。
    ``run_ids`` 非空时（强制再生冻结模式）按来源 Run 集合过滤引用事件。
    """
    work_ids = [work.id for work in works]
    summaries = {
        work_id: {
            "citation_count": 0,
            "actual_citation_count": 0,
            "citing_prompt_count": 0,
            "actual_citing_prompt_count": 0,
            "first_cited_at": None,
            "last_cited_at": None,
            "actual_first_cited_at": None,
            "actual_last_cited_at": None,
            "platforms": [],
            "citing_prompts_preview": [],
            "actual_citing_prompts_preview": [],
            "remaining_prompt_count": 0,
            "actual_remaining_prompt_count": 0,
        }
        for work_id in work_ids
    }
    if not work_ids:
        return summaries
    conditions = _event_range_conditions(
        project_id,
        scope=scope,
        platform_codes=platform_codes,
        work_ids=work_ids,
        run_ids=run_ids,
    )
    actual_event = WorkCitationEvent.actual_matched_citation_count > 0
    aggregate_rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            func.count(WorkCitationEvent.id).label("citation_count"),
            func.sum(case((actual_event, 1), else_=0)).label("actual_citation_count"),
            func.count(func.distinct(WorkCitationEvent.prompt_id)).label(
                "citing_prompt_count"
            ),
            func.count(
                func.distinct(case((actual_event, WorkCitationEvent.prompt_id)))
            ).label("actual_citing_prompt_count"),
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
            func.max(WorkCitationEvent.business_at).label("last_cited_at"),
            func.min(case((actual_event, WorkCitationEvent.business_at))).label(
                "actual_first_cited_at"
            ),
            func.max(case((actual_event, WorkCitationEvent.business_at))).label(
                "actual_last_cited_at"
            ),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id)
    ).all()
    for row in aggregate_rows:
        summaries[int(row.work_id)].update(
            {
                "citation_count": int(row.citation_count),
                "actual_citation_count": int(row.actual_citation_count or 0),
                "citing_prompt_count": int(row.citing_prompt_count),
                "actual_citing_prompt_count": int(row.actual_citing_prompt_count or 0),
                "first_cited_at": _iso_utc(row.first_cited_at),
                "last_cited_at": _iso_utc(row.last_cited_at),
                "actual_first_cited_at": _iso_utc(row.actual_first_cited_at),
                "actual_last_cited_at": _iso_utc(row.actual_last_cited_at),
                "remaining_prompt_count": int(row.citing_prompt_count),
                "actual_remaining_prompt_count": int(
                    row.actual_citing_prompt_count or 0
                ),
            }
        )

    platform_rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.platform_code,
            func.count(WorkCitationEvent.id).label("citation_count"),
            func.sum(case((actual_event, 1), else_=0)).label("actual_citation_count"),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.platform_code)
        .order_by(
            WorkCitationEvent.work_id,
            func.count().desc(),
            WorkCitationEvent.platform_code,
        )
    ).all()
    codes = {str(row.platform_code) for row in platform_rows}
    platform_map: dict[str, dict] = {}
    if codes:
        for platform in db.execute(
            select(AIPlatform).where(AIPlatform.platform_code.in_(codes))
        ).scalars():
            extra = platform.extra_config or {}
            platform_map[platform.platform_code] = {
                "platform_code": platform.platform_code,
                "platform_name": platform.platform_name,
                "base_platform": extra.get("base_platform") or platform.platform_code,
                "base_platform_label": extra.get("base_platform_label")
                or platform.platform_name,
                "endpoint_type": extra.get("endpoint_type"),
                "endpoint_label": extra.get("endpoint_label"),
                "logo_url": extra.get("logo_url"),
            }
    for code in codes - platform_map.keys():
        platform_map[code] = {
            "platform_code": code,
            "platform_name": code,
            "base_platform": code,
            "base_platform_label": code,
            "endpoint_type": None,
            "endpoint_label": None,
            "logo_url": None,
        }
    for row in platform_rows:
        work_id = int(row.work_id)
        code = str(row.platform_code)
        summaries[work_id]["platforms"].append(
            {
                **platform_map[code],
                "citation_count": int(row.citation_count),
                "actual_citation_count": int(row.actual_citation_count or 0),
            }
        )

    prompt_first = (
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.prompt_id,
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
            func.min(case((actual_event, WorkCitationEvent.business_at))).label(
                "actual_first_cited_at"
            ),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.prompt_id)
        .subquery()
    )
    prompt_rows = db.execute(
        select(
            prompt_first.c.work_id,
            prompt_first.c.prompt_id,
            prompt_first.c.first_cited_at,
            prompt_first.c.actual_first_cited_at,
        ).order_by(
            prompt_first.c.work_id,
            prompt_first.c.first_cited_at,
            prompt_first.c.prompt_id,
        )
    ).all()
    prompt_ids = {int(row.prompt_id) for row in prompt_rows}
    prompt_map: dict[int, str] = {}
    if prompt_ids:
        prompt_map = {
            int(prompt_id): prompt_text
            for prompt_id, prompt_text in db.execute(
                select(Prompt.id, Prompt.prompt_text).where(Prompt.id.in_(prompt_ids))
            ).all()
        }
    rows_by_work: dict[int, list] = {}
    for row in prompt_rows:
        rows_by_work.setdefault(int(row.work_id), []).append(row)
    for work_id, rows in rows_by_work.items():
        first_total = rows[0]
        summaries[work_id]["citing_prompts_preview"] = [
            {
                "prompt_id": int(first_total.prompt_id),
                "prompt_text": prompt_map.get(int(first_total.prompt_id), ""),
            }
        ]
        summaries[work_id]["remaining_prompt_count"] = max(
            0, summaries[work_id]["citing_prompt_count"] - 1
        )
        actual_rows = sorted(
            (row for row in rows if row.actual_first_cited_at is not None),
            key=lambda row: (row.actual_first_cited_at, row.prompt_id),
        )
        if actual_rows:
            first_actual = actual_rows[0]
            summaries[work_id]["actual_citing_prompts_preview"] = [
                {
                    "prompt_id": int(first_actual.prompt_id),
                    "prompt_text": prompt_map.get(int(first_actual.prompt_id), ""),
                }
            ]
            summaries[work_id]["actual_remaining_prompt_count"] = max(
                0, summaries[work_id]["actual_citing_prompt_count"] - 1
            )
    return summaries
