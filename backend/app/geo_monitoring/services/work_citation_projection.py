"""作品引用投影：Run/作品事件替换、日桶重建与作品行锁原子交换。

``geo_observation_citation`` 仍是唯一原始引用事实源；本模块只把已通过完整性
门禁的 Run 事实确定性地物化为 ``geo_work_citation_event`` 与稀疏的
``geo_work_citation_daily``，禁止对旧计数做 ``+N/-N``。

写协议（Task 3）：不再使用项目级 advisory lock；所有修改某件作品 Event/Daily
的路径统一在短事务内先按 ``work_id`` 升序锁定 ``geo_tracked_work`` 行，再锁
状态行，最后交换 Event/Daily。PostgreSQL 生产路径在锁外的事务级临时暂存表
（``ON COMMIT PRESERVE ROWS``，固定表名，不拼接用户输入）完成集合式
``INSERT ... SELECT``，短事务内只做行锁、输入复核与原子交换；SQLite 测试路径
保留小结果集 ORM 构造，两条路径对冻结样本结果一致。
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Callable
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from app.geo_monitoring.services.work_citation_projection_state import (
        WorkProjectionClaim,
    )

from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    and_,
    case,
    cast,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    tuple_,
    union,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.timezone import now_utc, store_to_utc, to_store
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.work_citation_matching import (
    WorkCitationMatchPolicy,
    build_citation_alias_match_condition,
    build_work_citation_matches,
    load_work_citation_match_policy,
)
from app.geo_monitoring.services.work_citation_projection_dispatch import (
    _elapsed_ms,
    log_projection_event,
)

logger = logging.getLogger(__name__)

CURRENT_WORK_CITATION_PROJECTION_VERSION = 2

_ANALYSIS_READY = frozenset({"completed", "partial_success"})

_PENDING = "pending"
_DISPATCHED = "dispatched"
_RUNNING = "running"
_COMPLETED = "completed"
_STALE = "stale"
_FAILED = "failed"
_EMPTY = "empty"

# 任务级暂存：PostgreSQL 生产路径集合式写入的中转表（固定常量，禁止拼接用户输入）。
# 临时表按会话隔离，不同 Actor 连接互不干扰；每次调用前 DROP IF EXISTS + CREATE。
_WORK_EVENT_STAGING_TABLE = "wc_proj_event_staging"
_STAGING_INSERT_BATCH = 1000

_WORK_EVENT_STAGING_DDL = text(
    f"""CREATE TEMP TABLE {_WORK_EVENT_STAGING_TABLE} (
    id bigserial PRIMARY KEY,
    project_id bigint NOT NULL,
    tenant_id bigint,
    work_id bigint NOT NULL,
    observation_id bigint NOT NULL,
    run_id bigint NOT NULL,
    prompt_id bigint NOT NULL,
    platform_code varchar(32) NOT NULL,
    business_at timestamptz NOT NULL,
    stat_date date NOT NULL,
    source_collected_at timestamptz,
    matched_citation_count integer NOT NULL,
    actual_matched_citation_count integer NOT NULL,
    projection_version integer NOT NULL,
    source_fact_schema_version integer NOT NULL
) ON COMMIT PRESERVE ROWS"""
)

_EVENT_STAGING = Table(
    _WORK_EVENT_STAGING_TABLE,
    MetaData(),
    Column("id", BigInteger, primary_key=True),
    Column("project_id", BigInteger, nullable=False),
    Column("tenant_id", BigInteger, nullable=True),
    Column("work_id", BigInteger, nullable=False),
    Column("observation_id", BigInteger, nullable=False),
    Column("run_id", BigInteger, nullable=False),
    Column("prompt_id", BigInteger, nullable=False),
    Column("platform_code", String(32), nullable=False),
    Column("business_at", DateTime(timezone=True), nullable=False),
    Column("stat_date", Date, nullable=False),
    Column("source_collected_at", DateTime(timezone=True), nullable=True),
    Column("matched_citation_count", Integer, nullable=False),
    Column("actual_matched_citation_count", Integer, nullable=False),
    Column("projection_version", Integer, nullable=False),
    Column("source_fact_schema_version", Integer, nullable=False),
)

_EVENT_STAGING_SRC_COLUMNS = [
    _EVENT_STAGING.c.project_id,
    _EVENT_STAGING.c.tenant_id,
    _EVENT_STAGING.c.work_id,
    _EVENT_STAGING.c.observation_id,
    _EVENT_STAGING.c.run_id,
    _EVENT_STAGING.c.prompt_id,
    _EVENT_STAGING.c.platform_code,
    _EVENT_STAGING.c.business_at,
    _EVENT_STAGING.c.stat_date,
    _EVENT_STAGING.c.source_collected_at,
    _EVENT_STAGING.c.matched_citation_count,
    _EVENT_STAGING.c.actual_matched_citation_count,
    _EVENT_STAGING.c.projection_version,
    _EVENT_STAGING.c.source_fact_schema_version,
]

_EVENT_TARGET_COLUMNS = [
    WorkCitationEvent.__table__.c.project_id,
    WorkCitationEvent.__table__.c.tenant_id,
    WorkCitationEvent.__table__.c.work_id,
    WorkCitationEvent.__table__.c.observation_id,
    WorkCitationEvent.__table__.c.run_id,
    WorkCitationEvent.__table__.c.prompt_id,
    WorkCitationEvent.__table__.c.platform_code,
    WorkCitationEvent.__table__.c.business_at,
    WorkCitationEvent.__table__.c.stat_date,
    WorkCitationEvent.__table__.c.source_collected_at,
    WorkCitationEvent.__table__.c.matched_citation_count,
    WorkCitationEvent.__table__.c.actual_matched_citation_count,
    WorkCitationEvent.__table__.c.projection_version,
    WorkCitationEvent.__table__.c.source_fact_schema_version,
]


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


def _settings():
    from app.core.config import get_settings

    return get_settings()


def _is_publishable(run: MonitorRun) -> bool:
    return (
        not run.is_deleted
        and run.completed_at is not None
        and run.analysis_status in _ANALYSIS_READY
        and run.fact_integrity_status == "passed"
        and run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    )


def _lock_tracked_works_statement(project_id: int, work_ids: Sequence[int]):
    """固定锁序的作品行锁语句：work_id 升序 + FOR UPDATE（PostgreSQL 生效）。"""
    return (
        select(TrackedWork.id)
        .where(
            TrackedWork.project_id == project_id,
            TrackedWork.id.in_(work_ids),
        )
        .order_by(TrackedWork.id)
        .with_for_update()
    )


def lock_tracked_works(
    db: Session, project_id: int, work_ids: Sequence[int]
) -> list[int]:
    """按 work_id 升序锁定多件作品行，返回实际锁定到的 id（SQLite 为 no-op 直读）。"""
    ids = list(dict.fromkeys(int(work_id) for work_id in work_ids))
    if not ids:
        return []
    rows = db.execute(_lock_tracked_works_statement(project_id, ids)).scalars().all()
    return [int(row) for row in rows]


def _enforce_run_fanout(work_ids) -> None:
    """Run 影响作品数超过配置阈值时抛出稳定错误码（在锁外计数后调用）。"""
    max_works = _settings().WORK_CITATION_RUN_MAX_AFFECTED_WORKS
    if len(work_ids) > max_works:
        raise ProjectionBuildError("projection_run_fanout_exceeded")


def _claim_engine(session_factory) -> Engine:
    """从 session_factory 取出专用 Engine；claim 全程使用该 Engine 的同一连接。"""
    probe = session_factory()
    try:
        return probe.get_bind()
    finally:
        probe.close()


def _pg_set_transaction_timeouts(db: Session) -> None:
    """短写事务内设置锁等待与语句超时（仅 PostgreSQL；数值来自配置 int，非用户输入）。"""
    settings = _settings()
    lock_ms = int(settings.WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS) * 1000
    stmt_ms = int(settings.WORK_CITATION_PROJECTION_STATEMENT_TIMEOUT_SECONDS) * 1000
    db.execute(text(f"SET LOCAL lock_timeout = {lock_ms}"))
    db.execute(text(f"SET LOCAL statement_timeout = {stmt_ms}"))


def _raise_projection_db_error(exc: Exception) -> None:
    """把数据库层异常映射为稳定错误码；其他异常原样上抛。

    项目锁定 psycopg2（>=2.9,<3），其异常暴露 ``pgcode`` 而非 ``sqlstate``；
    主路径读 ``pgcode``，``sqlstate`` 保留为其他驱动的回退。
    """
    code = "projection_database_error"
    if isinstance(exc, Exception) and getattr(exc, "__class__", None).__name__ in {
        "OperationalError",
        "StatementError",
    }:
        orig = getattr(exc, "orig", None)
        pg_code = getattr(orig, "pgcode", None)  # psycopg2 原生属性
        if pg_code is None:
            pg_code = getattr(orig, "sqlstate", None)  # 其他驱动回退
        if pg_code == "55P03":  # lock_not_available
            code = "projection_lock_timeout"
        elif pg_code == "57014":  # query_canceled（statement_timeout 触发）
            code = "projection_statement_timeout"
    raise ProjectionBuildError(code) from exc


def _load_alias_fingerprint(db: Session, project_id: int, work_id: int) -> str:
    """作品匹配输入指纹：别名、标题派生值、来源与同名组成员。

    锁外暂存与锁内复核使用同一口径；标题/域名或同名组成员变化都会使指纹
    不同，旧暂存不能覆盖新事实。
    """
    rows = db.execute(
        select(
            TrackedWorkUrlAlias.url_match_version,
            TrackedWorkUrlAlias.url_match_hash,
            TrackedWorkUrlAlias.normalized_url,
            TrackedWorkUrlAlias.tenant_id,
        )
        .where(
            TrackedWorkUrlAlias.project_id == project_id,
            TrackedWorkUrlAlias.work_id == work_id,
            TrackedWorkUrlAlias.is_deleted.is_(False),
        )
        .order_by(TrackedWorkUrlAlias.id)
    ).all()
    digest = hashlib.sha256()
    for row in rows:
        digest.update(repr(tuple(row)).encode("utf-8"))
    work = db.execute(
        select(
            TrackedWork.title_match_value,
            TrackedWork.normalized_domain,
            TrackedWork.tenant_id,
            TrackedWork.title,
        ).where(TrackedWork.id == work_id)
    ).one_or_none()
    digest.update(repr(tuple(work) if work is not None else None).encode("utf-8"))
    if work is not None and work[0] is not None:
        group_rows = db.execute(
            select(
                TrackedWork.id,
                TrackedWork.normalized_domain,
                TrackedWork.title_match_value,
            )
            .where(
                TrackedWork.project_id == project_id,
                TrackedWork.is_deleted.is_(False),
                TrackedWork.tenant_id.is_not_distinct_from(work[2]),
                TrackedWork.title_match_value == work[0],
            )
            .order_by(TrackedWork.id)
        ).all()
        for row in group_rows:
            digest.update(repr(tuple(row)).encode("utf-8"))
    generation = db.execute(
        select(WorkCitationProjectProjectionState.matching_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one_or_none()
    digest.update(repr(int(generation) if generation is not None else 0).encode("utf-8"))
    return digest.hexdigest()


def _revalidate_matching_generation(
    db: Session, project_id: int, policy_code: str, generation: int
) -> None:
    """锁内复核项目匹配规则/代次；变化说明同名组或规则已演进，丢弃暂存。"""
    row = db.execute(
        select(
            WorkCitationProjectProjectionState.matching_policy_code,
            WorkCitationProjectProjectionState.matching_generation,
        ).where(WorkCitationProjectProjectionState.project_id == project_id)
    ).one_or_none()
    code = str(row[0]) if row is not None else "url_v1"
    current_generation = int(row[1]) if row is not None else 0
    if code != policy_code or current_generation != int(generation):
        raise ProjectionBuildError("projection_generation_superseded")


def _matching_policy_from_claim(claim: WorkProjectionClaim) -> WorkCitationMatchPolicy:
    return WorkCitationMatchPolicy(
        project_id=claim.project_id,
        code=claim.matching_policy_code,  # type: ignore[arg-type]
        expected_code=claim.matching_policy_code,  # type: ignore[arg-type]
        generation=claim.matching_generation,
        published_generation=claim.matching_generation,
    )


def _revalidate_project_source_generation(
    db: Session, project_id: int, source_generation: int
) -> None:
    """锁内复核项目来源代数；变化说明 Run/别名事实已演进，丢弃暂存。"""
    value = db.execute(
        select(WorkCitationProjectProjectionState.source_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one_or_none()
    # 注意优先级：条件表达式整体必须是 (… or 0) != source_generation，
    # 否则 value 存在时条件恒为 int(value)（真值）→ 恒误判来源代数已演进
    if (int(value) if value is not None else 0) != source_generation:
        raise ProjectionBuildError("projection_source_generation_changed")


def _load_project(db: Session, project_id: int) -> MonitorProject | None:
    return db.execute(
        select(MonitorProject).where(MonitorProject.id == project_id)
    ).scalar_one_or_none()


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


def _matches_cte(project_id: int, policy, **kwargs):
    return build_work_citation_matches(
        project_id, policy=policy, **kwargs
    ).cte("wc_work_citation_matches")


def _build_run_events(
    db: Session,
    run: MonitorRun,
    project: MonitorProject,
    *,
    policy: WorkCitationMatchPolicy,
) -> list[WorkCitationEvent]:
    """按当前完整事实构建单个 Run 的引用事件（work_id + observation_id 唯一）。"""
    business_at = store_to_utc(run.completed_at)
    try:
        project_tz = ZoneInfo(project.timezone)
    except Exception as exc:  # pragma: no cover - 项目时区由项目配置入口保证
        raise ProjectionBuildError("invalid_project_timezone") from exc
    stat_date = business_at.astimezone(project_tz).date()

    matches = _matches_cte(run.project_id, policy)
    rows = db.execute(
        select(
            matches.c.work_id,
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
            func.count(
                func.distinct(
                    case(
                        (
                            ObservationCitation.is_citation.is_(True),
                            ObservationCitation.id,
                        )
                    )
                )
            ).label("actual_matched_citation_count"),
        )
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            TrackedWork.project_id == run.project_id,
            TrackedWork.is_deleted.is_(False),
            Observation.project_id == run.project_id,
            Observation.run_id == run.id,
            Observation.status == "success",
            Observation.is_valid.is_(True),
            Observation.collected_at.is_not(None),
            MonitorRun.id == run.id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_integrity_status == "passed",
        )
        .group_by(
            matches.c.work_id,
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
                actual_matched_citation_count=int(
                    row.actual_matched_citation_count
                ),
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
            func.sum(
                case(
                    (WorkCitationEvent.actual_matched_citation_count > 0, 1),
                    else_=0,
                )
            ).label("actual_citation_count"),
            func.sum(WorkCitationEvent.actual_matched_citation_count).label(
                "actual_matched_citation_count"
            ),
            func.count(
                func.distinct(
                    case(
                        (
                            WorkCitationEvent.actual_matched_citation_count > 0,
                            WorkCitationEvent.prompt_id,
                        )
                    )
                )
            ).label("actual_daily_citing_prompt_count"),
            func.min(
                case(
                    (
                        WorkCitationEvent.actual_matched_citation_count > 0,
                        WorkCitationEvent.business_at,
                    )
                )
            ).label("actual_first_cited_at"),
            func.max(
                case(
                    (
                        WorkCitationEvent.actual_matched_citation_count > 0,
                        WorkCitationEvent.business_at,
                    )
                )
            ).label("actual_last_cited_at"),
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
                actual_citation_count=int(row.actual_citation_count or 0),
                actual_matched_citation_count=int(
                    row.actual_matched_citation_count or 0
                ),
                actual_daily_citing_prompt_count=int(
                    row.actual_daily_citing_prompt_count or 0
                ),
                actual_first_cited_at=row.actual_first_cited_at,
                actual_last_cited_at=row.actual_last_cited_at,
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                rebuilt_at=rebuilt_at,
            )
        )
    db.flush()


def replace_run_projection(
    db: Session,
    run_id: int,
    *,
    policy: WorkCitationMatchPolicy | None = None,
) -> int:
    """按 Run 当前完整事实替换该 Run 全部事件并重建受影响日桶（会话版兼容路径）。

    锁外构建事件，锁内交换：新旧作品集合去重后按 ``work_id`` 升序锁定
    ``geo_tracked_work`` 行，超过 ``WORK_CITATION_RUN_MAX_AFFECTED_WORKS``
    抛出 ``projection_run_fanout_exceeded``。
    """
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
    if policy is None:
        policy = load_work_citation_match_policy(db, run.project_id)

    new_events = _build_run_events(db, run, project, policy=policy)
    affected = {event.work_id for event in new_events} | set(
        int(row)
        for row in db.execute(
            select(WorkCitationEvent.work_id)
            .where(WorkCitationEvent.run_id == run.id)
            .distinct()
        ).scalars()
    )
    _enforce_run_fanout(affected)
    lock_tracked_works(db, run.project_id, sorted(affected))

    old_keys = _load_event_keys(db, run.id)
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


def _work_event_where_conditions(
    project_id: int,
    work_id: int,
    *,
    start_at_utc: datetime,
    end_at_utc: datetime | None = None,
) -> list:
    """作品历史事件匹配条件（单一事实来源）；作品/别名范围由匹配关系约束。"""
    conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
        Observation.project_id == project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.collected_at.is_not(None),
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
        MonitorRun.completed_at.is_not(None),
        MonitorRun.completed_at >= start_at_utc,
    ]
    if end_at_utc is not None:
        conditions.append(MonitorRun.completed_at < end_at_utc)
    return conditions


def _build_work_events(
    db: Session,
    work: TrackedWork,
    project: MonitorProject,
    *,
    start_at_utc,
    end_at_utc=None,
    policy: WorkCitationMatchPolicy,
) -> list[WorkCitationEvent]:
    """按作品当前完整匹配关系与 [start_at_utc, end_at_utc) 内可发布 Run 重建事件。

    时间范围裁剪由数据库 WHERE 完成（``completed_at >= :start_at_utc`` 与可选的
    ``completed_at < :end_at_utc``），Python 不再按日期过滤。
    """
    try:
        project_tz = ZoneInfo(project.timezone)
    except Exception as exc:  # pragma: no cover
        raise ProjectionBuildError("invalid_project_timezone") from exc

    matches = _matches_cte(work.project_id, policy, work_ids=[work.id])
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
            func.count(
                func.distinct(
                    case(
                        (
                            ObservationCitation.is_citation.is_(True),
                            ObservationCitation.id,
                        )
                    )
                )
            ).label("actual_matched_citation_count"),
            MonitorRun.completed_at.label("completed_at"),
            MonitorRun.fact_schema_version.label("fact_schema_version"),
            TrackedWork.tenant_id.label("tenant_id"),
        )
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            *_work_event_where_conditions(
                work.project_id,
                work.id,
                start_at_utc=start_at_utc,
                end_at_utc=end_at_utc,
            )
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
        business_at = store_to_utc(row.completed_at)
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
                actual_matched_citation_count=int(
                    row.actual_matched_citation_count
                ),
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=int(row.fact_schema_version),
            )
        )
    return events


def replace_work_projection(
    db: Session,
    work_id: int,
    *,
    start_at: datetime,
    policy: WorkCitationMatchPolicy | None = None,
) -> int:
    """按作品重建范围内历史事件与日桶；范围外历史事件保持不变（会话版兼容路径）。"""
    work = _load_work(db, work_id)
    if work is None or work.is_deleted:
        return 0
    project = db.execute(
        select(MonitorProject).where(MonitorProject.id == work.project_id)
    ).scalar_one()
    if policy is None:
        policy = load_work_citation_match_policy(db, work.project_id)
    # 统一归一化到 aware UTC 后再派生两个边界，保证「新事件构建」与「范围删除」
    # 使用同一时间点，避免 naive 字面量被会话时区（Asia/Shanghai）解释导致偏移。
    if start_at.tzinfo is None:
        start_at = start_at.replace(tzinfo=ZoneInfo("UTC"))
    start_at_utc = start_at.astimezone(ZoneInfo("UTC"))
    lock_tracked_works(db, work.project_id, [work.id])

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
        db, work, project, start_at_utc=start_at_utc, policy=policy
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
    lock_tracked_works(db, work.project_id, [work.id])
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
    """Actor 一次性执行认领：dispatched→running 或 legacy running，token CAS 原子标记。

    双租约协议（设计 §10.4）：Dispatcher 认领 Run 只进入 ``dispatched`` 并设置
    120 秒消息交付租约、不消耗尝试次数；Actor 实际开始时才通过 token CAS 转为
    ``running``，此时增加执行尝试次数并把租约重置为从开始时计算的 360 秒执行
    租约（``WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS``），Broker 等待
    与重复交付不侵蚀执行租约、不消耗执行尝试。

    - 命中 ``dispatched`` 分支（新派发协议）：dispatched→running 的原子转移本身
      即「已认领」信号；已提交的 ``processed_at`` 不参与判定，被扫描器回收后
      重新派发的 Run 仍可被新 token 认领（提交前终止 → 执行租约到期 → 回收 → 恢复）；
    - 命中 ``running`` 分支（legacy Scheduler 预留路径）：保留 ``processed_at``
      为「已认领」信号，仅首个 Actor 命中 1 行，重投/并发消费直接 no-op；
    - 两种分支均把 ``lease_until`` 延长到完整执行租约，执行中的任务不会被扫描器
      反复回收；到期后由 Scheduler/Dispatcher 回收重新投递，恢复语义不变。
    """
    from app.core.config import get_settings

    settings = get_settings()
    now = now_utc()
    execution_lease = now + timedelta(
        seconds=settings.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS
    )
    result = db.execute(
        update(WorkCitationProjectionState)
        .where(
            WorkCitationProjectionState.run_id == run_id,
            WorkCitationProjectionState.dispatch_token == dispatch_token,
            WorkCitationProjectionState.lease_until.is_not(None),
            WorkCitationProjectionState.lease_until > now,
            or_(
                WorkCitationProjectionState.status == _DISPATCHED,
                and_(
                    WorkCitationProjectionState.status == _RUNNING,
                    WorkCitationProjectionState.processed_at.is_(None),
                ),
            ),
        )
        .values(
            status=_RUNNING,
            lease_until=execution_lease,
            processed_at=now,
            attempt_count=case(
                (
                    WorkCitationProjectionState.status == _DISPATCHED,
                    WorkCitationProjectionState.attempt_count + 1,
                ),
                else_=WorkCitationProjectionState.attempt_count,
            ),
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
) -> bool:
    """CAS 完成 Run 投影：同 token 才写 completed；token 已演进时 no-op 返回 False。"""
    state = _get_state(db, run_id)
    if state is None or state.dispatch_token != dispatch_token:
        return False
    state.status = _COMPLETED
    state.projected_event_count = event_count
    state.processed_at = now_utc()
    state.lease_until = None
    state.error_code = None
    db.flush()
    return True


# ---------------------------------------------------------------------------
# Task 3：作品行锁原子交换（claim 写协议）
#
# 所有修改某件作品 Event/Daily 的路径统一为两段式：TX1 在锁外用专用连接做
# 集合式暂存（PostgreSQL 落在会话级临时表 ``ON COMMIT PRESERVE ROWS``，
# SQLite 测试路径落在内存小结果集），TX2 是短写事务——按 work_id 升序锁定
# ``geo_tracked_work`` 行与状态行，复核 generation/token/来源代数/别名指纹后
# ``DELETE ... RETURNING`` + ``INSERT ... SELECT`` 原子交换，再做一次
# set-based Daily 聚合；任何失败完整回滚 Event/Daily/状态。
# ---------------------------------------------------------------------------


def _event_to_dict(event: WorkCitationEvent) -> dict:
    """SQLite 兼容路径：ORM 事件转为批量 INSERT 字典（与 PG 暂存列一一对应）。"""
    return {
        "project_id": event.project_id,
        "tenant_id": event.tenant_id,
        "work_id": event.work_id,
        "observation_id": event.observation_id,
        "run_id": event.run_id,
        "prompt_id": event.prompt_id,
        "platform_code": event.platform_code,
        "business_at": event.business_at,
        "stat_date": event.stat_date,
        "source_collected_at": event.source_collected_at,
        "matched_citation_count": event.matched_citation_count,
        "actual_matched_citation_count": event.actual_matched_citation_count,
        "projection_version": event.projection_version,
        "source_fact_schema_version": event.source_fact_schema_version,
    }


def _work_events_staging_select(
    project_id: int,
    work_id: int,
    *,
    start_at_utc: datetime,
    end_at_utc: datetime,
    project_timezone: str,
    policy: WorkCitationMatchPolicy,
):
    """PostgreSQL 专属：作品窗口事件集合式 SELECT（与 ``_build_work_events`` 同口径）。"""
    matches = _matches_cte(project_id, policy, work_ids=[work_id])
    return (
        select(
            literal(project_id).label("project_id"),
            TrackedWork.tenant_id.label("tenant_id"),
            matches.c.work_id.label("work_id"),
            Observation.id.label("observation_id"),
            Observation.run_id.label("run_id"),
            Observation.prompt_id.label("prompt_id"),
            Observation.platform_code.label("platform_code"),
            MonitorRun.completed_at.label("business_at"),
            cast(
                MonitorRun.completed_at.op("AT TIME ZONE")(
                    literal(project_timezone)
                ),
                Date,
            ).label("stat_date"),
            func.min(Observation.collected_at).label("source_collected_at"),
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            ),
            func.count(
                func.distinct(
                    case(
                        (
                            ObservationCitation.is_citation.is_(True),
                            ObservationCitation.id,
                        )
                    )
                )
            ).label("actual_matched_citation_count"),
            literal(CURRENT_WORK_CITATION_PROJECTION_VERSION).label(
                "projection_version"
            ),
            MonitorRun.fact_schema_version.label("source_fact_schema_version"),
        )
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            *_work_event_where_conditions(
                project_id,
                work_id,
                start_at_utc=start_at_utc,
                end_at_utc=end_at_utc,
            )
        )
        .group_by(
            matches.c.work_id,
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
            MonitorRun.completed_at,
            MonitorRun.fact_schema_version,
            TrackedWork.tenant_id,
        )
    )


def _run_events_staging_select(
    run: MonitorRun,
    project: MonitorProject,
    *,
    policy: WorkCitationMatchPolicy,
):
    """PostgreSQL 专属：单 Run 事件集合式 SELECT（与 ``_build_run_events`` 同口径）。"""
    matches = _matches_cte(run.project_id, policy)
    return (
        select(
            TrackedWork.project_id.label("project_id"),
            TrackedWork.tenant_id.label("tenant_id"),
            matches.c.work_id.label("work_id"),
            Observation.id.label("observation_id"),
            Observation.run_id.label("run_id"),
            Observation.prompt_id.label("prompt_id"),
            Observation.platform_code.label("platform_code"),
            MonitorRun.completed_at.label("business_at"),
            cast(
                MonitorRun.completed_at.op("AT TIME ZONE")(
                    literal(project.timezone)
                ),
                Date,
            ).label("stat_date"),
            func.min(Observation.collected_at).label("source_collected_at"),
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            ),
            func.count(
                func.distinct(
                    case(
                        (
                            ObservationCitation.is_citation.is_(True),
                            ObservationCitation.id,
                        )
                    )
                )
            ).label("actual_matched_citation_count"),
            literal(CURRENT_WORK_CITATION_PROJECTION_VERSION).label(
                "projection_version"
            ),
            MonitorRun.fact_schema_version.label("source_fact_schema_version"),
        )
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(
            TrackedWork.project_id == run.project_id,
            TrackedWork.is_deleted.is_(False),
            Observation.project_id == run.project_id,
            Observation.run_id == run.id,
            Observation.status == "success",
            Observation.is_valid.is_(True),
            Observation.collected_at.is_not(None),
            MonitorRun.id == run.id,
            MonitorRun.is_deleted.is_(False),
            MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
            MonitorRun.fact_integrity_status == "passed",
        )
        .group_by(
            matches.c.work_id,
            TrackedWork.project_id,
            TrackedWork.tenant_id,
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
            MonitorRun.completed_at,
            MonitorRun.fact_schema_version,
        )
    )


def _drop_staging_table(db: Session) -> None:
    db.execute(text(f"DROP TABLE IF EXISTS {_WORK_EVENT_STAGING_TABLE}"))


def _create_staging_table(db: Session) -> None:
    db.execute(_WORK_EVENT_STAGING_DDL)


def _copy_staging_events(db: Session) -> None:
    """PostgreSQL：按 1000 行分批从临时表 ``INSERT ... SELECT`` 进事件表。"""
    offset = 0
    while True:
        batch = (
            select(*_EVENT_STAGING_SRC_COLUMNS)
            .order_by(_EVENT_STAGING.c.id)
            .limit(_STAGING_INSERT_BATCH)
            .offset(offset)
        )
        result = db.execute(
            insert(WorkCitationEvent.__table__).from_select(
                _EVENT_TARGET_COLUMNS, batch
            )
        )
        if result.rowcount == 0:
            break
        offset += _STAGING_INSERT_BATCH


def _insert_sqlite_events(db: Session, staged: list[dict]) -> None:
    """SQLite 兼容路径：小结果集内存暂存，分批 INSERT VALUES。"""
    for index in range(0, len(staged), _STAGING_INSERT_BATCH):
        db.execute(
            insert(WorkCitationEvent.__table__).values(
                staged[index : index + _STAGING_INSERT_BATCH]
            )
        )


def _delete_events_returning_keys(db: Session, *conditions) -> set[DailyBucketKey]:
    """``DELETE ... RETURNING`` 删除事件并冻结受影响桶键（Event/Daily 同事务重建）。"""
    rows = db.execute(
        delete(WorkCitationEvent)
        .where(*conditions)
        .returning(
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
        )
        .execution_options(synchronize_session=False)
    ).all()
    return {
        DailyBucketKey(
            work_id=int(row[0]),
            stat_date=row[1],
            platform_code=str(row[2]),
        )
        for row in rows
    }


def _staged_bucket_keys(
    db: Session, staged: list[dict], *, is_pg: bool
) -> set[DailyBucketKey]:
    """新事件桶键集合：PG 从临时表读取，SQLite 从内存暂存读取。"""
    if is_pg:
        rows = db.execute(
            select(
                _EVENT_STAGING.c.work_id,
                _EVENT_STAGING.c.stat_date,
                _EVENT_STAGING.c.platform_code,
            ).distinct()
        ).all()
        return {
            DailyBucketKey(
                work_id=int(row[0]),
                stat_date=row[1],
                platform_code=str(row[2]),
            )
            for row in rows
        }
    return {
        DailyBucketKey(
            work_id=event["work_id"],
            stat_date=event["stat_date"],
            platform_code=str(event["platform_code"]),
        )
        for event in staged
    }


def _drop_staging_safe(conn) -> None:
    """清理会话级临时表；失败只记日志，不掩盖主流程结果。"""
    try:
        db = Session(bind=conn)
        db.execute(text(f"DROP TABLE IF EXISTS {_WORK_EVENT_STAGING_TABLE}"))
        db.commit()
        db.close()
    except Exception:  # noqa: BLE001 - 清理失败不改变调用方结果
        logger.warning("work projection staging cleanup failed", exc_info=True)


def replace_work_projection_claim(
    session_factory, claim: WorkProjectionClaim
) -> int:
    """Actor 写协议（作品）：锁外集合式暂存 + 短事务行锁原子交换。

    PostgreSQL：任务级临时表（``ON COMMIT PRESERVE ROWS``）承接集合式
    ``INSERT ... SELECT``，交换事务只做行锁、输入复核与原子替换；SQLite 测试
    路径使用小结果集 ORM 构造，两条路径对冻结样本结果一致。返回本次写入事件数。
    """
    engine = _claim_engine(session_factory)
    is_pg = engine.dialect.name == "postgresql"

    with engine.connect() as conn:
        # TX1：锁外暂存（可能的大工作量只发生在这里，不持任何作品行锁）；
        # Session 在连接上自动开启并提交自己的事务，同一连接复用两段事务。
        db = Session(bind=conn)
        try:
            work = _load_work(db, claim.work_id)
            if work is None or work.project_id != claim.project_id:
                raise ProjectionBuildError("projection_scope_mismatch")
            policy = _matching_policy_from_claim(claim)
            staged: list[dict] = []
            if claim.operation != "purge":
                project = _load_project(db, claim.project_id)
                if project is None:
                    raise ProjectionBuildError("projection_scope_mismatch")
                if is_pg:
                    _drop_staging_table(db)
                    _create_staging_table(db)
                    db.execute(
                        insert(_EVENT_STAGING)
                        .from_select(
                            _EVENT_STAGING_SRC_COLUMNS,
                            _work_events_staging_select(
                                claim.project_id,
                                claim.work_id,
                                start_at_utc=claim.window_start_at,
                                end_at_utc=claim.requested_at,
                                project_timezone=project.timezone,
                                policy=policy,
                            ),
                        )
                    )
                else:
                    events = _build_work_events(
                        db,
                        work,
                        project,
                        start_at_utc=claim.window_start_at,
                        end_at_utc=claim.requested_at,
                        policy=policy,
                    )
                    staged = [_event_to_dict(event) for event in events]
            staged_fingerprint = _load_alias_fingerprint(
                db, claim.project_id, claim.work_id
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

        try:
            # TX2：短写事务原子交换
            db = Session(bind=conn)
            try:
                if is_pg:
                    _pg_set_transaction_timeouts(db)
                locked = lock_tracked_works(db, claim.project_id, [claim.work_id])
                if not locked or locked[0] != claim.work_id:
                    raise ProjectionBuildError("projection_scope_mismatch")
                state = db.execute(
                    select(WorkCitationWorkProjectionState)
                    .where(
                        WorkCitationWorkProjectionState.work_id == claim.work_id
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if (
                    state is None
                    or state.requested_generation != claim.generation
                    or state.dispatch_token != claim.dispatch_token
                    or state.status != _RUNNING
                ):
                    raise ProjectionBuildError("projection_generation_superseded")
                _revalidate_matching_generation(
                    db,
                    claim.project_id,
                    claim.matching_policy_code,
                    claim.matching_generation,
                )
                _revalidate_project_source_generation(
                    db, claim.project_id, claim.source_generation
                )
                if (
                    _load_alias_fingerprint(db, claim.project_id, claim.work_id)
                    != staged_fingerprint
                ):
                    raise ProjectionBuildError("projection_scope_mismatch")
                if claim.operation == "purge":
                    old_keys = _delete_events_returning_keys(
                        db, WorkCitationEvent.work_id == claim.work_id
                    )
                    new_keys: set[DailyBucketKey] = set()
                else:
                    old_keys = _delete_events_returning_keys(
                        db,
                        WorkCitationEvent.work_id == claim.work_id,
                        WorkCitationEvent.business_at >= claim.window_start_at,
                        WorkCitationEvent.business_at < claim.requested_at,
                    )
                    new_keys = _staged_bucket_keys(db, staged, is_pg=is_pg)
                # purge 不建临时表：跳过拷贝/插入，避免 PG 访问不存在的
                # wc_proj_event_staging（Critical 修复：此前无条件拷贝必失败）
                if claim.operation != "purge":
                    if is_pg:
                        _copy_staging_events(db)
                    else:
                        _insert_sqlite_events(db, staged)
                rebuild_daily_buckets(db, old_keys | new_keys)
                if claim.operation == "purge":
                    event_count = 0
                elif is_pg:
                    event_count = int(
                        db.execute(
                            select(func.count()).select_from(_EVENT_STAGING)
                        ).scalar_one()
                    )
                else:
                    event_count = len(staged)
                from app.geo_monitoring.services.work_citation_projection_state import (
                    complete_work_projection,
                )

                completed = complete_work_projection(
                    db,
                    claim.work_id,
                    claim.generation,
                    claim.dispatch_token,
                    event_count=event_count,
                    coverage_start_at=(
                        None
                        if claim.operation == "purge"
                        else claim.window_start_at
                    ),
                    coverage_through_at=(
                        None
                        if claim.operation == "purge"
                        else claim.requested_at
                    ),
                    completed_projection_version=(
                        None
                        if claim.operation == "purge"
                        else claim.projection_version
                    ),
                    source_generation_snapshot=claim.source_generation,
                )
                if not completed:
                    raise ProjectionBuildError("projection_generation_superseded")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()
        except ProjectionBuildError:
            raise
        except Exception as exc:
            _raise_projection_db_error(exc)
        finally:
            if is_pg:
                _drop_staging_safe(conn)
        return event_count


def replace_run_projection_claim(
    session_factory,
    run_id: int,
    token: str,
    source_generation: int,
    *,
    renew_barrier: Callable[[], None] | None = None,
) -> int:
    """Actor 写协议（Run）：锁外集合式暂存 + 短事务按 work_id 升序行锁原子交换。

    新旧受影响作品集合去重后统一按 ``work_id`` 升序锁定；超过
    ``WORK_CITATION_RUN_MAX_AFFECTED_WORKS`` 抛出 ``projection_run_fanout_exceeded``
    （在锁外计数，不进入短写事务）。``renew_barrier`` 回调在 TX1 暂存提交后、
    TX2 最终写入前恰好调用一次，供 Run Actor 按固定间隔续租 P0 barrier
    （设计 §9.3「每次最终写入前至少续租一次」）；回调异常由调用方负责吞掉。
    返回本次写入事件数。
    """
    engine = _claim_engine(session_factory)
    is_pg = engine.dialect.name == "postgresql"

    with engine.connect() as conn:
        # TX1：锁外暂存与扇形计数（Session 在连接上自动开启并提交自己的事务）
        db = Session(bind=conn)
        try:
            run = db.execute(
                select(MonitorRun).where(MonitorRun.id == run_id)
            ).scalar_one_or_none()
            if run is None or run.is_deleted:
                _write_projection_completed(db, run_id, token, 0)
                db.commit()
                return 0
            if run.completed_at is None:
                raise ProjectionBuildError("projection_missing_run_completed_at")
            if not _is_publishable(run):
                _write_projection_completed(db, run_id, token, 0)
                db.commit()
                return 0
            project = _load_project(db, run.project_id)
            if project is None:
                raise ProjectionBuildError("projection_scope_mismatch")
            project_id = int(run.project_id)
            policy = load_work_citation_match_policy(db, project_id)
            staged: list[dict] = []
            if is_pg:
                _drop_staging_table(db)
                _create_staging_table(db)
                db.execute(
                    insert(_EVENT_STAGING)
                    .from_select(
                        _EVENT_STAGING_SRC_COLUMNS,
                        _run_events_staging_select(
                            run, project, policy=policy
                        ),
                    )
                )
                old_ids = (
                    select(WorkCitationEvent.work_id)
                    .where(WorkCitationEvent.run_id == run_id)
                    .distinct()
                )
                new_ids = select(_EVENT_STAGING.c.work_id).distinct()
                affected = sorted(
                    int(row)
                    for row in db.execute(
                        union(old_ids, new_ids)
                    ).scalars().all()
                )
            else:
                staged = [
                    _event_to_dict(event)
                    for event in _build_run_events(
                        db, run, project, policy=policy
                    )
                ]
                old_ids = db.execute(
                    select(WorkCitationEvent.work_id)
                    .where(WorkCitationEvent.run_id == run_id)
                    .distinct()
                ).scalars()
                affected = sorted(
                    {event["work_id"] for event in staged}
                    | {int(row) for row in old_ids}
                )
            _enforce_run_fanout(affected)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

        if renew_barrier is not None:
            renew_barrier()

        try:
            # TX2：短写事务原子交换
            db = Session(bind=conn)
            try:
                if is_pg:
                    _pg_set_transaction_timeouts(db)
                locked = lock_tracked_works(db, project_id, affected)
                if set(locked) != set(affected):
                    raise ProjectionBuildError("projection_scope_mismatch")
                state = db.execute(
                    select(WorkCitationProjectionState)
                    .where(WorkCitationProjectionState.run_id == run_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if (
                    state is None
                    or state.dispatch_token != token
                    or state.status != _RUNNING
                ):
                    raise ProjectionBuildError("projection_generation_superseded")
                _revalidate_matching_generation(
                    db, project_id, policy.code, policy.generation
                )
                _revalidate_project_source_generation(
                    db, project_id, source_generation
                )
                old_keys = _delete_events_returning_keys(
                    db, WorkCitationEvent.run_id == run_id
                )
                if is_pg:
                    _copy_staging_events(db)
                else:
                    _insert_sqlite_events(db, staged)
                new_keys = _staged_bucket_keys(db, staged, is_pg=is_pg)
                rebuild_daily_buckets(db, old_keys | new_keys)
                if is_pg:
                    event_count = int(
                        db.execute(
                            select(func.count()).select_from(_EVENT_STAGING)
                        ).scalar_one()
                    )
                else:
                    event_count = len(staged)
                if not _write_projection_completed(
                    db, run_id, token, event_count
                ):
                    raise ProjectionBuildError("projection_generation_superseded")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()
        except ProjectionBuildError:
            raise
        except Exception as exc:
            _raise_projection_db_error(exc)
        finally:
            if is_pg:
                _drop_staging_safe(conn)
        return event_count


def _kick_dispatch_safely(
    session_factory=None, *, project_id: int | None = None, subject_type: str | None = None
) -> None:
    """Actor 终结后恰好一次即时补位；kick 异常只记日志，不回滚已提交投影。

    ``project_id`` / ``subject_type`` 用于记录槽位释放到下一次认领尝试的
    回填延迟事件（``projection_backfill_delay``），不计入失败状态。
    """
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        kick_work_citation_projection_dispatch,
    )

    kick_started = time.monotonic()
    try:
        kick_work_citation_projection_dispatch(session_factory)
        if subject_type is not None:
            # 仅对实际释放槽位的 Actor 记录回填延迟；no-op 终结不产生事件。
            log_projection_event(
                logger,
                "projection_backfill_delay",
                project_id=project_id if project_id is not None else 0,
                subject_type=subject_type,
                duration_ms=_elapsed_ms(kick_started),
            )
    except Exception:  # noqa: BLE001
        logger.warning(
            "work citation projection dispatch kick failed project_id=%s subject_type=%s",
            project_id,
            subject_type,
            exc_info=True,
        )


def _fail_work_projection(factory, claim, error_code: str) -> None:
    """独立短事务记录 Work 执行失败（稳定错误码 + 退避重试时间）。

    新一代请求已清空旧 token，CAS 不命中时 no-op，不覆盖新代状态；
    失败状态写不进时由执行租约到期后的 Dispatcher 回收恢复。
    """
    from app.geo_monitoring.services.work_citation_projection_state import (
        fail_work_projection,
    )

    try:
        with factory() as db:
            fail_work_projection(
                db,
                claim.work_id,
                claim.generation,
                claim.dispatch_token,
                error_code=error_code,
            )
            db.commit()
    except Exception:  # noqa: BLE001
        logger.warning(
            "work projection fail record failed work_id=%s",
            claim.work_id,
            exc_info=True,
        )


def _renew_barrier_safely(factory, project_id: int, run_id: int, token: str) -> None:
    """Run Actor 计算期间续租 P0 barrier：短事务 token CAS，失败只记日志。

    屏障已被新 token 接管/释放时返回 False 即不命中，Actor 不得以新 token
    接管，屏障周期由 Dispatcher 排空循环管理。
    """
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        renew_run_projection_barrier,
    )

    try:
        with factory() as db:
            renew_run_projection_barrier(db, project_id, run_id, token)
            db.commit()
    except Exception:  # noqa: BLE001
        logger.warning(
            "run projection barrier renew failed run_id=%s", run_id, exc_info=True
        )


def _release_barrier_safely(factory, project_id: int, run_id: int, token: str) -> None:
    """Run Actor 终结释放 P0 barrier：短事务 token CAS，失败只记日志。

    同 token 才解除；发现新 token 时不得触碰新屏障，扫描器会按新 Run 周期
    管理该屏障。
    """
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        release_run_projection_barrier,
    )

    try:
        with factory() as db:
            release_run_projection_barrier(db, project_id, run_id, token)
            db.commit()
    except Exception:  # noqa: BLE001
        logger.warning(
            "run projection barrier release failed run_id=%s", run_id, exc_info=True
        )


def _validate_run_projection_entry(
    factory, run_id: int, token: str
) -> int | None:
    """Run Actor 入口复核（设计 §9.3）：barrier 归属 + 同项目活动 Works 为零。

    通过时返回该项目 project_id；违例返回 None（不进入锁外计算，交由
    Dispatcher 重新排空，Actor 仍补位一次）。barrier 功能关闭
    （``WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED`` 为 False）
    时跳过复核直接放行，避免运行饿死。
    """
    from app.core.config import get_settings

    settings = get_settings()
    with factory() as db:
        row = db.execute(
            select(WorkCitationProjectionState.project_id).where(
                WorkCitationProjectionState.run_id == run_id
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        project_id = int(row)
        if not getattr(
            settings, "WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED", True
        ):
            return project_id
        barrier = db.execute(
            select(
                WorkCitationProjectProjectionState.run_barrier_run_state_id,
                WorkCitationProjectProjectionState.run_barrier_token,
            ).where(
                WorkCitationProjectProjectionState.project_id == project_id,
                WorkCitationProjectProjectionState.run_barrier_active.is_(True),
            )
        ).one_or_none()
        if barrier is None or barrier[0] != run_id or barrier[1] != token:
            return None
        now = now_utc()
        active_works = db.scalar(
            select(func.count())
            .select_from(WorkCitationWorkProjectionState)
            .where(
                WorkCitationWorkProjectionState.project_id == project_id,
                WorkCitationWorkProjectionState.status.in_((_DISPATCHED, _RUNNING)),
                WorkCitationWorkProjectionState.lease_until.is_not(None),
                WorkCitationWorkProjectionState.lease_until > now,
            )
        )
        if active_works:
            return None
    return project_id


def _load_source_generation(factory, project_id: int) -> int:
    """Run Actor 冻结项目来源代数；无项目控制行时取 0（与 Work 路径同语义）。"""
    with factory() as db:
        value = db.execute(
            select(WorkCitationProjectProjectionState.source_generation).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one_or_none()
        return int(value) if value is not None else 0


def execute_work_projection(
    work_id: int, generation: int, dispatch_token: str, session_factory=None
) -> None:
    """Work Actor 服务入口：短事务执行认领 → 锁外暂存 → 短事务原子交换/完成。

    流程（设计 §9.2 / §10.4）：
    - 短事务 ``claim_work_execution``：dispatched→running token CAS 才启动
      360 秒执行租约并递增 attempt；同 token 重复消息/代数演进/交付租约过期
      命中 0 行直接 no-op（Broker 等待不侵蚀执行租约，交付失败不消耗尝试）；
    - ``replace_work_projection_claim``：锁外暂存 + 短事务按 work_id 升序行锁
      原子交换并内部 CAS 完成；superseded 由稳定错误码承载；
    - 失败在独立短事务记录稳定错误码与退避重试时间，不覆盖新一代状态；
    - ``finally`` 恰好一次 kick，kick 异常只记日志，不回滚已提交投影。
    """
    from app.core.database import SessionLocal

    factory = session_factory or SessionLocal
    started = time.monotonic()
    claimed = None
    try:
        with factory() as db:
            from app.geo_monitoring.services.work_citation_projection_state import (
                claim_work_execution,
            )

            claim = claim_work_execution(db, work_id, generation, dispatch_token)
            db.commit()
            if claim is None:
                return
            claimed = claim
        try:
            replace_work_projection_claim(factory, claim)
        except ProjectionBuildError as exc:
            _fail_work_projection(factory, claim, exc.code)
            if exc.code == "projection_lock_timeout":
                log_projection_event(
                    logger,
                    "projection_lock_timeout",
                    project_id=claim.project_id,
                    subject_type="work",
                    duration_ms=_elapsed_ms(started),
                    token=dispatch_token,
                )
        except Exception as exc:  # noqa: BLE001 - 只写稳定错误码
            logger.warning(
                "work projection failed work_id=%s generation=%s",
                work_id,
                generation,
                exc_info=True,
            )
            _fail_work_projection(factory, claim, "projection_unknown_error")
        else:
            log_projection_event(
                logger,
                "projection_actor_completed",
                project_id=claim.project_id,
                subject_type="work",
                duration_ms=_elapsed_ms(started),
                token=dispatch_token,
            )
    finally:
        _kick_dispatch_safely(
            factory,
            project_id=claimed.project_id if claimed is not None else None,
            subject_type="work" if claimed is not None else None,
        )


def execute_run_projection(
    run_id: int, dispatch_token: str, session_factory=None
) -> None:
    """Run Actor 服务入口：入口复核 → 短事务执行认领 → 锁外暂存 → 原子交换。

    流程（设计 §9.3 / §10.4）：
    - 入口复核 P0 barrier：``run_barrier_run_state_id == run_id`` 且
      ``run_barrier_token == dispatch_token`` 且同项目活动 Works 为零；违例
      跳过计算（不消耗尝试），交由 Dispatcher 重新排空，仍补位一次；
    - 短事务 ``claim_run_execution``：dispatched→running（或 legacy running）
      token CAS 置执行标记、递增执行尝试并重置 360 秒执行租约；重复消息 no-op；
    - ``replace_run_projection_claim`` 锁外暂存 + 短事务原子交换；计算期间按
      固定间隔续租 barrier（每次最终写入前至少一次，由 ``renew_barrier`` 回调
      承载），来源代数在计算前冻结；
    - 成功/失败/superseded 均以同 token CAS 释放 barrier，发现新 token 时
      不得触碰新屏障；
    - ``finally`` 恰好一次 kick，kick 异常只记日志，不回滚已提交投影。
    """
    from app.core.database import SessionLocal

    factory = session_factory or SessionLocal
    started = time.monotonic()
    claimed_project_id = None
    try:
        project_id = _validate_run_projection_entry(factory, run_id, dispatch_token)
        if project_id is None:
            return
        with factory() as db:
            claimed = claim_run_execution(db, run_id, dispatch_token)
            db.commit()
            if not claimed:
                return
        claimed_project_id = project_id
        source_generation = _load_source_generation(factory, project_id)
        try:
            replace_run_projection_claim(
                factory,
                run_id,
                dispatch_token,
                source_generation,
                renew_barrier=lambda: _renew_barrier_safely(
                    factory, project_id, run_id, dispatch_token
                ),
            )
        except ProjectionBuildError as exc:
            with factory() as db:
                _write_projection_failed(db, run_id, dispatch_token, exc.code)
                db.commit()
            if exc.code == "projection_lock_timeout":
                log_projection_event(
                    logger,
                    "projection_lock_timeout",
                    project_id=project_id,
                    subject_type="run",
                    duration_ms=_elapsed_ms(started),
                    token=dispatch_token,
                )
        except Exception as exc:  # noqa: BLE001 - 只写稳定错误码
            logger.warning(
                "run projection failed run_id=%s", run_id, exc_info=True
            )
            with factory() as db:
                _write_projection_failed(
                    db, run_id, dispatch_token, "projection_unknown_error"
                )
                db.commit()
        else:
            log_projection_event(
                logger,
                "projection_actor_completed",
                project_id=project_id,
                subject_type="run",
                duration_ms=_elapsed_ms(started),
                token=dispatch_token,
            )
        finally:
            _release_barrier_safely(factory, project_id, run_id, dispatch_token)
    finally:
        _kick_dispatch_safely(
            factory,
            project_id=claimed_project_id,
            subject_type="run" if claimed_project_id is not None else None,
        )


def _backfill_missing_run_states(
    db: Session,
    *,
    limit: int,
    cursor: tuple[datetime, int] | None = None,
) -> tuple[int, tuple[datetime, int] | None]:
    """补建「满足发布门禁但无状态行」的 Run 的 pending 状态。

    返回 ``(created, last_cursor)``：``last_cursor`` 为 ``(completed_at, id)``
    键集游标（aware UTC，按 ``completed_at, id`` 升序推进），本批无候选时返回
    ``None``。每日维护（Task 8）用它实现跨轮续扫的持久断点；60 秒扫描的既有
    无游标调用不受影响。
    """
    from app.core.config import get_settings

    settings = get_settings()
    cutoff = now_utc() - timedelta(
        days=settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS
    )
    stmt = (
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
    )
    if cursor is not None:
        boundary_naive = _to_store_naive(cursor[0])
        stmt = stmt.where(
            or_(
                MonitorRun.completed_at > boundary_naive,
                and_(
                    MonitorRun.completed_at == boundary_naive,
                    MonitorRun.id > cursor[1],
                ),
            )
        )
    missing_rows = db.execute(stmt).scalars()
    created = 0
    last_cursor = cursor
    for run in missing_rows:
        mark_run_projection_pending(db, run)
        created += 1
        last_cursor = (store_to_utc(run.completed_at), run.id)
    if created == 0:
        return 0, None
    return created, last_cursor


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
    """统一派发壳：委托给 Dispatcher 的唯一认领函数（8 槽背压 + P0 Barrier）。

    原扫描中的补建缺失 RunState 与 requeue 过期 completed/stale 语义已按设计
    §10.3 移交后续维护任务，本壳不再执行历史扫描。
    """
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        kick_work_citation_projection_dispatch,
    )

    return kick_work_citation_projection_dispatch(session_factory)


@dataclass(frozen=True, slots=True)
class ProjectionRecoveryBranchResult:
    """投影恢复合并执行的独立分支计数与错误（设计 §13.2，Task 10）。

    ``projection_branch`` 与 ``link_check_branch`` 分别执行、分别计数；
    一分支失败只记录到 ``branch_errors``，不抹掉另一分支结果。
    """

    projection_dispatched: int = 0
    link_checks_dispatched: int = 0
    branch_errors: tuple[str, ...] = ()


def execute_projection_recovery_branches(
    session_factory,
    settings,
    *,
    maintenance_timezone: str,
) -> ProjectionRecoveryBranchResult:
    """投影恢复合并执行（设计 §13.2 OR 语义，Task 10）。

    ``projection_branch = WORK_CITATION_PROJECTION_ENABLED``；
    ``link_check_branch = WORK_CITATION_TRACKING_ENABLED AND
    WORK_TRACKING_LINK_CHECK_ENABLED``。两分支均开时分别执行、分别计数；
    一分支失败不抹掉另一分支结果，错误以 ``branch_errors`` 单独记录。
    ``maintenance_timezone`` 来自 Handler 读取的 daily maintenance 调度行
    时区（显式透传，不回退 Settings）。
    """
    from app.geo_monitoring.services.work_link_checker import (
        work_link_check_scan_callback,
    )

    projection_branch = bool(
        getattr(settings, "WORK_CITATION_PROJECTION_ENABLED", False)
    )
    link_check_branch = bool(
        getattr(settings, "WORK_CITATION_TRACKING_ENABLED", False)
        and getattr(settings, "WORK_TRACKING_LINK_CHECK_ENABLED", False)
    )

    projection_dispatched = 0
    link_checks_dispatched = 0
    branch_errors: list[str] = []
    if projection_branch:
        try:
            projection_dispatched = work_citation_projection_scan_callback(
                session_factory
            )
        except Exception as exc:  # noqa: BLE001 分支隔离，错误单独记录
            branch_errors.append(f"projection_branch: {exc}")
            logger.exception("projection recovery branch failed: projection")
    if link_check_branch:
        try:
            link_checks_dispatched = work_link_check_scan_callback(
                session_factory=session_factory,
                maintenance_timezone=maintenance_timezone,
            )
        except Exception as exc:  # noqa: BLE001 分支隔离，错误单独记录
            branch_errors.append(f"link_check_branch: {exc}")
            logger.exception("projection recovery branch failed: link_check")
    return ProjectionRecoveryBranchResult(
        projection_dispatched=projection_dispatched,
        link_checks_dispatched=link_checks_dispatched,
        branch_errors=tuple(branch_errors),
    )
