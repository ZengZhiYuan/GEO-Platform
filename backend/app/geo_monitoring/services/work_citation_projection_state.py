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

from collections.abc import Sequence

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    MonitorRun,
    TrackedWork,
    WorkCitationEvent,
    WorkCitationProjectProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.work_citation_matching import (
    MATCHING_POLICY_CODES,
    MATCHING_POLICY_XHS_TITLE_V1,
    WorkCitationMatchPolicy,
    build_xhs_domain_condition,
    load_work_citation_match_policy,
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
    matching_policy_code: str = "url_v1"
    matching_generation: int = 0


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
    window_start_at: datetime | None = None,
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
    preserve_previous_window = window_start_at is not None
    if window_start_at is None:
        window_start_at = requested_at - timedelta(
            days=settings.WORK_CITATION_WORK_BACKFILL_DAYS
        )
    elif window_start_at.tzinfo is None:
        window_start_at = window_start_at.replace(tzinfo=now_utc().tzinfo)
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
        # 同名组重建等显式历史请求不能把已请求但尚未完成的窗口缩短。
        if preserve_previous_window:
            previous_windows = [
                store_to_utc(value)
                for value in (state.window_start_at, state.coverage_start_at)
                if value is not None
            ]
            if previous_windows:
                window_start_at = min(window_start_at, *previous_windows)
        state.operation = operation
        state.request_reason = reason
        state.priority = priority
        state.requested_generation += 1
        # attempt_count 按代计数（设计 §6.2）：新一代请求必须重置，
        # 否则终态失败（耗尽 4 次）的新请求会继承旧计数而立即终态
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
    project_id = int(row[0])
    policy = load_work_citation_match_policy(db, project_id)
    return WorkProjectionClaim(
        work_id=work_id,
        project_id=project_id,
        generation=generation,
        operation=str(row[1]),
        window_start_at=store_to_utc(row[2]),
        requested_at=store_to_utc(row[3]),
        projection_version=int(row[4]),
        dispatch_token=str(row[5]),
        source_generation=_load_project_source_generation(db, project_id),
        matching_policy_code=policy.code,
        matching_generation=policy.generation,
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


# ---------------------------------------------------------------------------
# 项目匹配规则/代次控制（规则切换与同名组变化）
# ---------------------------------------------------------------------------

XhsTitleGroupKey = tuple[int | None, str]


def _ensure_project_state_row(db: Session, project_id: int) -> None:
    """以冲突不覆盖方式确保项目控制行存在（避免并发初始化空行锁失效）。"""
    target = WorkCitationProjectProjectionState
    values = {"project_id": project_id}
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    db.execute(
        dialect_insert(target)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[target.project_id])
    )


def lock_project_matching_state(
    db: Session, project_id: int
) -> WorkCitationProjectProjectionState:
    """确保并锁定项目控制行；调用方事务内先锁控制行，再锁受影响作品。"""
    _ensure_project_state_row(db, project_id)
    return db.execute(
        select(WorkCitationProjectProjectionState)
        .where(WorkCitationProjectProjectionState.project_id == project_id)
        .with_for_update()
    ).scalar_one()


def matching_control_needed(db: Session, project_id: int) -> bool:
    """当前事务是否需要登记标题组变化。

    进程配置期望小红书规则（切换进行中）或数据库已登记该规则时返回 True；
    完全未涉及小红书标题匹配的项目保留原写入行为，不额外加项目锁。
    """
    from app.core.config import get_settings

    expected = get_settings().work_citation_expected_matching_policy_code(project_id)
    if expected != MATCHING_POLICY_XHS_TITLE_V1:
        return False
    row = db.execute(
        select(WorkCitationProjectProjectionState.matching_policy_code).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one_or_none()
    return str(row) == MATCHING_POLICY_XHS_TITLE_V1


def begin_work_citation_matching_change(
    db: Session,
    project_id: int,
    *,
    policy_code: str,
    expected_generation: int,
    force_new_generation: bool = False,
) -> WorkCitationMatchPolicy:
    """登记目标规则/代次（不 commit、不发消息）。

    - 目标规则与当前登记不同：切换规则并增加一代；
    - ``force_new_generation``：同名组成员变化，保留规则并增加一代；
    - 相同目标未发布：恢复原代（重试）；相同目标已发布：幂等不增代。
    """
    if policy_code not in MATCHING_POLICY_CODES:
        raise ValueError(f"invalid matching policy code: {policy_code}")
    row = lock_project_matching_state(db, project_id)
    current_generation = int(row.matching_generation)
    if current_generation != int(expected_generation):
        raise ValueError("matching_generation_changed")
    target_code = str(policy_code)
    if force_new_generation:
        if current_generation == 0 and row.matching_policy_code == target_code:
            row.matching_generation = 1
        else:
            row.matching_generation = current_generation + 1
        row.matching_policy_code = target_code
    elif row.matching_policy_code != target_code:
        row.matching_policy_code = target_code
        row.matching_generation = current_generation + 1
    # 相同目标：未发布恢复原代等待重建完成；已发布保持幂等。
    db.flush()

    from app.core.config import get_settings

    expected_code = get_settings().work_citation_expected_matching_policy_code(
        project_id
    )
    return WorkCitationMatchPolicy(
        project_id=project_id,
        code=target_code,  # type: ignore[arg-type]
        expected_code=expected_code,  # type: ignore[arg-type]
        generation=int(row.matching_generation),
        published_generation=int(row.matching_published_generation),
    )


def publish_work_citation_matching(
    db: Session,
    snapshot: WorkCitationMatchPolicy,
    *,
    expected_source_generation: int,
) -> bool:
    """条件发布匹配代次：目标规则、代次与来源事实代次全部一致才推进。"""
    result = db.execute(
        update(WorkCitationProjectProjectionState)
        .where(
            WorkCitationProjectProjectionState.project_id == snapshot.project_id,
            WorkCitationProjectProjectionState.matching_policy_code
            == snapshot.code,
            WorkCitationProjectProjectionState.matching_generation
            == snapshot.generation,
            WorkCitationProjectProjectionState.matching_published_generation
            < snapshot.generation,
            WorkCitationProjectProjectionState.source_generation
            == expected_source_generation,
        )
        .values(matching_published_generation=snapshot.generation)
        .execution_options(synchronize_session=False)
    )
    db.flush()
    return result.rowcount == 1


def _matching_history_start(
    db: Session,
    project_id: int,
    *,
    work_ids: Sequence[int],
    titles: Sequence[str],
):
    """旧事件/旧任务窗口与候选原始来源的最早业务时间。"""
    candidates: list[datetime] = []
    if work_ids:
        min_event = db.scalar(
            select(func.min(WorkCitationEvent.business_at)).where(
                WorkCitationEvent.project_id == project_id,
                WorkCitationEvent.work_id.in_(tuple(work_ids)),
            )
        )
        if min_event is not None:
            candidates.append(store_to_utc(min_event))
        state_window = db.scalar(
            select(
                func.min(
                    func.coalesce(
                        WorkCitationWorkProjectionState.coverage_start_at,
                        WorkCitationWorkProjectionState.window_start_at,
                    )
                )
            ).where(
                WorkCitationWorkProjectionState.work_id.in_(tuple(work_ids))
            )
        )
        if state_window is not None:
            candidates.append(store_to_utc(state_window))
    if titles:
        min_run = db.scalar(
            select(func.min(MonitorRun.completed_at))
            .select_from(ObservationCitation)
            .join(Observation, Observation.id == ObservationCitation.observation_id)
            .join(MonitorRun, MonitorRun.id == Observation.run_id)
            .where(
                Observation.project_id == project_id,
                Observation.status == "success",
                Observation.is_valid.is_(True),
                Observation.collected_at.is_not(None),
                ObservationCitation.title_match_value.in_(tuple(titles)),
                MonitorRun.is_deleted.is_(False),
                MonitorRun.completed_at.is_not(None),
                MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
                MonitorRun.analysis_status.in_(("completed", "partial_success")),
                MonitorRun.fact_integrity_status == "passed",
            )
        )
        if min_run is not None:
            candidates.append(store_to_utc(min_run))
    return min(candidates) if candidates else None


def _matching_candidate_run_ids(
    db: Session,
    project_id: int,
    *,
    work_ids: Sequence[int],
    titles: Sequence[str],
) -> set[int]:
    """旧事件与原始来源候选 Run 的并集（包含以前没有命中事件的 Run）。"""
    run_ids: set[int] = set()
    if work_ids:
        run_ids.update(
            int(value)
            for value in db.execute(
                select(WorkCitationEvent.run_id)
                .where(
                    WorkCitationEvent.project_id == project_id,
                    WorkCitationEvent.work_id.in_(tuple(work_ids)),
                )
                .distinct()
            ).scalars()
        )
    if titles:
        run_ids.update(
            int(value)
            for value in db.execute(
                select(Observation.run_id)
                .select_from(ObservationCitation)
                .join(
                    Observation,
                    Observation.id == ObservationCitation.observation_id,
                )
                .join(MonitorRun, MonitorRun.id == Observation.run_id)
                .where(
                    Observation.project_id == project_id,
                    Observation.status == "success",
                    Observation.is_valid.is_(True),
                    Observation.collected_at.is_not(None),
                    ObservationCitation.title_match_value.in_(tuple(titles)),
                    MonitorRun.is_deleted.is_(False),
                    MonitorRun.completed_at.is_not(None),
                    MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
                    MonitorRun.analysis_status.in_(
                        ("completed", "partial_success")
                    ),
                    MonitorRun.fact_integrity_status == "passed",
                )
                .distinct()
            ).scalars()
        )
    return run_ids


def request_xhs_title_group_rebuild(
    db: Session,
    *,
    project_id: int,
    group_keys: Sequence[XhsTitleGroupKey],
    expected_generation: int,
) -> int:
    """同名组变化：增代、锁成员、请求作品/Run 重建；不 commit、不发消息。

    候选 Run 取旧事件与原始来源并集；窗口取旧事件、旧任务窗口与候选 Run 的
    最早时间，避免新请求的默认 30 天窗口缩短既有历史范围。
    """
    keys = [(tenant, title) for tenant, title in group_keys if title]
    if not keys:
        return expected_generation
    # 先锁项目控制行，再判断完整成员集合；调用方事务内保持同一锁序。
    lock_project_matching_state(db, project_id)
    titles = sorted({title for _tenant, title in keys})
    tenant_conditions = [
        and_(
            TrackedWork.tenant_id.is_not_distinct_from(tenant),
            TrackedWork.title_match_value == title,
        )
        for tenant, title in keys
    ]
    member_works = list(
        db.execute(
            select(TrackedWork)
            .where(
                TrackedWork.project_id == project_id,
                TrackedWork.is_deleted.is_(False),
                TrackedWork.title_match_value.is_not(None),
                build_xhs_domain_condition(TrackedWork.normalized_domain),
                or_(*tenant_conditions),
            )
            .order_by(TrackedWork.id)
        ).scalars()
    )
    if not member_works:
        return expected_generation

    policy = begin_work_citation_matching_change(
        db,
        project_id,
        policy_code=MATCHING_POLICY_XHS_TITLE_V1,
        expected_generation=expected_generation,
        force_new_generation=True,
    )
    member_ids = [work.id for work in member_works]
    # 受影响的既有作品按 ID 升序锁定；不在锁内做历史查询。
    db.execute(
        select(TrackedWork.id)
        .where(TrackedWork.id.in_(tuple(member_ids)))
        .order_by(TrackedWork.id)
        .with_for_update()
    )
    history_start = _matching_history_start(
        db, project_id, work_ids=member_ids, titles=titles
    )
    run_ids = _matching_candidate_run_ids(
        db, project_id, work_ids=member_ids, titles=titles
    )
    for work in member_works:
        request_work_projection(
            db,
            work,
            reason="matching_changed",
            operation="rebuild",
            priority=2,
            window_start_at=history_start,
        )
    if run_ids:
        from app.geo_monitoring.services.work_citation_projection import (
            mark_run_projection_pending,
        )

        runs = db.execute(
            select(MonitorRun)
            .where(MonitorRun.id.in_(tuple(sorted(run_ids))))
            .order_by(MonitorRun.id)
        ).scalars()
        for run in runs:
            mark_run_projection_pending(db, run)
    return policy.generation
