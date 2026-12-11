"""作品引用投影每日 04:00 维护：单实例租约、缺失状态补建、增量对账与持久游标。

对应设计 §10.3 / §11.3 / §15.2 / §18（2026-08-15 并发优化）：

- 维护入口先在 ``geo_work_citation_project_projection_state`` 的全局哨兵行
  （``project_id=0``）上以 token CAS 获取单实例租约；只有 token 持有者推进
  keyset 游标（Run ``(completed_at, id)``、作品 ``work_id``）与全局水位
  ``reconcile_watermark_at``。旧实例完成当前 ≤100 行批次后 token 已失效，
  续租/游标保存均按 token 比对判定失效并停止，不会产生双写；
- 缺失状态补建：最近 ``WORK_CITATION_PROJECTION_BACKFILL_DAYS``（180 天）
  满足发布门禁但缺 RunState 的 Run → pending；所有有效但缺 WorkState 的
  作品 → P3 ``version_upgrade`` pending/stale。依赖唯一约束 + upsert/CAS
  幂等，重复维护不重复建；只写 pending/stale 状态行，绝不重建 Event/Daily；
- 增量对账：候选仅来自 (i) ``reconcile_watermark_at`` 后更新的 RunState /
  WorkState、(ii) 最近 48 小时重建的 Daily 桶、(iii)
  ``hash(work_id, maintenance_date) % 100 < 1`` 的稳定 1% 抽样；逐批比较
  ``projected_event_count`` / 桶数 / 最早最晚业务时间与真实 Event/Daily 聚合，
  差异只转 P3 ``reconcile`` 请求（Run 则标记 stale），绝不内联修复；
- 只有整轮成功（补建游标到底 + 对账未被截断）才推进 ``reconcile_watermark_at``；
- 每周全量 dry-run 由 ``WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED``
  门控且不挂入每日 Cron，本模块不执行全量历史聚合；
- 每批 ≤100 行单事务提交；单轮候选上限 ``WORK_CITATION_MAINTENANCE_MAX_
  CANDIDATES``（5000），超限告警并保留游标/水位供下一轮续扫。
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Select, and_, case, func, or_, select, true, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.timezone import now_store, now_utc, store_to_utc, to_store
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    TrackedWork,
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
    MATCHING_POLICY_XHS_TITLE_V1,
    WorkCitationMatchPolicy,
    build_work_citation_matches,
    load_work_citation_match_policy,
)
from app.geo_monitoring.services.work_citation_projection_dispatch import (
    _elapsed_ms,
    log_projection_event,
)

logger = logging.getLogger(__name__)

# 全局维护控制行（游标、水位、维护租约的单一事实来源）。
_MAINTENANCE_CONTROL_PROJECT_ID = 0
# 维护租约时长：覆盖整轮维护的保守余量（04:00 维护通常数分钟内完成）。
_MAINTENANCE_LEASE_SECONDS = 2 * 3600

_COMPLETED = "completed"
_ANALYSIS_READY = ("completed", "partial_success")


@dataclass(frozen=True, slots=True)
class MaintenanceResult:
    """一次维护轮次的统计结果。

    ``maintenance_date`` / ``maintenance_boundary`` 来自调度行计划时刻与
    显式时区（设计 §13.1，Task 10）；``lease_acquired`` 表示本轮是否持有
    全局单实例租约（False 表示租约被他实例持有而跳过）。
    """

    run_states_created: int
    work_states_created: int
    reconcile_candidates: int
    link_checks_dispatched: int
    cursor_exhausted: bool
    maintenance_date: date | None = None
    maintenance_boundary: datetime | None = None
    lease_acquired: bool = True
    matching_published_projects: int = 0


def _settings():
    from app.core.config import get_settings

    return get_settings()


def _load_control_row(
    db: Session,
) -> WorkCitationProjectProjectionState | None:
    return db.execute(
        select(WorkCitationProjectProjectionState).where(
            WorkCitationProjectProjectionState.project_id
            == _MAINTENANCE_CONTROL_PROJECT_ID
        )
    ).scalar_one_or_none()


# ---------------------------------------------------------------------------
# 维护租约（token CAS，跨 PG / SQLite）
# ---------------------------------------------------------------------------


def _acquire_maintenance_lease(db: Session, now: datetime) -> str | None:
    """CAS 获取全局维护租约：仅当现有租约为空或已过期时接管。

    返回新 token；另一实例持有有效租约时返回 ``None``。哨兵行
    （``project_id=0``）不存在时由 ON CONFLICT 路径插入。
    """
    token = uuid4().hex
    lease_until = now + timedelta(seconds=_MAINTENANCE_LEASE_SECONDS)
    target = WorkCitationProjectProjectionState
    values = {
        "project_id": _MAINTENANCE_CONTROL_PROJECT_ID,
        "maintenance_token": token,
        "maintenance_lease_until": lease_until,
    }
    available = or_(
        target.maintenance_lease_until.is_(None),
        target.maintenance_lease_until <= now,
    )
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = (
            pg_insert(target)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[target.project_id],
                set_={
                    "maintenance_token": token,
                    "maintenance_lease_until": lease_until,
                },
                where=available,
            )
            .returning(target.maintenance_token)
        )
    else:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        stmt = (
            sqlite_insert(target)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[target.project_id],
                set_={
                    "maintenance_token": token,
                    "maintenance_lease_until": lease_until,
                },
                where=available,
            )
            .returning(target.maintenance_token)
        )
    row = db.execute(stmt).scalar_one_or_none()
    return str(row) if row is not None else None


def _ensure_maintenance_lease(db: Session, token: str, now: datetime) -> bool:
    """token 续租：仅当同一 token 且租约仍有效时延长租约。

    返回 ``False`` 表示 token 已失效（被接管或租约过期），调用方必须停止。

    不变量（review 1/5 固化）：租约只对入口冻结的 ``now`` 计算，最长为
    「入口时刻 + 2 小时」；旧实例绝不会用活时钟自我延长（否则会挤占新实例
    的 takeover 窗口），它只通过 token 被接管（本函数 WHERE token 比对
    rowcount==1 失败）而停止。
    """
    target = WorkCitationProjectProjectionState
    result = db.execute(
        update(target)
        .where(
            target.project_id == _MAINTENANCE_CONTROL_PROJECT_ID,
            target.maintenance_token == token,
            target.maintenance_lease_until.is_not(None),
            target.maintenance_lease_until > now,
        )
        .values(
            maintenance_lease_until=now
            + timedelta(seconds=_MAINTENANCE_LEASE_SECONDS)
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _release_maintenance_lease(db: Session, token: str, now: datetime) -> bool:
    """释放维护租约并记录 ``last_maintenance_at``（token 比对，幂等）。"""
    target = WorkCitationProjectProjectionState
    result = db.execute(
        update(target)
        .where(
            target.project_id == _MAINTENANCE_CONTROL_PROJECT_ID,
            target.maintenance_token == token,
        )
        .values(
            maintenance_token=None,
            maintenance_lease_until=None,
            last_maintenance_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _save_run_cursor(
    db: Session, token: str, now: datetime, completed_at: datetime, run_id: int
) -> bool:
    """推进 Run keyset 游标（``(completed_at, id)``）；token 失效返回 False。"""
    target = WorkCitationProjectProjectionState
    result = db.execute(
        update(target)
        .where(
            target.project_id == _MAINTENANCE_CONTROL_PROJECT_ID,
            target.maintenance_token == token,
            target.maintenance_lease_until.is_not(None),
            target.maintenance_lease_until > now,
        )
        .values(run_cursor_completed_at=completed_at, run_cursor_id=run_id)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _save_work_cursor(db: Session, token: str, now: datetime, work_id: int) -> bool:
    """推进作品 keyset 游标（``work_id``）；token 失效返回 False。"""
    target = WorkCitationProjectProjectionState
    result = db.execute(
        update(target)
        .where(
            target.project_id == _MAINTENANCE_CONTROL_PROJECT_ID,
            target.maintenance_token == token,
            target.maintenance_lease_until.is_not(None),
            target.maintenance_lease_until > now,
        )
        .values(work_cursor_id=work_id)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _save_reconcile_watermark(db: Session, token: str, now: datetime) -> bool:
    """推进全局对账水位；token 失效返回 False（整轮不完整时不得推进）。"""
    target = WorkCitationProjectProjectionState
    result = db.execute(
        update(target)
        .where(
            target.project_id == _MAINTENANCE_CONTROL_PROJECT_ID,
            target.maintenance_token == token,
            target.maintenance_lease_until.is_not(None),
            target.maintenance_lease_until > now,
        )
        .values(reconcile_watermark_at=now)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


# ---------------------------------------------------------------------------
# 缺失状态补建
# ---------------------------------------------------------------------------


def _run_backfill_run_states(
    session_factory: sessionmaker,
    token: str,
    now: datetime,
    settings,
) -> tuple[int, bool]:
    """Run 缺失状态补建：keyset ``(completed_at, id)`` 游标逐批推进。

    返回 ``(created, exhausted)``；token 失效时停止（已保存游标保留）。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        _backfill_missing_run_states,
    )

    batch_size = settings.WORK_CITATION_MAINTENANCE_BATCH_SIZE
    max_candidates = settings.WORK_CITATION_MAINTENANCE_MAX_CANDIDATES
    created = 0
    exhausted = False
    cursor = None
    while True:
        with session_factory() as db:
            if not _ensure_maintenance_lease(db, token, now):
                break
            if cursor is None:
                row = _load_control_row(db)
                if (
                    row is not None
                    and row.run_cursor_completed_at is not None
                    and row.run_cursor_id is not None
                ):
                    cursor = (
                        store_to_utc(row.run_cursor_completed_at),
                        int(row.run_cursor_id),
                    )
            batch_created, last_cursor = _backfill_missing_run_states(
                db, limit=batch_size, cursor=cursor
            )
            if last_cursor is None:
                exhausted = True
                break
            cursor = last_cursor
            if not _save_run_cursor(db, token, now, last_cursor[0], last_cursor[1]):
                db.rollback()
                break
            db.commit()
            created += batch_created
            if created >= max_candidates:
                logger.warning(
                    "maintenance run state backfill reached candidate cap (%s); "
                    "cursor retained for next round",
                    max_candidates,
                )
                break
    return created, exhausted


def _backfill_missing_work_states(
    db: Session,
    *,
    limit: int,
    cursor_id: int | None = None,
    project_id: int | None = None,
    state_factory: Callable[[Session, TrackedWork], None] | None = None,
) -> tuple[int, int | None]:
    """补建「有效但缺 WorkState」作品的 P3 ``version_upgrade`` 状态（keyset by work_id）。

    幂等：作品级状态行有 ``work_id`` 唯一约束，重复维护只推进一次游标；
    只写 pending/stale 状态，不触碰 Event/Daily。

    ``project_id`` 限定单项目扫描（存量引导按项目执行）；``state_factory``
    替换默认的 ``request_work_projection`` 写入路径——存量引导对审计通过的
    项目需要 ``completed_generation=1/stale`` 的初始快照语义，审计未通过
    项目沿用默认 pending 语义。缺失状态扫描 SQL 全库唯一，调用方不另起
    第二套并行查询。
    """
    from app.geo_monitoring.services.work_citation_projection_state import (
        request_work_projection,
    )

    stmt: Select = (
        select(TrackedWork)
        .outerjoin(
            WorkCitationWorkProjectionState,
            WorkCitationWorkProjectionState.work_id == TrackedWork.id,
        )
        .where(
            TrackedWork.is_deleted.is_(False),
            WorkCitationWorkProjectionState.id.is_(None),
        )
        .order_by(TrackedWork.id)
        .limit(limit)
    )
    if cursor_id is not None:
        stmt = stmt.where(TrackedWork.id > cursor_id)
    if project_id is not None:
        stmt = stmt.where(TrackedWork.project_id == project_id)
    works = db.execute(stmt).scalars().all()
    created = 0
    last_id = cursor_id
    for work in works:
        if state_factory is None:
            request_work_projection(
                db, work, reason="version_upgrade", operation="rebuild", priority=3
            )
        else:
            state_factory(db, work)
        created += 1
        last_id = work.id
    if created == 0:
        return 0, None
    return created, last_id


def _run_backfill_work_states(
    session_factory: sessionmaker,
    token: str,
    now: datetime,
    settings,
    *,
    budget: int,
) -> tuple[int, bool]:
    """作品缺失状态补建：keyset ``work_id`` 游标逐批推进。

    返回 ``(created, exhausted)``；token 失效或预算耗尽时停止。
    """
    batch_size = settings.WORK_CITATION_MAINTENANCE_BATCH_SIZE
    created = 0
    exhausted = False
    cursor_id = None
    while created < budget:
        with session_factory() as db:
            if not _ensure_maintenance_lease(db, token, now):
                break
            if cursor_id is None:
                row = _load_control_row(db)
                if row is not None and row.work_cursor_id is not None:
                    cursor_id = int(row.work_cursor_id)
            batch_created, last_cursor = _backfill_missing_work_states(
                db, limit=batch_size, cursor_id=cursor_id
            )
            if last_cursor is None:
                exhausted = True
                break
            cursor_id = last_cursor
            if not _save_work_cursor(db, token, now, last_cursor):
                db.rollback()
                break
            db.commit()
            created += batch_created
            if created >= budget:
                logger.warning(
                    "maintenance work state backfill reached candidate cap (%s); "
                    "cursor retained for next round",
                    settings.WORK_CITATION_MAINTENANCE_MAX_CANDIDATES,
                )
                break
    return created, exhausted


# ---------------------------------------------------------------------------
# 增量对账
# ---------------------------------------------------------------------------


def _maintenance_sample_match(work_id: int, maintenance_date: date, percent: int) -> bool:
    """稳定 1% 抽样判定：抽样种子固定为 ``(work_id, 维护业务日期)``。

    同一作品在同一个维护日结果必然一致；跨维护日不保证一致（无状态轮换）。
    """
    if percent <= 0:
        return False
    digest = hashlib.sha256(
        f"{maintenance_date.isoformat()}:{work_id}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big") % 100 < percent


def _collect_reconcile_candidates(
    db: Session,
    token: str,
    now: datetime,
    settings,
    maintenance_date: date,
    budget: int,
) -> tuple[set[int], list[int], bool] | None:
    """收集对账候选（work_ids, run_ids, truncated）；token 失效返回 None。

    候选仅来自：水位后更新的 completed 状态、48h 内重建的 Daily 桶、以及
    稳定 1% 抽样；不包含运行中/待派发状态（``completed_generation == 0``）。
    """
    if not _ensure_maintenance_lease(db, token, now):
        return None
    row = _load_control_row(db)
    watermark = (
        store_to_utc(row.reconcile_watermark_at)
        if row is not None and row.reconcile_watermark_at is not None
        else None
    )
    watermark_filter = (
        true() if watermark is None else WorkCitationWorkProjectionState.updated_at > watermark
    )
    run_watermark_filter = (
        true() if watermark is None else WorkCitationProjectionState.updated_at > watermark
    )

    work_ids: set[int] = set()
    # (i) 水位后更新、且有成功快照的 completed 作品状态
    state_rows = db.execute(
        select(WorkCitationWorkProjectionState.work_id)
        .where(
            WorkCitationWorkProjectionState.status == _COMPLETED,
            WorkCitationWorkProjectionState.completed_generation > 0,
            watermark_filter,
        )
        .order_by(WorkCitationWorkProjectionState.work_id)
        .limit(budget)
    ).scalars().all()
    work_ids.update(int(w) for w in state_rows)

    # (ii) 最近 48 小时重建的 Daily 桶对应作品
    lookback = now - timedelta(
        hours=settings.WORK_CITATION_RECONCILE_INCREMENTAL_LOOKBACK_HOURS
    )
    daily_rows = db.execute(
        select(WorkCitationDaily.work_id)
        .where(WorkCitationDaily.rebuilt_at > lookback)
        .distinct()
        .order_by(WorkCitationDaily.work_id)
        .limit(budget)
    ).scalars().all()
    work_ids.update(int(w) for w in daily_rows)

    # (iii) 稳定 1% 抽样：按 work_id 升序扫描，命中则入候选（有界扫描）
    percent = settings.WORK_CITATION_RECONCILE_DAILY_SAMPLE_PERCENT
    if percent > 0:
        last_id = 0
        scan_budget = max(budget * 20, 2000)
        scanned = 0
        while scanned < scan_budget and len(work_ids) < budget:
            chunk = list(
                db.execute(
                    select(WorkCitationWorkProjectionState.work_id)
                    .where(
                        WorkCitationWorkProjectionState.status == _COMPLETED,
                        WorkCitationWorkProjectionState.completed_generation > 0,
                        WorkCitationWorkProjectionState.work_id > last_id,
                    )
                    .order_by(WorkCitationWorkProjectionState.work_id)
                    .limit(1000)
                ).scalars().all()
            )
            if not chunk:
                break
            for work_id in chunk:
                last_id = work_id
                scanned += 1
                if _maintenance_sample_match(work_id, maintenance_date, percent):
                    work_ids.add(work_id)
                    if len(work_ids) >= budget:
                        break

    # (iv) 水位后更新的 completed Run 状态
    run_ids = list(
        db.execute(
            select(WorkCitationProjectionState.id)
            .where(
                WorkCitationProjectionState.status == _COMPLETED,
                run_watermark_filter,
            )
            .order_by(WorkCitationProjectionState.id)
            .limit(budget)
        ).scalars().all()
    )

    truncated = len(work_ids) >= budget or len(run_ids) >= budget
    if len(work_ids) + len(run_ids) > budget:
        # 统一截断到预算内（作品优先），保留截断标记：本轮不推进水位
        excess = len(work_ids) + len(run_ids) - budget
        run_ids = run_ids[: max(0, len(run_ids) - excess)]
        truncated = True
    if len(work_ids) > budget:
        work_ids = set(sorted(work_ids)[:budget])
        truncated = True
    return work_ids, run_ids, truncated


def _aware_equal(left, right) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return store_to_utc(left) == store_to_utc(right)


def _day_fully_in_window(
    stat_date: date,
    timezone: str,
    start_utc: datetime | None,
    end_utc: datetime | None,
) -> bool:
    """自然日（项目时区）是否完整落在 [start, end) 内；None 表示该侧无边界。"""
    tz = ZoneInfo(timezone)
    day_start = datetime.combine(stat_date, datetime.min.time(), tzinfo=tz)
    day_end = datetime.combine(
        stat_date + timedelta(days=1), datetime.min.time(), tzinfo=tz
    )
    if start_utc is not None and day_start < start_utc:
        return False
    if end_utc is not None and day_end > end_utc:
        return False
    return True


def _check_reconcile_batch(
    db: Session,
    work_ids: list[int],
    run_ids: list[int],
) -> tuple[int, int]:
    """比较一批候选的总/actual 事件、桶、Prompt 去重与时间。

    返回 ``(compared_works, compared_runs)``；差异只写 P3 ``reconcile`` 请求
    或 Run stale 标记，绝不内联重建 Event/Daily。作品比较范围严格限定在该
    成功快照声明的覆盖区间，避免把全历史事件数与本轮窗口计数混比；旧版本或
    缺覆盖上界的快照直接安排重建，不做错误的“全历史”对账。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
        mark_run_projection_stale,
    )
    from app.geo_monitoring.services.work_citation_projection_state import (
        request_work_projection,
    )

    compared_works = 0
    compared_runs = 0

    if work_ids:
        states = {
            s.work_id: s
            for s in db.execute(
                select(WorkCitationWorkProjectionState).where(
                    WorkCitationWorkProjectionState.work_id.in_(work_ids)
                )
            ).scalars().all()
        }
        works = {
            w.id: w
            for w in db.execute(
                select(TrackedWork).where(TrackedWork.id.in_(work_ids))
            ).scalars().all()
        }
        project_timezones = {
            int(pid): str(tz)
            for pid, tz in db.execute(
                select(MonitorProject.id, MonitorProject.timezone).where(
                    MonitorProject.id.in_(
                        {work.project_id for work in works.values()}
                    )
                )
            ).all()
        }
        eligible_states: dict[int, WorkCitationWorkProjectionState] = {}
        for work_id in work_ids:
            state = states.get(work_id)
            work = works.get(work_id)
            if state is None or work is None or state.completed_generation <= 0:
                continue
            compared_works += 1
            if (
                state.completed_projection_version
                != CURRENT_WORK_CITATION_PROJECTION_VERSION
                or state.coverage_start_at is None
                or state.coverage_through_at is None
            ):
                request_work_projection(
                    db, work, reason="reconcile", operation="rebuild", priority=3
                )
                continue
            eligible_states[work_id] = state

        if eligible_states:
            ids = list(eligible_states)
            event_order = (
                WorkCitationEvent.work_id,
                WorkCitationEvent.stat_date,
                WorkCitationEvent.platform_code,
            )
            event_rows = db.execute(
                select(
                    WorkCitationEvent.work_id,
                    WorkCitationEvent.stat_date,
                    WorkCitationEvent.platform_code,
                    func.count().label("citation_count"),
                    func.sum(WorkCitationEvent.matched_citation_count).label(
                        "matched_citation_count"
                    ),
                    func.sum(WorkCitationEvent.actual_matched_citation_count).label(
                        "actual_matched_citation_count"
                    ),
                    func.sum(
                        case(
                            (
                                WorkCitationEvent.actual_matched_citation_count > 0,
                                1,
                            ),
                            else_=0,
                        )
                    ).label("actual_citation_count"),
                    func.count(
                        func.distinct(WorkCitationEvent.prompt_id)
                    ).label("prompt_count"),
                    func.min(WorkCitationEvent.business_at).label("first_cited_at"),
                    func.max(WorkCitationEvent.business_at).label("last_cited_at"),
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
                .join(
                    WorkCitationWorkProjectionState,
                    WorkCitationWorkProjectionState.work_id
                    == WorkCitationEvent.work_id,
                )
                .where(
                    WorkCitationEvent.work_id.in_(ids),
                    WorkCitationEvent.business_at
                    >= WorkCitationWorkProjectionState.coverage_start_at,
                    WorkCitationEvent.business_at
                    < WorkCitationWorkProjectionState.coverage_through_at,
                )
                .group_by(*event_order)
            ).all()
            daily_rows = db.execute(
                select(WorkCitationDaily).where(
                    WorkCitationDaily.work_id.in_(ids)
                )
            ).scalars().all()

            event_buckets: dict[int, dict[tuple, object]] = {}
            for row in event_rows:
                event_buckets.setdefault(int(row.work_id), {})[
                    (row.stat_date, str(row.platform_code))
                ] = row
            daily_buckets: dict[int, dict[tuple, WorkCitationDaily]] = {}
            for row in daily_rows:
                daily_buckets.setdefault(int(row.work_id), {})[
                    (row.stat_date, str(row.platform_code))
                ] = row

            for work_id, state in eligible_states.items():
                work = works[work_id]
                tz_name = project_timezones.get(work.project_id) or "Asia/Shanghai"
                start_utc = store_to_utc(state.coverage_start_at)
                through_utc = store_to_utc(state.coverage_through_at)
                work_events = event_buckets.get(work_id, {})
                total_events = sum(
                    int(bucket.citation_count) for bucket in work_events.values()
                )
                full_day_events = {
                    key: bucket
                    for key, bucket in work_events.items()
                    if _day_fully_in_window(key[0], tz_name, start_utc, through_utc)
                }
                full_day_daily = {
                    key: bucket
                    for key, bucket in daily_buckets.get(work_id, {}).items()
                    if _day_fully_in_window(key[0], tz_name, start_utc, through_utc)
                }
                mismatch = state.projected_event_count != total_events
                if not mismatch:
                    if set(full_day_events) != set(full_day_daily):
                        mismatch = True
                    else:
                        for key, bucket in full_day_events.items():
                            daily = full_day_daily[key]
                            if (
                                int(daily.citation_count)
                                != int(bucket.citation_count)
                                or int(daily.matched_citation_count)
                                != int(bucket.matched_citation_count or 0)
                                or int(daily.actual_citation_count)
                                != int(bucket.actual_citation_count or 0)
                                or int(daily.actual_matched_citation_count)
                                != int(bucket.actual_matched_citation_count or 0)
                                or int(daily.daily_citing_prompt_count)
                                != int(bucket.prompt_count or 0)
                                or _aware_equal(
                                    daily.first_cited_at, bucket.first_cited_at
                                )
                                is False
                                or _aware_equal(
                                    daily.last_cited_at, bucket.last_cited_at
                                )
                                is False
                                or _aware_equal(
                                    daily.actual_first_cited_at,
                                    bucket.actual_first_cited_at,
                                )
                                is False
                                or _aware_equal(
                                    daily.actual_last_cited_at,
                                    bucket.actual_last_cited_at,
                                )
                                is False
                            ):
                                mismatch = True
                                break
                if mismatch:
                    request_work_projection(
                        db, work, reason="reconcile", operation="rebuild", priority=3
                    )

    if run_ids:
        states = {
            s.run_id: s
            for s in db.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.id.in_(run_ids)
                )
            ).scalars().all()
        }
        actual_counts = {
            row.run_id: row.count
            for row in db.execute(
                select(WorkCitationEvent.run_id, func.count().label("count"))
                .where(WorkCitationEvent.run_id.in_(run_ids))
                .group_by(WorkCitationEvent.run_id)
            ).all()
        }
        for run_state_id in run_ids:
            state = states.get(run_state_id)
            if state is None or state.status != _COMPLETED:
                continue
            compared_runs += 1
            if state.projected_event_count != actual_counts.get(state.run_id, 0):
                mark_run_projection_stale(db, state.run_id)

    return compared_works, compared_runs


def _run_reconcile(
    session_factory: sessionmaker,
    token: str,
    now: datetime,
    settings,
    maintenance_date: date,
    budget: int,
) -> tuple[int, bool]:
    """增量对账入口：候选收集 → 分批比较。

    返回 ``(compared_count, truncated)``；``truncated`` 表示候选超限或 token
    失效，调用方不得推进 ``reconcile_watermark_at``。
    """
    with session_factory() as db:
        candidates = _collect_reconcile_candidates(
            db, token, now, settings, maintenance_date, budget
        )
        if candidates is None:
            return 0, True
        work_ids, run_ids, truncated = candidates

    compared = 0
    batch_size = settings.WORK_CITATION_MAINTENANCE_BATCH_SIZE
    sorted_work_ids = sorted(work_ids)
    for offset in range(0, len(sorted_work_ids), batch_size):
        chunk = sorted_work_ids[offset : offset + batch_size]
        with session_factory() as db:
            if not _ensure_maintenance_lease(db, token, now):
                return compared, True
            work_compared, _run_compared = _check_reconcile_batch(db, chunk, [])
            db.commit()
            compared += work_compared
    for offset in range(0, len(run_ids), batch_size):
        chunk = run_ids[offset : offset + batch_size]
        with session_factory() as db:
            if not _ensure_maintenance_lease(db, token, now):
                return compared, True
            _work_compared, run_compared = _check_reconcile_batch(db, [], chunk)
            db.commit()
            compared += run_compared
    return compared, truncated


# ---------------------------------------------------------------------------
# 维护入口
# ---------------------------------------------------------------------------


def run_work_citation_daily_maintenance(
    session_factory: sessionmaker,
    *,
    planned_fire_time: datetime,
    schedule_timezone: str,
    now: datetime | None = None,
) -> MaintenanceResult:
    """每日 04:00 维护入口（设计 §10.3，Task 10 改造）。

    ``planned_fire_time`` 与 ``schedule_timezone`` 由调度行经 Handler → Actor
    消息显式透传（设计 §13.1）：维护业务日期取计划时刻在调度时区的本地日期，
    维护边界取计划时刻本身（通常为 04:00 本地）；不读取旧
    ``WORK_CITATION_MAINTENANCE_ENABLED/HOUR/MINUTE/TIMEZONE`` 第二门禁，
    已投递维护不再被旧时刻开关静默跳过。时区非法直接抛
    :class:`ValueError`（由执行器按 handler_pre_dispatch_failed 隔离）。

    流程：单实例租约 → 到期 URL 周期复查投递（04:00~06:00 确定性抖动，携带
    显式时区）→ Run/作品缺失状态补建（keyset 游标逐批）→ 增量对账（差异转
    P3 请求或 stale）→ 整轮成功才推进水位并释放租约。任何阶段 token 失效
    立即停止；预算耗尽告警并保留游标/水位，下一轮继续。

    租约不变量（review 1/5 固化）：租约只对入口时刻冻结的 ``now`` 计算，
    最长为「入口时刻 + 2 小时」；旧实例绝不会用活时钟自我延长（否则会挤占
    新实例的 takeover 窗口），它只通过 token 被接管（token 比对 rowcount
    ==1 失败）而停止。异常路径由 ``finally`` 按同一 token 守卫兜底释放
    （释放幂等：成功路径已释放则为 no-op），同窗口重试即可重新获取租约。
    """
    from app.geo_monitoring.services.work_link_checker import (
        dispatch_periodic_link_rechecks,
    )

    if now is None:
        now = now_store()
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if planned_fire_time.tzinfo is None:
        planned_fire_time = planned_fire_time.replace(tzinfo=timezone.utc)

    try:
        tz = ZoneInfo(schedule_timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"invalid maintenance schedule timezone: {schedule_timezone}"
        ) from exc
    maintenance_date = planned_fire_time.astimezone(tz).date()
    maintenance_boundary = planned_fire_time.astimezone(tz)
    boundary_utc = maintenance_boundary.astimezone(timezone.utc)

    settings = _settings()

    with session_factory() as db:
        token = _acquire_maintenance_lease(db, now)
        db.commit()
    if token is None:
        logger.info(
            "work citation daily maintenance skipped: lease held by another instance"
        )
        return MaintenanceResult(0, 0, 0, 0, False, lease_acquired=False)

    round_started = time.monotonic()
    try:
        link_checks = dispatch_periodic_link_rechecks(
            session_factory=session_factory,
            maintenance_date=maintenance_date,
            maintenance_boundary=boundary_utc,
            maintenance_timezone=schedule_timezone,
        )

        budget = settings.WORK_CITATION_MAINTENANCE_MAX_CANDIDATES
        run_created, run_exhausted = _run_backfill_run_states(
            session_factory, token, now, settings
        )
        remaining = max(budget - run_created, 0)
        work_created, work_exhausted = (0, True)
        if remaining > 0:
            work_created, work_exhausted = _run_backfill_work_states(
                session_factory, token, now, settings, budget=remaining
            )
        remaining = max(remaining - work_created, 0)

        reconcile_candidates = 0
        truncated = not (run_exhausted and work_exhausted)
        if remaining > 0:
            reconcile_candidates, reconcile_truncated = _run_reconcile(
                session_factory, token, now, settings, maintenance_date, remaining
            )
            truncated = truncated or reconcile_truncated
        else:
            truncated = True

        # 同名组/规则变化后的自动发布：审计干净且代次稳定才推进。
        matching_published = process_pending_matching_publications(
            session_factory, now=now_utc()
        )

        with session_factory() as db:
            if not truncated and _ensure_maintenance_lease(db, token, now):
                _save_reconcile_watermark(db, token, now)
                log_projection_event(
                    logger,
                    "projection_reconcile_watermark",
                    project_id=0,
                    subject_type="maintenance",
                    duration_ms=_elapsed_ms(round_started),
                )
            _release_maintenance_lease(db, token, now)
            db.commit()

        return MaintenanceResult(
            run_states_created=run_created,
            work_states_created=work_created,
            reconcile_candidates=reconcile_candidates,
            link_checks_dispatched=link_checks,
            cursor_exhausted=run_exhausted and work_exhausted and not truncated,
            maintenance_date=maintenance_date,
            maintenance_boundary=maintenance_boundary,
            lease_acquired=True,
            matching_published_projects=matching_published,
        )
    except Exception:
        logger.exception("work citation daily maintenance failed")
        raise
    finally:
        # 失败兜底（review 1/5）：异常路径同样按 token 守卫释放租约。释放本身
        # 幂等（WHERE token 比对、rowcount==1）：成功路径已释放则为 no-op；
        # 内部吞错并告警，绝不掩盖正在传播的原始异常。
        try:
            with session_factory() as db:
                _release_maintenance_lease(db, token, now)
                db.commit()
        except Exception:
            logger.warning(
                "work citation daily maintenance lease release failed after round",
                exc_info=True,
            )


# ---------------------------------------------------------------------------
# 匹配规则重建审计与后台发布
# ---------------------------------------------------------------------------


def _matching_expected_events_subquery(
    policy: WorkCitationMatchPolicy,
    *,
    start_at,
    end_at,
    actual_only: bool = False,
):
    """范围内按匹配关系计算的期望事件（work_id + observation_id 唯一）。"""
    project_id = policy.project_id
    matches = build_work_citation_matches(
        project_id, policy=policy
    ).cte("matching_audit_expected_matches")
    columns = [
        matches.c.work_id.label("work_id"),
        Observation.id.label("observation_id"),
    ]
    if not actual_only:
        columns.append(
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            )
        )
    columns.append(
        func.count(
            func.distinct(
                case(
                    (
                        ObservationCitation.is_citation.is_(True),
                        ObservationCitation.id,
                    )
                )
            )
        ).label("actual_matched_citation_count")
    )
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
    ]
    run_start = to_store(start_at) if start_at is not None else None
    run_end = to_store(end_at) if end_at is not None else None
    if run_start is not None:
        conditions.append(MonitorRun.completed_at >= run_start)
    if run_end is not None:
        conditions.append(MonitorRun.completed_at < run_end)
    return (
        select(*columns)
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*conditions)
        .group_by(matches.c.work_id, Observation.id)
    )


def _matching_stored_events_subquery(
    project_id: int,
    *,
    start_at,
    end_at,
    actual_only: bool = False,
):
    columns = [
        WorkCitationEvent.work_id.label("work_id"),
        WorkCitationEvent.observation_id.label("observation_id"),
    ]
    if not actual_only:
        columns.append(
            WorkCitationEvent.matched_citation_count.label(
                "matched_citation_count"
            )
        )
    columns.append(
        WorkCitationEvent.actual_matched_citation_count.label(
            "actual_matched_citation_count"
        )
    )
    conditions = [WorkCitationEvent.project_id == project_id]
    if start_at is not None:
        conditions.append(WorkCitationEvent.business_at >= start_at)
    if end_at is not None:
        conditions.append(WorkCitationEvent.business_at < end_at)
    return select(*columns).where(*conditions)


def _count_except_mismatches(db: Session, left, right) -> int:
    missing = left.except_(right).subquery()
    extra = right.except_(left).subquery()
    return int(
        db.scalar(select(func.count()).select_from(missing)) or 0
    ) + int(db.scalar(select(func.count()).select_from(extra)) or 0)


def _audit_matching_daily(
    db: Session,
    project_id: int,
    *,
    start_at,
    end_at,
) -> tuple[int, int, int]:
    """事件聚合 vs 日桶：只比较完整落在范围[内的自然日，返回(桶数, 总差异, actual差异)。"""
    event_conditions = [WorkCitationEvent.project_id == project_id]
    if start_at is not None:
        event_conditions.append(WorkCitationEvent.business_at >= start_at)
    if end_at is not None:
        event_conditions.append(WorkCitationEvent.business_at < end_at)
    actual_event = WorkCitationEvent.actual_matched_citation_count > 0
    event_rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
            func.count(WorkCitationEvent.id).label("citation_count"),
            func.sum(WorkCitationEvent.matched_citation_count).label(
                "matched_citation_count"
            ),
            func.count(func.distinct(WorkCitationEvent.prompt_id)).label(
                "prompt_count"
            ),
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
            func.max(WorkCitationEvent.business_at).label("last_cited_at"),
            func.sum(case((actual_event, 1), else_=0)).label(
                "actual_citation_count"
            ),
            func.sum(WorkCitationEvent.actual_matched_citation_count).label(
                "actual_matched_citation_count"
            ),
            func.count(
                func.distinct(
                    case((actual_event, WorkCitationEvent.prompt_id))
                )
            ).label("actual_prompt_count"),
            func.min(
                case((actual_event, WorkCitationEvent.business_at))
            ).label("actual_first_cited_at"),
            func.max(
                case((actual_event, WorkCitationEvent.business_at))
            ).label("actual_last_cited_at"),
        )
        .where(*event_conditions)
        .group_by(
            WorkCitationEvent.work_id,
            WorkCitationEvent.stat_date,
            WorkCitationEvent.platform_code,
        )
    ).all()
    timezone = db.scalar(
        select(MonitorProject.timezone).where(MonitorProject.id == project_id)
    ) or "Asia/Shanghai"
    daily_rows = db.execute(
        select(WorkCitationDaily).where(
            WorkCitationDaily.project_id == project_id
        )
    ).scalars().all()
    event_buckets = {
        (row.work_id, row.stat_date, str(row.platform_code)): row
        for row in event_rows
    }
    daily_buckets = {
        (row.work_id, row.stat_date, str(row.platform_code)): row
        for row in daily_rows
    }
    mismatch = 0
    actual_mismatch = 0
    compared = 0
    for key, event_row in event_buckets.items():
        if not _day_fully_in_window(key[1], str(timezone), start_at, end_at):
            continue
        compared += 1
        daily = daily_buckets.get(key)
        if daily is None:
            mismatch += 1
            actual_mismatch += 1
            continue
        if (
            int(daily.citation_count) != int(event_row.citation_count or 0)
            or int(daily.matched_citation_count)
            != int(event_row.matched_citation_count or 0)
            or int(daily.daily_citing_prompt_count)
            != int(event_row.prompt_count or 0)
            or _aware_equal(daily.first_cited_at, event_row.first_cited_at)
            is False
            or _aware_equal(daily.last_cited_at, event_row.last_cited_at)
            is False
        ):
            mismatch += 1
        if (
            int(daily.actual_citation_count)
            != int(event_row.actual_citation_count or 0)
            or int(daily.actual_matched_citation_count)
            != int(event_row.actual_matched_citation_count or 0)
            or int(daily.actual_daily_citing_prompt_count)
            != int(event_row.actual_prompt_count or 0)
            or _aware_equal(
                daily.actual_first_cited_at,
                event_row.actual_first_cited_at,
            )
            is False
            or _aware_equal(
                daily.actual_last_cited_at,
                event_row.actual_last_cited_at,
            )
            is False
        ):
            actual_mismatch += 1
    for key in daily_buckets:
        if not _day_fully_in_window(key[1], str(timezone), start_at, end_at):
            continue
        if key not in event_buckets:
            compared += 1
            mismatch += 1
            actual_mismatch += 1
    return compared, mismatch, actual_mismatch


def _matching_remaining_runs(
    db: Session, project_id: int, *, start_at, end_at
) -> int:
    from app.geo_monitoring.services.work_citation_projection import (
        projection_state_is_current,
    )

    conditions = [
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
        MonitorRun.completed_at.is_not(None),
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
    ]
    if start_at is not None:
        conditions.append(MonitorRun.completed_at >= to_store(start_at))
    if end_at is not None:
        conditions.append(MonitorRun.completed_at < to_store(end_at))
    timezone = db.scalar(
        select(MonitorProject.timezone).where(MonitorProject.id == project_id)
    )
    rows = db.execute(
        select(MonitorRun, WorkCitationProjectionState)
        .outerjoin(
            WorkCitationProjectionState,
            WorkCitationProjectionState.run_id == MonitorRun.id,
        )
        .where(*conditions)
    ).all()
    remaining = 0
    for run, state in rows:
        if state is None or state.status != _COMPLETED:
            remaining += 1
            continue
        if not projection_state_is_current(
            state,
            fact_schema_version=run.fact_schema_version,
            fact_integrity_checked_at=run.fact_integrity_checked_at,
            project_timezone=timezone,
        ):
            remaining += 1
    return remaining


def _matching_pending_work_states(db: Session, project_id: int) -> int:
    from app.geo_monitoring.services.work_citation_projection import (
        CURRENT_WORK_CITATION_PROJECTION_VERSION,
    )

    active_subquery = (
        select(TrackedWork.id.label("id"))
        .where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
        )
        .subquery("matching_active_works")
    )
    ready_subquery = (
        select(WorkCitationWorkProjectionState.work_id.label("work_id"))
        .where(
            WorkCitationWorkProjectionState.project_id == project_id,
            WorkCitationWorkProjectionState.status == _COMPLETED,
            WorkCitationWorkProjectionState.completed_generation
            == WorkCitationWorkProjectionState.requested_generation,
            WorkCitationWorkProjectionState.completed_generation > 0,
            WorkCitationWorkProjectionState.completed_projection_version
            == CURRENT_WORK_CITATION_PROJECTION_VERSION,
            WorkCitationWorkProjectionState.coverage_start_at.is_not(None),
            WorkCitationWorkProjectionState.coverage_through_at.is_not(None),
        )
        .subquery("matching_ready_works")
    )
    return int(
        db.scalar(
            select(func.count())
            .select_from(active_subquery)
            .where(
                ~active_subquery.c.id.in_(select(ready_subquery.c.work_id))
            )
        )
        or 0
    )


def audit_matching_rebuild(
    db: Session,
    *,
    policy: WorkCitationMatchPolicy,
    start_at,
    end_at,
) -> dict[str, int]:
    """重建后总/实际、日桶、Run/Work 覆盖与事实代次的只读审计。

    任何事件键、来源数、日桶、Prompt/时间差异，未完成 Run 或未完成作品
    状态都返回非零；审计前后项目来源代次变化单独标记，调用方不得发布。
    """
    project_id = policy.project_id
    start_utc = store_to_utc(start_at) if start_at is not None else None
    end_utc = store_to_utc(end_at) if end_at is not None else None
    source_generation = db.scalar(
        select(WorkCitationProjectProjectionState.source_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    )
    source_generation = int(source_generation or 0)
    expected = _matching_expected_events_subquery(
        policy, start_at=start_utc, end_at=end_utc
    )
    stored = _matching_stored_events_subquery(
        project_id, start_at=start_utc, end_at=end_utc
    )
    expected_actual = _matching_expected_events_subquery(
        policy, start_at=start_utc, end_at=end_utc, actual_only=True
    )
    stored_actual = _matching_stored_events_subquery(
        project_id, start_at=start_utc, end_at=end_utc, actual_only=True
    )
    expected_events = int(
        db.scalar(select(func.count()).select_from(expected.subquery())) or 0
    )
    stored_events = int(
        db.scalar(select(func.count()).select_from(stored.subquery())) or 0
    )
    event_mismatches = _count_except_mismatches(db, expected, stored)
    actual_event_mismatches = _count_except_mismatches(
        db, expected_actual, stored_actual
    )
    _, daily_mismatches, actual_daily_mismatches = _audit_matching_daily(
        db, project_id, start_at=start_utc, end_at=end_utc
    )
    remaining_runs = _matching_remaining_runs(
        db, project_id, start_at=start_utc, end_at=end_utc
    )
    pending_work_states = _matching_pending_work_states(db, project_id)
    final_source_generation = db.scalar(
        select(WorkCitationProjectProjectionState.source_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    )
    generation_changed = int(int(final_source_generation or 0) != source_generation)
    return {
        "expected_events": expected_events,
        "stored_events": stored_events,
        "event_mismatches": event_mismatches,
        "actual_event_mismatches": actual_event_mismatches,
        "daily_mismatches": daily_mismatches,
        "actual_daily_mismatches": actual_daily_mismatches,
        "remaining_runs": remaining_runs,
        "pending_work_states": pending_work_states,
        "source_generation": source_generation,
        "source_generation_changed": generation_changed,
    }


def process_pending_matching_publications(
    session_factory: sessionmaker,
    *,
    now: datetime | None = None,
) -> int:
    """发现未发布匹配代次：审计干净且代次稳定时条件发布。"""
    if now is None:
        now = now_utc()
    with session_factory() as db:
        project_ids = list(
            db.execute(
                select(WorkCitationProjectProjectionState.project_id)
                .where(
                    WorkCitationProjectProjectionState.project_id != 0,
                    WorkCitationProjectProjectionState.matching_published_generation
                    < WorkCitationProjectProjectionState.matching_generation,
                )
                .order_by(WorkCitationProjectProjectionState.project_id)
            ).scalars()
        )
    published = 0
    for project_id in project_ids:
        try:
            with session_factory() as db:
                policy = load_work_citation_match_policy(db, int(project_id))
                if (
                    policy.code != MATCHING_POLICY_XHS_TITLE_V1
                    or policy.code != policy.expected_code
                ):
                    continue
                audit = audit_matching_rebuild(
                    db, policy=policy, start_at=None, end_at=now
                )
                dirty = any(
                    int(audit[key]) > 0
                    for key in (
                        "event_mismatches",
                        "actual_event_mismatches",
                        "daily_mismatches",
                        "actual_daily_mismatches",
                        "remaining_runs",
                        "pending_work_states",
                        "source_generation_changed",
                    )
                )
                if dirty:
                    continue
                from app.geo_monitoring.services.work_citation_projection_state import (
                    publish_work_citation_matching,
                )

                if publish_work_citation_matching(
                    db,
                    policy,
                    expected_source_generation=audit["source_generation"],
                ):
                    db.commit()
                    published += 1
        except Exception:  # noqa: BLE001 - 单项目失败不阻断其他项目
            logger.exception(
                "matching policy publication failed project_id=%s", project_id
            )
    return published
