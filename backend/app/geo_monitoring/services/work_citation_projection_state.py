"""作品级投影状态服务：请求代际、双租约状态机与项目来源代数。

只维护作品级（``geo_work_citation_work_projection_state``）与项目级控制
（``geo_work_citation_project_projection_state``）两张状态表的代际/租约/重试
事实：不发送 Broker 消息、不执行 Citation/Event/Daily 历史查询，投影事实计算
由 Work Actor（后续任务）在锁外完成后再经 CAS 完成/失败本服务登记。

Run 级投影状态（``geo_work_citation_projection_state``）仍由
``work_citation_projection.py`` 管理，本模块不复刻其认领与扫描逻辑。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    TrackedWork,
    WorkCitationProjectProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
)

logger = logging.getLogger(__name__)

_PENDING = "pending"
_DISPATCHED = "dispatched"
_RUNNING = "running"
_COMPLETED = "completed"
_STALE = "stale"
_FAILED = "failed"

# 设计中定义的稳定错误码全集：error_code 只允许保存这些值。
STABLE_ERROR_CODES = frozenset(
    {
        "projection_lock_timeout",
        "projection_statement_timeout",
        "projection_actor_timeout",
        "projection_dispatch_lease_expired",
        "projection_execution_lease_expired",
        "projection_generation_superseded",
        "projection_source_generation_changed",
        "projection_integrity_not_ready",
        "projection_missing_run_completed_at",
        "projection_run_fanout_exceeded",
        "projection_scope_mismatch",
        "projection_database_error",
        "projection_unknown_error",
    }
)


@dataclass(frozen=True, slots=True)
class WorkProjectionClaim:
    """Actor 认领时冻结的本次投影输入；全部 datetime 为 aware UTC。"""

    work_id: int
    project_id: int
    generation: int
    operation: str
    window_start_at: datetime
    requested_at: datetime
    projection_version: int
    dispatch_token: str
    source_generation: int


def _settings():
    from app.core.config import get_settings

    return get_settings()


def request_work_projection(
    db: Session,
    work: TrackedWork,
    *,
    reason: str,
    operation: str = "rebuild",
    priority: int,
    requested_at: datetime | None = None,
    dispatch_not_before: datetime | None = None,
) -> WorkCitationWorkProjectionState:
    """为作品创建新一代投影/清理请求（与事实变更共用调用方事务）。

    - 有状态行则 ``requested_generation += 1``，无则创建第 1 代；
    - ``requested_at`` 缺省取当前 aware UTC，``window_start_at`` 冻结为
      ``requested_at - WORK_CITATION_WORK_BACKFILL_DAYS``；
    - ``projection_version`` 与 Run 级状态共用同一当前投影版本常量；
    - 清空旧 token/租约/重试时间/错误码，使旧代 Actor 的完成/失败 CAS 必然失效；
    - ``dispatch_not_before``：``new_work`` 缺省为
      ``requested_at + WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS``，其余原因缺省为
      请求时刻（立即可派发）；
    - 存在旧成功快照（``completed_generation > 0``）时进入 ``stale``，
      否则进入 ``pending``。
    """
    settings = _settings()
    if requested_at is None:
        requested_at = now_utc()
    window_start_at = requested_at - timedelta(
        days=settings.WORK_CITATION_WORK_BACKFILL_DAYS
    )
    if dispatch_not_before is None:
        if reason == "new_work":
            dispatch_not_before = requested_at + timedelta(
                seconds=settings.WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS
            )
        else:
            dispatch_not_before = requested_at

    state = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one_or_none()
    if state is None:
        state = WorkCitationWorkProjectionState(
            project_id=work.project_id,
            work_id=work.id,
            operation=operation,
            request_reason=reason,
            priority=priority,
            status=_PENDING,
            requested_generation=1,
            completed_generation=0,
            window_start_at=window_start_at,
            requested_at=requested_at,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            dispatch_not_before=dispatch_not_before,
        )
        db.add(state)
    else:
        state.operation = operation
        state.request_reason = reason
        state.priority = priority
        state.requested_generation += 1
        # attempt_count 按代计数（设计 §6.2）：新一代请求必须重置，
        # 否则终态失败（耗尽 4 次）后的新请求会继承旧计数而立即终态
        state.attempt_count = 0
        state.window_start_at = window_start_at
        state.requested_at = requested_at
        state.projection_version = CURRENT_WORK_CITATION_PROJECTION_VERSION
        state.dispatch_not_before = dispatch_not_before
        state.dispatch_token = None
        state.lease_until = None
        state.next_retry_at = None
        state.error_code = None
        state.status = _STALE if state.completed_generation > 0 else _PENDING
    db.flush()
    return state


def _load_project_source_generation(db: Session, project_id: int) -> int:
    value = db.execute(
        select(WorkCitationProjectProjectionState.source_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one_or_none()
    return int(value) if value is not None else 0


def claim_work_execution(
    db: Session, work_id: int, generation: int, token: str
) -> WorkProjectionClaim | None:
    """Actor 一次性执行认领：``dispatched`` → ``running`` 的原子条件 UPDATE。

    仅在 ``requested_generation = generation``、``dispatch_token = token``、
    ``status = 'dispatched'`` 且交付租约未过期时命中 1 行；成功才递增
    ``attempt_count`` 并把 ``lease_until`` 续为完整执行租约。交付租约过期
    （消息迟到）不消耗执行尝试次数。成功后冻结返回本次投影的输入快照。
    """
    settings = _settings()
    now = now_utc()
    execution_lease = now + timedelta(
        seconds=settings.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS
    )
    row = db.execute(
        update(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.work_id == work_id,
            WorkCitationWorkProjectionState.requested_generation == generation,
            WorkCitationWorkProjectionState.dispatch_token == token,
            WorkCitationWorkProjectionState.status == _DISPATCHED,
            WorkCitationWorkProjectionState.lease_until.is_not(None),
            WorkCitationWorkProjectionState.lease_until > now,
        )
        .values(
            status=_RUNNING,
            lease_until=execution_lease,
            attempt_count=WorkCitationWorkProjectionState.attempt_count + 1,
        )
        .returning(
            WorkCitationWorkProjectionState.project_id,
            WorkCitationWorkProjectionState.operation,
            WorkCitationWorkProjectionState.window_start_at,
            WorkCitationWorkProjectionState.requested_at,
            WorkCitationWorkProjectionState.projection_version,
            WorkCitationWorkProjectionState.dispatch_token,
        )
        .execution_options(synchronize_session=False)
    ).one_or_none()
    if row is None:
        return None
    return WorkProjectionClaim(
        work_id=work_id,
        project_id=int(row[0]),
        generation=generation,
        operation=str(row[1]),
        window_start_at=store_to_utc(row[2]),
        requested_at=store_to_utc(row[3]),
        projection_version=int(row[4]),
        dispatch_token=str(row[5]),
        source_generation=_load_project_source_generation(db, int(row[0])),
    )


def complete_work_projection(
    db: Session,
    work_id: int,
    generation: int,
    token: str,
    *,
    event_count: int,
    coverage_start_at: datetime | None,
    coverage_through_at: datetime | None,
    completed_projection_version: int | None,
    source_generation_snapshot: int,
) -> bool:
    """CAS 完成当前代投影；只有最新一代 + 同 token + running 才可写。

    零事件成功是合法快照：``completed_generation = generation > 0`` 即存在快照，
    与事件行数无关。``coverage_through_at`` 必须来自认领时冻结的扫描上界
    （``claim.requested_at``），不得用任务完成时间冒充。purge 完成时传三个
    ``None``，同步清理覆盖元数据。完成后清空 token/租约/重试时间/错误码。
    """
    now = now_utc()
    result = db.execute(
        update(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.work_id == work_id,
            WorkCitationWorkProjectionState.requested_generation == generation,
            WorkCitationWorkProjectionState.dispatch_token == token,
            WorkCitationWorkProjectionState.status == _RUNNING,
        )
        .values(
            status=_COMPLETED,
            completed_generation=generation,
            completed_at=now,
            processed_at=now,
            projected_event_count=event_count,
            coverage_start_at=coverage_start_at,
            coverage_through_at=coverage_through_at,
            completed_projection_version=completed_projection_version,
            source_generation_snapshot=source_generation_snapshot,
            dispatch_token=None,
            lease_until=None,
            next_retry_at=None,
            error_code=None,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def complete_work_projection_from_backfill(
    db: Session,
    work: TrackedWork,
    *,
    expected_generation: int | None,
    expected_source_generation: int,
    expected_alias_fingerprint: str,
    coverage_start_at: datetime,
    coverage_through_at: datetime,
    event_count: int,
    projection_version: int,
) -> bool:
    """历史回填受控发布：核对代次、来源代数与别名指纹后写成功快照。

    与正常 Actor 完成共用同一状态字段语义，但不消费 dispatch token：
    调用方必须在同一事务内先完成该作品事件/日桶重建与双口径对账。
    存在有效租约、更新请求（代次变化）、删除/purge 或来源/指纹变化时返回
    ``False``，绝不覆盖其他任务或把未验证快照标为完成。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        _load_alias_fingerprint,
    )

    now = now_utc()
    locked_work = db.execute(
        select(TrackedWork)
        .where(
            TrackedWork.id == work.id,
            TrackedWork.project_id == work.project_id,
            TrackedWork.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if locked_work is None:
        return False

    state = db.execute(
        select(WorkCitationWorkProjectionState)
        .where(WorkCitationWorkProjectionState.work_id == work.id)
        .with_for_update()
    ).scalar_one_or_none()

    if state is None:
        if expected_generation is not None:
            # 运行开始时存在状态行，发布时消失：拒绝凭猜测发布。
            return False
    else:
        if expected_generation is None:
            return False
        if state.requested_generation != expected_generation:
            return False
        if state.operation == "purge":
            return False
        if (
            state.status in (_DISPATCHED, _RUNNING)
            and state.lease_until is not None
            and store_to_utc(state.lease_until) > now
        ):
            return False

    source_generation = db.execute(
        select(WorkCitationProjectProjectionState.source_generation)
        .where(WorkCitationProjectProjectionState.project_id == work.project_id)
        .with_for_update()
    ).scalar_one_or_none()
    if int(source_generation or 0) != expected_source_generation:
        return False
    if (
        _load_alias_fingerprint(db, work.project_id, work.id)
        != expected_alias_fingerprint
    ):
        return False

    if state is None:
        state = WorkCitationWorkProjectionState(
            project_id=work.project_id,
            work_id=work.id,
            operation="rebuild",
            request_reason="backfill",
            priority=3,
            status=_COMPLETED,
            requested_generation=1,
            completed_generation=1,
            window_start_at=coverage_start_at,
            requested_at=coverage_through_at,
            projection_version=projection_version,
            dispatch_not_before=None,
            projected_event_count=event_count,
            coverage_start_at=coverage_start_at,
            coverage_through_at=coverage_through_at,
            completed_projection_version=projection_version,
            source_generation_snapshot=expected_source_generation,
            completed_at=now,
            processed_at=now,
        )
        db.add(state)
        db.flush()
        return True

    state.status = _COMPLETED
    state.completed_generation = state.requested_generation
    state.projected_event_count = event_count
    state.coverage_start_at = coverage_start_at
    state.coverage_through_at = coverage_through_at
    state.completed_projection_version = projection_version
    state.source_generation_snapshot = expected_source_generation
    state.completed_at = now
    state.processed_at = now
    state.dispatch_token = None
    state.lease_until = None
    state.next_retry_at = None
    state.error_code = None
    db.flush()
    return True


def _compute_next_retry_at(
    settings, attempt_count: int, now: datetime
) -> datetime | None:
    """按尝试次数取重试延迟；尝试耗尽返回 None（终态失败）。"""
    if attempt_count >= settings.WORK_CITATION_PROJECTION_MAX_ATTEMPTS:
        return None
    delays = settings.parsed_work_citation_projection_retry_delays()
    if not delays:
        return None
    delay_index = min(max(attempt_count, 1) - 1, len(delays) - 1)
    return now + timedelta(seconds=delays[delay_index])


def fail_work_projection(
    db: Session,
    work_id: int,
    generation: int,
    token: str,
    *,
    error_code: str,
) -> bool:
    """CAS 记录本次执行失败；只有最新一代 + 同 token + running 才可写。

    只保存设计中的稳定错误码；``next_retry_at`` 由尝试次数对照
    ``WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS``（30/120/300）计算，
    达到 ``WORK_CITATION_PROJECTION_MAX_ATTEMPTS``（4）后不再安排自动重试。
    """
    if error_code not in STABLE_ERROR_CODES:
        raise ValueError(f"unstable projection error code: {error_code}")
    settings = _settings()
    now = now_utc()
    attempt_count = db.execute(
        update(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.work_id == work_id,
            WorkCitationWorkProjectionState.requested_generation == generation,
            WorkCitationWorkProjectionState.dispatch_token == token,
            WorkCitationWorkProjectionState.status == _RUNNING,
        )
        .values(
            status=_FAILED,
            error_code=error_code,
            processed_at=now,
            lease_until=None,
        )
        .returning(WorkCitationWorkProjectionState.attempt_count)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if attempt_count is None:
        return False
    next_retry_at = _compute_next_retry_at(settings, int(attempt_count), now)
    # 无条件写回：终态失败（尝试耗尽）必须清空旧的 next_retry_at
    db.execute(
        update(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.work_id == work_id,
            WorkCitationWorkProjectionState.requested_generation == generation,
            WorkCitationWorkProjectionState.dispatch_token == token,
            WorkCitationWorkProjectionState.status == _FAILED,
        )
        .values(next_retry_at=next_retry_at)
        .execution_options(synchronize_session=False)
    )
    return True


def bump_project_source_generation(db: Session, project_id: int) -> int:
    """原子递增项目来源代数；与调用方事实状态变更共用同一事务。

    PostgreSQL 使用 ``INSERT ... ON CONFLICT DO UPDATE ... RETURNING``，
    SQLite 测试库使用同语义的 ``on_conflict_do_update`` 分支；不 commit、
    不 rollback，返回值即递增后的代数。
    """
    target = WorkCitationProjectProjectionState
    values = {"project_id": project_id, "source_generation": 1}
    conflict_set = {"source_generation": target.source_generation + 1}
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = (
            pg_insert(target)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[target.project_id],
                set_=conflict_set,
            )
            .returning(target.source_generation)
        )
    else:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        stmt = (
            sqlite_insert(target)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[target.project_id],
                set_=conflict_set,
            )
            .returning(target.source_generation)
        )
    row = db.execute(stmt).scalar_one()
    return int(row)
