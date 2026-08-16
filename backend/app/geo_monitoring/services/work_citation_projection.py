"""作品引用投影：Run/作品事件替换、日桶重建与项目级写锁。

``geo_observation_citation`` 仍是唯一原始引用事实源；本模块只把已通过完整性
门禁的 Run 事实确定性地物化为 ``geo_work_citation_event`` 与稀疏的
``geo_work_citation_daily``，禁止对旧计数做 ``+N/-N``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, delete, func, or_, select, text, tuple_, update
from sqlalchemy.orm import Session

from app.core.timezone import now_utc, store_to_utc, to_store
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.work_citation_matching import (
    build_citation_alias_match_condition,
)

logger = logging.getLogger(__name__)

CURRENT_WORK_CITATION_PROJECTION_VERSION = 1

_ANALYSIS_READY = frozenset({"completed", "partial_success"})

_PENDING = "pending"
_RUNNING = "running"
_COMPLETED = "completed"
_STALE = "stale"
_FAILED = "failed"
_EMPTY = "empty"


class ProjectionBuildError(Exception):
    """受控投影构建失败；只携带稳定错误码，不携带异常原文。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class DailyBucketKey:
    work_id: int
    stat_date: date
    platform_code: str


def _is_publishable(run: MonitorRun) -> bool:
    return (
        not run.is_deleted
        and run.completed_at is not None
        and run.analysis_status in _ANALYSIS_READY
        and run.fact_integrity_status == "passed"
        and run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    )


def acquire_project_projection_lock(db: Session, project_id: int) -> None:
    """项目级投影写锁：PostgreSQL 事务级 advisory lock；非 PostgreSQL 直接返回。

    锁必须在事件删除前获取，并持续到调用方事务提交/回滚。
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    lock_name = f"work-citation-project:{project_id}"
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
        {"name": lock_name},
    )


def _load_event_keys(db: Session, run_id: int) -> set[DailyBucketKey]:
    rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
        ).where(WorkCitationEvent.run_id == run_id)
    ).all()
    return {
        DailyBucketKey(
            work_id=int(row[0]),
            stat_date=row[1],
            platform_code=str(row[2]),
        )
        for row in rows
    }


def _build_run_events(
    db: Session, run: MonitorRun, project: MonitorProject
) -> list[WorkCitationEvent]:
    """按当前完整事实构建单个 Run 的引用事件（work_id + observation_id 唯一）。"""
    business_at = store_to_utc(run.completed_at)
    try:
        project_tz = ZoneInfo(project.timezone)
    except Exception as exc:  # pragma: no cover - 项目时区由项目配置入口保证
        raise ProjectionBuildError("invalid_project_timezone") from exc
    stat_date = business_at.astimezone(project_tz).date()

    rows = db.execute(
        select(
            TrackedWorkUrlAlias.work_id,
            TrackedWork.project_id,
            TrackedWork.tenant_id,
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
            func.min(Observation.collected_at).label("collected_at"),
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            ),
        )
        .select_from(TrackedWorkUrlAlias)
        .join(TrackedWork, TrackedWork.id == TrackedWorkUrlAlias.work_id)
        .join(
            ObservationCitation,
            build_citation_alias_match_condition(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ),
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            TrackedWorkUrlAlias.project_id == run.project_id,
            TrackedWorkUrlAlias.is_deleted.is_(False),
            TrackedWork.project_id == run.project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.tenant_id.is_not_distinct_from(
                TrackedWorkUrlAlias.tenant_id
            ),
            Observation.project_id == run.project_id,
            Observation.run_id == run.id,
            Observation.status == "success",
            Observation.is_valid.is_(True),
            Observation.collected_at.is_not(None),
            ObservationCitation.is_citation.is_(True),
            MonitorRun.id == run.id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_integrity_status == "passed",
        )
        .group_by(
            TrackedWorkUrlAlias.work_id,
            TrackedWork.project_id,
            TrackedWork.tenant_id,
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
        )
    ).all()

    events: list[WorkCitationEvent] = []
    for row in rows:
        source_collected_at = (
            store_to_utc(row.collected_at) if row.collected_at is not None else None
        )
        events.append(
            WorkCitationEvent(
                project_id=int(row[1]),
                tenant_id=row[2],
                work_id=int(row[0]),
                observation_id=int(row[3]),
                run_id=int(row[4]),
                prompt_id=int(row[5]),
                platform_code=str(row[6]),
                business_at=business_at,
                stat_date=stat_date,
                source_collected_at=source_collected_at,
                matched_citation_count=int(row.matched_citation_count),
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=run.fact_schema_version,
            )
        )
    return events


def rebuild_daily_buckets(db: Session, keys: set[DailyBucketKey]) -> None:
    """按受影响桶键从事件表确定性重建日汇总；无事件的旧桶物理删除。"""
    if not keys:
        return
    key_tuples = [
        (key.work_id, key.stat_date, key.platform_code) for key in keys
    ]
    event = WorkCitationEvent.__table__
    key_condition = tuple_(
        event.c.work_id, event.c.stat_date, event.c.platform_code
    ).in_(key_tuples)
    aggregate_rows = db.execute(
        select(
            WorkCitationEvent.project_id,
            WorkCitationEvent.tenant_id,
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
            func.count(WorkCitationEvent.id).label("citation_count"),
            func.sum(WorkCitationEvent.matched_citation_count).label(
                "matched_citation_count"
            ),
            func.count(func.distinct(WorkCitationEvent.prompt_id)).label(
                "daily_citing_prompt_count"
            ),
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
            func.max(WorkCitationEvent.business_at).label("last_cited_at"),
        )
        .where(key_condition)
        .group_by(
            WorkCitationEvent.project_id,
            WorkCitationEvent.tenant_id,
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
        )
    ).all()

    daily = WorkCitationDaily.__table__
    existing_ids = db.execute(
        select(daily.c.id).where(
            tuple_(
                daily.c.work_id, daily.c.stat_date, daily.c.platform_code
            ).in_(key_tuples)
        )
    ).scalars().all()
    if existing_ids:
        db.execute(
            delete(WorkCitationDaily)
            .where(WorkCitationDaily.id.in_(list(existing_ids)))
            .execution_options(synchronize_session=False)
        )
    rebuilt_at = now_utc()
    for row in aggregate_rows:
        db.add(
            WorkCitationDaily(
                project_id=int(row.project_id),
                tenant_id=row.tenant_id,
                work_id=int(row.work_id),
                stat_date=row.stat_date,
                platform_code=str(row.platform_code),
                citation_count=int(row.citation_count),
                matched_citation_count=int(row.matched_citation_count),
                daily_citing_prompt_count=int(row.daily_citing_prompt_count),
                first_cited_at=row.first_cited_at,
                last_cited_at=row.last_cited_at,
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                rebuilt_at=rebuilt_at,
            )
        )
    db.flush()


def replace_run_projection(db: Session, run_id: int) -> int:
    """按 Run 当前完整事实替换该 Run 全部事件并重建受影响日桶。"""
    run = db.execute(
        select(MonitorRun).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if run is None:
        return 0
    if run.completed_at is None:
        raise ProjectionBuildError("missing_run_completed_at")
    if not _is_publishable(run):
        return 0
    project = db.execute(
        select(MonitorProject).where(MonitorProject.id == run.project_id)
    ).scalar_one()
    acquire_project_projection_lock(db, run.project_id)

    old_keys = _load_event_keys(db, run.id)
    new_events = _build_run_events(db, run, project)

    db.execute(
        delete(WorkCitationEvent).where(WorkCitationEvent.run_id == run.id)
    )
    for event in new_events:
        db.add(event)
    db.flush()

    new_keys = {
        DailyBucketKey(
            work_id=event.work_id,
            stat_date=event.stat_date,
            platform_code=event.platform_code,
        )
        for event in new_events
    }
    rebuild_daily_buckets(db, old_keys | new_keys)
    return len(new_events)


def _load_work(db: Session, work_id: int) -> TrackedWork | None:
    return db.execute(
        select(TrackedWork).where(TrackedWork.id == work_id)
    ).scalar_one_or_none()


def _build_work_events(
    db: Session,
    work: TrackedWork,
    project: MonitorProject,
    *,
    start_at_utc,
) -> list[WorkCitationEvent]:
    """按作品当前完整别名集与范围内可发布 Run 重建该作品的历史事件。"""
    try:
        project_tz = ZoneInfo(project.timezone)
    except Exception as exc:  # pragma: no cover
        raise ProjectionBuildError("invalid_project_timezone") from exc

    rows = db.execute(
        select(
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
            func.min(Observation.collected_at).label("collected_at"),
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            ),
            MonitorRun.completed_at.label("completed_at"),
            MonitorRun.fact_schema_version.label("fact_schema_version"),
            TrackedWork.tenant_id.label("tenant_id"),
        )
        .select_from(TrackedWorkUrlAlias)
        .join(TrackedWork, TrackedWork.id == TrackedWorkUrlAlias.work_id)
        .join(
            ObservationCitation,
            build_citation_alias_match_condition(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ),
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            TrackedWorkUrlAlias.project_id == work.project_id,
            TrackedWorkUrlAlias.work_id == work.id,
            TrackedWorkUrlAlias.is_deleted.is_(False),
            TrackedWork.project_id == work.project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.tenant_id.is_not_distinct_from(
                TrackedWorkUrlAlias.tenant_id
            ),
            Observation.project_id == work.project_id,
            Observation.status == "success",
            Observation.is_valid.is_(True),
            Observation.collected_at.is_not(None),
            ObservationCitation.is_citation.is_(True),
            MonitorRun.is_deleted.is_(False),
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_integrity_status == "passed",
            MonitorRun.completed_at.is_not(None),
        )
        .group_by(
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
            MonitorRun.completed_at,
            MonitorRun.fact_schema_version,
            TrackedWork.tenant_id,
        )
    ).all()

    events: list[WorkCitationEvent] = []
    for row in rows:
        completed_at_store = row.completed_at
        # SQLite 读回为 naive、PostgreSQL 为 aware，统一先转 aware UTC 再与
        # start_at_utc 比较，避免 naive/aware 混比。
        if completed_at_store is None or store_to_utc(completed_at_store) < start_at_utc:
            continue
        business_at = store_to_utc(completed_at_store)
        stat_date = business_at.astimezone(project_tz).date()
        events.append(
            WorkCitationEvent(
                project_id=work.project_id,
                tenant_id=row.tenant_id,
                work_id=work.id,
                observation_id=int(row[0]),
                run_id=int(row[1]),
                prompt_id=int(row[2]),
                platform_code=str(row[3]),
                business_at=business_at,
                stat_date=stat_date,
                source_collected_at=(
                    store_to_utc(row.collected_at)
                    if row.collected_at is not None
                    else None
                ),
                matched_citation_count=int(row.matched_citation_count),
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=int(row.fact_schema_version),
            )
        )
    return events


def replace_work_projection(
    db: Session, work_id: int, *, start_at: datetime
) -> int:
    """按作品重建范围内历史事件与日桶；范围外历史事件保持不变。"""
    work = _load_work(db, work_id)
    if work is None or work.is_deleted:
        return 0
    project = db.execute(
        select(MonitorProject).where(MonitorProject.id == work.project_id)
    ).scalar_one()
    acquire_project_projection_lock(db, work.project_id)

    # 统一归一化到 aware UTC 后再派生两个边界，保证「新事件构建」与「范围删除」
    # 使用同一时间点，避免 naive 字面量被会话时区（Asia/Shanghai）解释导致偏移。
    if start_at.tzinfo is None:
        start_at = start_at.replace(tzinfo=ZoneInfo("UTC"))
    start_at_utc = start_at.astimezone(ZoneInfo("UTC"))
    old_keys = {
        DailyBucketKey(
            work_id=int(row[0]),
            stat_date=row[1],
            platform_code=str(row[2]),
        )
        for row in db.execute(
            select(
                WorkCitationEvent.work_id,
                WorkCitationEvent.stat_date,
                WorkCitationEvent.platform_code,
            ).where(
                WorkCitationEvent.work_id == work.id,
                WorkCitationEvent.business_at >= start_at_utc,
            )
        ).all()
    }
    new_events = _build_work_events(
        db, work, project, start_at_utc=start_at_utc
    )

    db.execute(
        delete(WorkCitationEvent)
        .where(
            WorkCitationEvent.work_id == work.id,
            WorkCitationEvent.business_at >= start_at_utc,
        )
        .execution_options(synchronize_session=False)
    )
    for event in new_events:
        db.add(event)
    db.flush()

    new_keys = {
        DailyBucketKey(
            work_id=event.work_id,
            stat_date=event.stat_date,
            platform_code=event.platform_code,
        )
        for event in new_events
    }
    rebuild_daily_buckets(db, old_keys | new_keys)
    return len(new_events)


def purge_work_projection(db: Session, work_id: int) -> int:
    """物理删除该作品全部事件并重建/删除受影响日桶。"""
    work = _load_work(db, work_id)
    if work is None:
        return 0
    acquire_project_projection_lock(db, work.project_id)
    keys = {
        DailyBucketKey(
            work_id=int(row[0]),
            stat_date=row[1],
            platform_code=str(row[2]),
        )
        for row in db.execute(
            select(
                WorkCitationEvent.work_id,
                WorkCitationEvent.stat_date,
                WorkCitationEvent.platform_code,
            ).where(WorkCitationEvent.work_id == work.id)
        ).all()
    }
    deleted = db.execute(
        delete(WorkCitationEvent)
        .where(WorkCitationEvent.work_id == work.id)
        .execution_options(synchronize_session=False)
    ).rowcount
    db.flush()
    rebuild_daily_buckets(db, keys)
    return int(deleted or 0)


def _get_state(db: Session, run_id: int) -> WorkCitationProjectionState | None:
    return db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run_id
        )
    ).scalar_one_or_none()


def mark_run_projection_pending(
    db: Session, run: MonitorRun
) -> WorkCitationProjectionState:
    """完整性通过后在同一事务内 Upsert pending 状态。"""
    source_integrity_checked_at = (
        store_to_utc(run.fact_integrity_checked_at)
        if run.fact_integrity_checked_at is not None
        else None
    )
    state = _get_state(db, run.id)
    if state is None:
        state = WorkCitationProjectionState(
            project_id=run.project_id,
            run_id=run.id,
            status=_PENDING,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            source_fact_schema_version=run.fact_schema_version,
            source_integrity_checked_at=source_integrity_checked_at,
            project_timezone_snapshot=_load_project_timezone(db, run.project_id),
        )
        db.add(state)
    else:
        state.status = _PENDING
        state.projection_version = CURRENT_WORK_CITATION_PROJECTION_VERSION
        state.source_fact_schema_version = run.fact_schema_version
        state.source_integrity_checked_at = source_integrity_checked_at
        state.dispatch_token = None
        state.lease_until = None
        state.error_code = None
    db.flush()
    return state


def _load_project_timezone(db: Session, project_id: int) -> str:
    project = db.execute(
        select(MonitorProject.timezone).where(MonitorProject.id == project_id)
    ).scalar_one_or_none()
    return str(project) if project else "Asia/Shanghai"


def mark_run_projection_stale(db: Session, run_id: int) -> None:
    """把已有 completed 投影状态置 stale；不存在状态则不创建。"""
    state = _get_state(db, run_id)
    if state is None:
        return
    if state.status == _COMPLETED:
        state.status = _STALE
        state.dispatch_token = None
        state.lease_until = None
        db.flush()


def mark_run_projection_completed(
    db: Session, run: MonitorRun, *, event_count: int, timezone_snapshot: str
) -> WorkCitationProjectionState:
    """回填脚本专用：同步重建完成后原子写 completed 状态与水位。

    回填不走 Scheduler/队列，直接同步调用 ``replace_run_projection``；完成后必须
    写 completed 状态，否则读取水位仍显示 pending、Scheduler 还会重复回建。
    同时冻结来源事实版本与完整性校验时间，使读取层能识别旧投影并触发重建。
    """
    source_integrity_checked_at = (
        store_to_utc(run.fact_integrity_checked_at)
        if run.fact_integrity_checked_at is not None
        else None
    )
    state = _get_state(db, run.id)
    if state is None:
        state = WorkCitationProjectionState(
            project_id=run.project_id,
            run_id=run.id,
            status=_COMPLETED,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            source_fact_schema_version=run.fact_schema_version,
            source_integrity_checked_at=source_integrity_checked_at,
            project_timezone_snapshot=timezone_snapshot,
        )
        db.add(state)
    else:
        state.status = _COMPLETED
        state.projection_version = CURRENT_WORK_CITATION_PROJECTION_VERSION
        state.source_fact_schema_version = run.fact_schema_version
        state.source_integrity_checked_at = source_integrity_checked_at
        state.project_timezone_snapshot = timezone_snapshot
    state.projected_event_count = event_count
    state.processed_at = now_utc()
    state.dispatch_token = None
    state.lease_until = None
    state.error_code = None
    db.flush()
    return state


def claim_run_projection(db: Session, run_id: int, dispatch_token: str) -> bool:
    """原子条件认领：pending→running、过期 running 重认领、可重试 failed 重认领。

    使用单条带状态/租约/重试门禁的条件 UPDATE，以受影响行数作为认领结果，
    避免「先查后写」在并发 Scheduler 下重复预留同一 Run。

    运行中的任务只在真实租约到期（``lease_until <= now``）后才可回收；``lease_until``
    由预留与执行认领始终写为非空，因此不再把 NULL 视为可回收（避免执行中的任务
    被扫描器反复重派发）。
    """
    from app.core.config import get_settings

    settings = get_settings()
    now = now_utc()
    lease_until = now + timedelta(
        seconds=settings.WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS
    )
    max_attempts = settings.WORK_CITATION_PROJECTION_MAX_ATTEMPTS
    result = db.execute(
        update(WorkCitationProjectionState)
        .where(
            WorkCitationProjectionState.run_id == run_id,
            or_(
                WorkCitationProjectionState.status == _PENDING,
                and_(
                    WorkCitationProjectionState.status == _RUNNING,
                    WorkCitationProjectionState.lease_until <= now,
                ),
                and_(
                    WorkCitationProjectionState.status == _FAILED,
                    WorkCitationProjectionState.attempt_count < max_attempts,
                ),
            ),
        )
        .values(
            status=_RUNNING,
            dispatch_token=dispatch_token,
            lease_until=lease_until,
            attempt_count=WorkCitationProjectionState.attempt_count + 1,
            error_code=None,
            processed_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def claim_run_execution(db: Session, run_id: int, dispatch_token: str) -> bool:
    """Actor 一次性执行认领：running + 同 token + 租约未过期 → 原子标记执行并延长租约。

    Scheduler 通过 ``claim_run_projection`` 把状态预留为 running、写入 token 并设置
    未来租约。Actor 首次执行用条件 UPDATE 把 ``processed_at`` 置为执行开始时间作为
    「已认领」信号，并延长 ``lease_until`` 到完整执行租约：只有首个匹配的 Actor 命中
    1 行；Broker 重投/并发消费同一 token 的后续 Actor 因 ``processed_at`` 已非 NULL
    命中 0 行直接 no-op。租约在真实到期前不会被扫描器回收，执行中的任务不会被反复
    重派发；到期后由 Scheduler 回收重新投递，恢复语义不变。
    """
    from app.core.config import get_settings

    settings = get_settings()
    now = now_utc()
    execution_lease = now + timedelta(
        seconds=settings.WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS
    )
    result = db.execute(
        update(WorkCitationProjectionState)
        .where(
            WorkCitationProjectionState.run_id == run_id,
            WorkCitationProjectionState.status == _RUNNING,
            WorkCitationProjectionState.dispatch_token == dispatch_token,
            WorkCitationProjectionState.lease_until.is_not(None),
            WorkCitationProjectionState.lease_until > now,
            WorkCitationProjectionState.processed_at.is_(None),
        )
        .values(
            lease_until=execution_lease,
            processed_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=ZoneInfo("UTC"))
    return value


def projection_state_is_current(
    state: WorkCitationProjectionState,
    *,
    fact_schema_version: int | None,
    fact_integrity_checked_at: datetime | None,
    project_timezone: str | None,
) -> bool:
    """判断 completed 投影状态是否对应当前算法版本、来源事实版本、完整性水位与时区。

    供扫描（重建判定）与读取层（水位判定）共用，避免两套口径。
    """
    if state.projection_version != CURRENT_WORK_CITATION_PROJECTION_VERSION:
        return False
    if state.source_fact_schema_version != fact_schema_version:
        return False
    if project_timezone is not None and state.project_timezone_snapshot != project_timezone:
        return False
    if fact_integrity_checked_at is not None:
        source_checked = state.source_integrity_checked_at
        if source_checked is None or _aware(source_checked) < store_to_utc(
            fact_integrity_checked_at
        ):
            return False
    return True


def _write_projection_failed(
    db: Session, run_id: int, dispatch_token: str, error_code: str
) -> None:
    state = _get_state(db, run_id)
    if state is None or state.dispatch_token != dispatch_token:
        return
    state.status = _FAILED
    state.error_code = error_code
    state.lease_until = None
    db.flush()


def _write_projection_completed(
    db: Session, run_id: int, dispatch_token: str, event_count: int
) -> None:
    state = _get_state(db, run_id)
    if state is None or state.dispatch_token != dispatch_token:
        return
    state.status = _COMPLETED
    state.projected_event_count = event_count
    state.processed_at = now_utc()
    state.lease_until = None
    state.error_code = None
    db.flush()


def execute_run_projection(
    run_id: int, dispatch_token: str, session_factory=None
) -> None:
    """Actor 服务入口：短事务认领 → 独立事务重建 → 独立事务写 completed/failed。"""
    from app.core.database import SessionLocal

    factory = session_factory or SessionLocal
    with factory() as db:
        claimed = claim_run_execution(db, run_id, dispatch_token)
        db.commit()
        if not claimed:
            return
    try:
        with factory() as db:
            event_count = replace_run_projection(db, run_id)
            _write_projection_completed(db, run_id, dispatch_token, event_count)
            db.commit()
    except ProjectionBuildError as exc:
        with factory() as db:
            _write_projection_failed(db, run_id, dispatch_token, exc.code)
            db.commit()
    except Exception as exc:  # noqa: BLE001 - 只写稳定错误码
        logger.warning("run projection failed run_id=%s", run_id, exc_info=True)
        with factory() as db:
            _write_projection_failed(db, run_id, dispatch_token, "projection_write_failed")
            db.commit()


def _backfill_missing_run_states(db: Session, *, limit: int) -> int:
    """补建「满足发布门禁但无状态行」的 Run 的 pending 状态。"""
    from app.core.config import get_settings

    settings = get_settings()
    cutoff = now_utc() - timedelta(
        days=settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS
    )
    missing_rows = db.execute(
        select(MonitorRun)
        .outerjoin(
            WorkCitationProjectionState,
            WorkCitationProjectionState.run_id == MonitorRun.id,
        )
        .where(
            MonitorRun.is_deleted.is_(False),
            MonitorRun.completed_at.is_not(None),
            MonitorRun.completed_at >= _to_store_naive(cutoff),
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_integrity_status == "passed",
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
            WorkCitationProjectionState.id.is_(None),
        )
        .order_by(MonitorRun.completed_at, MonitorRun.id)
        .limit(limit)
    ).scalars()
    created = 0
    for run in missing_rows:
        mark_run_projection_pending(db, run)
        created += 1
    return created


def _to_store_naive(value: datetime) -> datetime:
    from app.core.timezone import to_store

    return to_store(value)


def _requeue_outdated_projection_states(db: Session, *, limit: int) -> int:
    """把 stale 或版本/事实版本/完整性水位/时区失配的 completed 状态原子转 pending。

    算法版本升级、项目时区变更或来源完整性过期后，旧 completed 投影不再可信，
    必须转为 pending 供 Scheduler 重新投递重建，而不是永久停留在读取层的 stale 展示。

    SQL 层优先筛选真正需要重建的候选（stale 且可发布 / completed 且与当前版本、
    事实版本、完整性水位或项目时区失配），「当前」completed 状态不进入扫描，
    避免当前状态占满 scan_budget 后尾部 stale/失配状态永久饿死；候选内仍使用
    可推进的 keyset 游标（``id > last_id``），直到已重建 ``limit`` 个或候选耗尽。
    候选条件与下方 Python 判定（``_is_publishable`` / ``projection_state_is_current``）
    精确对齐（含 NULL 语义），Python 判定仍是最终裁决。
    """
    # 安全预算：单次扫描最多检查的行数，防止极端数据量下无限循环；正常规模远低于此。
    scan_budget = max(limit * 100, 1000)

    last_id = 0
    requeued = 0
    scanned = 0
    while requeued < limit and scanned < scan_budget:
        rows = db.execute(
            select(WorkCitationProjectionState, MonitorRun, MonitorProject.timezone)
            .join(MonitorRun, MonitorRun.id == WorkCitationProjectionState.run_id)
            .outerjoin(MonitorProject, MonitorProject.id == MonitorRun.project_id)
            .where(
                MonitorRun.is_deleted.is_(False),
                MonitorRun.completed_at.is_not(None),
                WorkCitationProjectionState.id > last_id,
                WorkCitationProjectionState.status.in_((_COMPLETED, _STALE)),
                or_(
                    # stale 且当前 Run 已重新通过发布门禁 → 重新投递重建
                    and_(
                        WorkCitationProjectionState.status == _STALE,
                        MonitorRun.analysis_status.in_(tuple(_ANALYSIS_READY)),
                        MonitorRun.fact_integrity_status == "passed",
                        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
                    ),
                    # completed 且与当前投影版本/事实版本/完整性水位/项目时区任一失配
                    and_(
                        WorkCitationProjectionState.status == _COMPLETED,
                        or_(
                            WorkCitationProjectionState.projection_version
                            != CURRENT_WORK_CITATION_PROJECTION_VERSION,
                            # fact_schema_version 两侧均可空，显式对齐 Python None 判定
                            and_(
                                WorkCitationProjectionState.source_fact_schema_version.is_(None),
                                MonitorRun.fact_schema_version.is_not(None),
                            ),
                            and_(
                                WorkCitationProjectionState.source_fact_schema_version.is_not(None),
                                MonitorRun.fact_schema_version.is_(None),
                            ),
                            and_(
                                WorkCitationProjectionState.source_fact_schema_version.is_not(None),
                                MonitorRun.fact_schema_version.is_not(None),
                                WorkCitationProjectionState.source_fact_schema_version
                                != MonitorRun.fact_schema_version,
                            ),
                            # 项目行存在时 timezone 非空；项目缺失（outerjoin 为 NULL）
                            # 时 Python 跳过时区判定，SQL 同样排除
                            WorkCitationProjectionState.project_timezone_snapshot
                            != MonitorProject.timezone,
                            and_(
                                MonitorRun.fact_integrity_checked_at.is_not(None),
                                or_(
                                    WorkCitationProjectionState.source_integrity_checked_at.is_(None),
                                    WorkCitationProjectionState.source_integrity_checked_at
                                    < MonitorRun.fact_integrity_checked_at,
                                ),
                            ),
                        ),
                    ),
                ),
            )
            .order_by(WorkCitationProjectionState.id)
            .limit(limit)
        ).all()
        if not rows:
            break

        for state, run, project_timezone in rows:
            last_id = state.id
            scanned += 1
            needs_rebuild = False
            if state.status == _STALE:
                # stale 且当前 Run 已重新通过发布门禁 → 重新投递重建
                needs_rebuild = _is_publishable(run)
            elif state.status == _COMPLETED:
                needs_rebuild = not projection_state_is_current(
                    state,
                    fact_schema_version=run.fact_schema_version,
                    fact_integrity_checked_at=run.fact_integrity_checked_at,
                    project_timezone=project_timezone,
                )
            if needs_rebuild:
                state.status = _PENDING
                state.dispatch_token = None
                state.lease_until = None
                state.error_code = None
                requeued += 1
                if requeued >= limit:
                    break
    if requeued:
        db.flush()
    return requeued


def work_citation_projection_scan_callback(session_factory) -> int:
    """补偿扫描：认领 pending/过期 running/可重试 failed，并补建无状态的可发布 Run。"""
    from app.core.config import get_settings

    settings = get_settings()
    if not settings.WORK_CITATION_PROJECTION_ENABLED:
        return 0
    now = now_utc()
    dispatched = 0
    with session_factory() as db:
        _backfill_missing_run_states(
            db, limit=settings.WORK_CITATION_PROJECTION_BATCH_SIZE
        )
        # 过期/失配的 completed 与可发布 stale 状态转为 pending，保证 Scheduler 能重新投递
        _requeue_outdated_projection_states(
            db, limit=settings.WORK_CITATION_PROJECTION_BATCH_SIZE
        )
        candidates = list(
            db.execute(
                select(WorkCitationProjectionState)
                .where(
                    or_(
                        WorkCitationProjectionState.status == _PENDING,
                        and_(
                            WorkCitationProjectionState.status == _RUNNING,
                            WorkCitationProjectionState.lease_until <= now,
                        ),
                        and_(
                            WorkCitationProjectionState.status == _FAILED,
                            WorkCitationProjectionState.attempt_count
                            < settings.WORK_CITATION_PROJECTION_MAX_ATTEMPTS,
                        ),
                    )
                )
                .order_by(WorkCitationProjectionState.lease_until.asc().nullsfirst(), WorkCitationProjectionState.id)
                .limit(settings.WORK_CITATION_PROJECTION_BATCH_SIZE)
            ).scalars()
        )
        reservations: list[tuple[int, str]] = []
        for state in candidates:
            token = uuid4().hex
            if claim_run_projection(db, state.run_id, token):
                reservations.append((state.run_id, token))
        db.commit()

    from app.worker.actors.work_tracking import rebuild_run_work_citation_projection

    for index, (run_id, token) in enumerate(reservations):
        try:
            rebuild_run_work_citation_projection.send(run_id, token)
            dispatched += 1
        except Exception:
            with session_factory() as db:
                for pending_id, pending_token in reservations[index:]:
                    st = _get_state(db, pending_id)
                    if st is not None and st.dispatch_token == pending_token:
                        st.status = _PENDING
                        st.dispatch_token = None
                        st.lease_until = None
                db.commit()
            raise
    return dispatched