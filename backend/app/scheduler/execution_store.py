"""统一定时调度执行日志存储层（Task 5）。

实现设计 §9.4/§9.5/§10/§11 的存储原语：幂等键创建与唯一冲突状态机、
``started`` 租约、失败槽位白名单重试、条件终态写（``execution_lease_lost``）、
过期 ``started`` 收敛为 ``dispatch_outcome_unknown`` 以及 ``(finished_at, id)``
复合 keyset 清理。所有写入路径使用原子条件更新，保证多 Scheduler 副本并发下
只有一个副本获得执行权；``dispatch_outcome_unknown`` 永不自动重试。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Mapping

from sqlalchemy import case, delete, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.timezone import as_utc
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.trigger import ScheduleConfigView
from app.scheduler.task_registry import (
    TaskDefinition,
    safe_error_message,
    sanitize_schedule_details,
)

#: 过期恢复与 acquire 收敛共用的事件说明（无外部输入，无需再脱敏）。
UNKNOWN_OUTCOME_MESSAGE = "execution lease expired, dispatch outcome unknown"

#: 执行日志表唯一的幂等键约束名（app/models/schedule.py）。
IDEMPOTENCY_KEY_CONSTRAINT = "uq_geo_schedule_execution_log_idempotency_key"

#: 唯一键冲突重查分支的保险上限：连续冲突行不可见时放弃，绝不无限 spin。
MAX_IDEMPOTENCY_CONFLICT_RETRIES = 3

#: 业务结果证据状态（观测层统一判定的原始输入，不是调度日志 status）。
BUSINESS_STATUSES = frozenset(
    {"pending", "completed", "failed", "partial_success", "dispatched", "skipped"}
)
BUSINESS_TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "partial_success", "skipped"}
)


def is_idempotency_key_conflict(exc: IntegrityError) -> bool:
    """仅幂等键唯一约束冲突进入“重查既有日志”分支。

    PostgreSQL（psycopg2）通过 ``orig.diag.constraint_name`` 取得结构化约束名；
    无 ``diag`` 的驱动按 ``violates unique constraint`` 消息回退解析。SQLite
    没有结构化 diag，按 ``UNIQUE constraint failed: <table>.idempotency_key``
    消息识别。其余约束（典型为 FK 违反）一律返回 False，由调用方原样抛出，
    避免把 FK 冲突误当幂等冲突而走 rollback→重查→continue 的无界循环。
    """
    orig = exc.orig
    if orig is None:
        return False
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name:
        return constraint_name == IDEMPOTENCY_KEY_CONSTRAINT
    message = str(orig)
    if "UNIQUE constraint failed" in message:
        # SQLite：本表唯一约束只有幂等键一列
        return "idempotency_key" in message
    if "violates unique constraint" in message:
        # 无 diag 的 PostgreSQL 驱动（如 asyncpg）消息回退
        return IDEMPOTENCY_KEY_CONSTRAINT in message
    return False


@dataclass(frozen=True, slots=True)
class AcquireExecutionResult:
    """一次 acquire_execution 的固定结果字段。"""

    acquired: bool
    execution_log_id: int
    attempt_count: int
    existing_status: str | None
    reason: str


def idempotency_key(schedule_id: int, planned: datetime) -> str:
    # 设计 §10 第 3 步：schedule:{schedule_id}:{planned_fire_time_utc_iso}；
    # 公共化供 Executor 直接复用（invalid_schedule_config 直写日志同键去重）
    return f"schedule:{schedule_id}:{as_utc(planned).isoformat()}"


def acquire_execution(
    db: Session,
    schedule: GeoSchedule,
    *,
    planned: datetime,
    definition: TaskDefinition,
    now: datetime,
    lease_seconds: int,
) -> AcquireExecutionResult:
    """在短事务内创建或复用当前计划槽位的执行日志并取得租约。

    - 新日志快照 schedule 的 ``code/task_class/task_type/trigger_type/scope_*``，
      ``lease_expires_at = now + lease_seconds``、``attempt_count = 1``；
    - 唯一键冲突后重新查询既有日志并按 §10 状态机分支；
    - 写路径（创建/重试/过期收敛）内部提交（§10 第 7 步“提交短事务”），
      只读去重路径不产生写事务；
    - 过期 ``started`` 只原子收敛为 ``failed(dispatch_outcome_unknown)``，
      不重放 Handler、不递增 ``attempt_count``。
    """
    planned_utc = as_utc(planned)
    now_utc = as_utc(now)
    key = idempotency_key(schedule.id, planned_utc)
    view = ScheduleConfigView.from_model(schedule)

    conflict_retries = 0
    while True:
        log = GeoScheduleExecutionLog(
            schedule_id=schedule.id,
            planned_fire_time=planned_utc,
            actual_fire_time=now_utc,
            status="started",
            idempotency_key=key,
            attempt_count=1,
            business_status="pending",
            lease_expires_at=now_utc + timedelta(seconds=lease_seconds),
            schedule_code=view.code,
            task_class=view.task_class,
            task_type=view.task_type,
            trigger_type=view.trigger_type,
            scope_type=view.scope_type,
            scope_id=view.scope_id,
        )
        db.add(log)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            # rollback 后失败的插入实例仍可能残留在 session 的 new 集合中；
            # 后续 ORM UPDATE / commit 的隐式 flush 会重放该 INSERT 并再次触发
            # 唯一键冲突（fix round 1 回归发现）。显式移除，防止脏重放。
            if log in db.new:
                db.expunge(log)
            if not is_idempotency_key_conflict(exc):
                # 非幂等键约束冲突（典型为 FK 违反：调度行在调用方 re-read
                # 之后被并发硬删除）：不进入重查分支，原样抛出由调用方处理
                raise
            # 唯一键冲突：本槽位已有执行日志，回滚本次插入后按状态机分支
            conflict_retries += 1
            if conflict_retries > MAX_IDEMPOTENCY_CONFLICT_RETRIES:
                raise RuntimeError(
                    "idempotency key conflict row disappeared repeatedly"
                ) from exc
            existing = db.scalar(
                select(GeoScheduleExecutionLog).where(
                    GeoScheduleExecutionLog.idempotency_key == key
                )
            )
            if existing is None:
                # 冲突行恰被并发清理删除：重新尝试创建
                continue
            return _branch_on_existing(
                db, existing, definition, now_utc, lease_seconds
            )
        db.commit()
        return AcquireExecutionResult(
            acquired=True,
            execution_log_id=log.id,
            attempt_count=1,
            existing_status=None,
            reason="created",
        )


def _branch_on_existing(
    db: Session,
    existing: GeoScheduleExecutionLog,
    definition: TaskDefinition,
    now: datetime,
    lease_seconds: int,
) -> AcquireExecutionResult:
    """按 §10 第 6 步对唯一冲突后的既有日志分支。"""
    lease_active = (
        existing.lease_expires_at is not None
        # SQLite 测试库读取不保留 tzinfo，统一归一化后再比较（app.core.timezone）
        and as_utc(existing.lease_expires_at) > now
    )
    if existing.status == "started":
        if lease_active:
            return _not_acquired(existing, "lease_active")
        # 租约过期 / 无租约：原子收敛为 unknown 并退出，不重放、不递增尝试次数。
        # 收敛条件覆盖 NULL 租约行（fix round 2 / P1）：Release A 遗留写入
        # 路径产生的 started + lease NULL 行，幂等键同格式；无租约即无活跃
        # Release B 执行，由 acquire 兜底收敛不会误伤新租约（Release B 创建
        # 路径恒写入非 NULL 租约）。
        # UPDATE 携带租约条件：若并发副本恰好把该行转回 started 并取得
        # 新租约，本更新命中 0 行，不会误收敛新租约（fix round 1 / Minor-2）。
        # synchronize_session=False：跳过 evaluate 策略在 Python 内对
        # identity map 的逐对象求值（从 DB 读回的行在 SQLite 测试库为 naive
        # datetime，与 aware 参数比较会 TypeError）；显式 expire 现有实例
        # 保证后续读取能拿到收敛后的状态（fix round 1 回归发现）。
        result = db.execute(
            update(GeoScheduleExecutionLog)
            .where(
                GeoScheduleExecutionLog.id == existing.id,
                GeoScheduleExecutionLog.status == "started",
                or_(
                    GeoScheduleExecutionLog.lease_expires_at.is_(None),
                    GeoScheduleExecutionLog.lease_expires_at <= now,
                ),
            )
            .values(
                status="failed",
                error_code="dispatch_outcome_unknown",
                error_message=safe_error_message(UNKNOWN_OUTCOME_MESSAGE),
                finished_at=now,
                business_status="failed",
                business_finished_at=now,
                business_error_code="dispatch_outcome_unknown",
            )
            .execution_options(synchronize_session=False)
        )
        db.expire(existing)
        db.commit()
        if result.rowcount == 0:
            # 并发方先于本更新推进了该行（终态写入 / 其他收敛者 / 转回 started
            # 并取得新租约）：按刷新后的实际状态归类原因，避免把未收敛误报为
            # lease_expired（fix round 2 / P2 观察）。此刻仍为 started 必然持有
            # 非 NULL 新租约（NULL 行会被上方条件命中）。
            if existing.status == "started":
                return _not_acquired(existing, "lease_active")
            if (
                existing.status == "failed"
                and existing.error_code == "dispatch_outcome_unknown"
            ):
                return _not_acquired(existing, "outcome_unknown")
            return _not_acquired(existing, "already_terminal")
        return _not_acquired(existing, "lease_expired")

    if existing.status == "failed":
        if existing.error_code == "dispatch_outcome_unknown":
            # 结果不确定，保持终态，永不自动重试
            return _not_acquired(existing, "outcome_unknown")
        if _retry_allowed(definition, existing, now):
            return _transition_to_started(db, existing, definition, now, lease_seconds)
        return _not_acquired(existing, "already_terminal")

    # success / skipped：终态去重；唯一例外是 monitor_run 已关联的
    # MonitorRun 后续进入终态 failed 且仍在重试窗口内（§10 第 6 步）
    if _monitor_run_failed_exception(db, definition, existing, now):
        return _transition_to_started(db, existing, definition, now, lease_seconds)
    return _not_acquired(existing, "already_terminal")


def _retry_allowed(
    definition: TaskDefinition, existing: GeoScheduleExecutionLog, now: datetime
) -> bool:
    """重试条件：定义开启、错误属于白名单、仍在窗口内（§10 第 4 步）。"""
    if not definition.retry_failed_slot:
        return False
    if existing.error_code not in definition.retryable_error_codes:
        return False
    return _retry_window_open(definition, existing, now)


def _monitor_run_failed_exception(
    db: Session,
    definition: TaskDefinition,
    existing: GeoScheduleExecutionLog,
    now: datetime,
) -> bool:
    """终态 success/skipped 的唯一重试例外：monitor_run 的 Run 已终态 failed。"""
    if not definition.retry_failed_slot:
        return False
    if definition.task_type != "monitor_run":
        return False
    if existing.subject_type != "monitor_run" or existing.subject_id is None:
        return False
    if not _retry_window_open(definition, existing, now):
        return False
    return _monitor_run_is_terminal_failed(db, existing.subject_id)


def _retry_window_open(
    definition: TaskDefinition, existing: GeoScheduleExecutionLog, now: datetime
) -> bool:
    if definition.failed_slot_retry_window_seconds is None:
        return False
    return now <= as_utc(existing.planned_fire_time) + timedelta(
        seconds=definition.failed_slot_retry_window_seconds
    )


def _monitor_run_is_terminal_failed(db: Session, subject_id: str) -> bool:
    # 领域类型白名单之外不建外键：subject_id 为多态字符串 ID（设计 §6.5）
    from app.geo_monitoring.models import MonitorRun

    try:
        run_id = int(subject_id)
    except (TypeError, ValueError):
        return False
    run = db.get(MonitorRun, run_id)
    return run is not None and run.status == "failed"


def _transition_to_started(
    db: Session,
    existing: GeoScheduleExecutionLog,
    definition: TaskDefinition,
    now: datetime,
    lease_seconds: int,
) -> AcquireExecutionResult:
    """原子把既有终态转回 started 并递增 attempt_count（§10 第 6 步）。

    条件同时校验 status 与 attempt_count：并发副本中只有一方成功；
    未命中时按当前状态重新判定，避免两个副本都认为自己取得租约。
    """
    next_attempt = existing.attempt_count + 1
    result = db.execute(
        update(GeoScheduleExecutionLog)
        .where(
            GeoScheduleExecutionLog.id == existing.id,
            GeoScheduleExecutionLog.status == existing.status,
            GeoScheduleExecutionLog.attempt_count == existing.attempt_count,
        )
        .values(
            status="started",
            attempt_count=next_attempt,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            finished_at=None,
            error_code=None,
            error_message=None,
            skip_reason=None,
            business_status="pending",
            business_finished_at=None,
            business_expected_count=None,
            business_error_code=None,
            business_detail=None,
        )
    )
    if result.rowcount == 0:
        # 另一副本已完成转回：先过期 identity map 中的旧值再读取当前状态，
        # 避免 Session.get 直接命中未同步的缓存实例造成递归误判
        db.expire(existing)
        current = db.get(GeoScheduleExecutionLog, existing.id)
        if current is None:  # 行被并发删除（防御性）
            return AcquireExecutionResult(
                acquired=False,
                execution_log_id=existing.id,
                attempt_count=next_attempt,
                existing_status=existing.status,
                reason="lease_lost",
            )
        return _branch_on_existing(db, current, definition, now, lease_seconds)
    db.commit()
    return AcquireExecutionResult(
        acquired=True,
        execution_log_id=existing.id,
        attempt_count=next_attempt,
        existing_status=existing.status,
        reason="retried",
    )


def _not_acquired(
    existing: GeoScheduleExecutionLog, reason: str
) -> AcquireExecutionResult:
    return AcquireExecutionResult(
        acquired=False,
        execution_log_id=existing.id,
        attempt_count=existing.attempt_count,
        existing_status=existing.status,
        reason=reason,
    )


def finish_execution(
    db: Session,
    execution_log_id: int,
    *,
    owned_attempt: int,
    status: str,
    now: datetime,
    skip_reason: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    details: Mapping[str, object] | None = None,
) -> bool:
    """Executor 的条件终态写（§9.5）：仅当仍是 started 且尝试次数归自己所有。

    影响行数为 0 返回 False，调用方记录 ``execution_lease_lost`` 指标；
    该 UPDATE 不包含 ``subject_type/subject_id``，不覆盖 Actor 回填列。
    """
    result = db.execute(
        update(GeoScheduleExecutionLog)
        .where(
            GeoScheduleExecutionLog.id == execution_log_id,
            GeoScheduleExecutionLog.status == "started",
            GeoScheduleExecutionLog.attempt_count == owned_attempt,
        )
        .values(
            status=status,
            finished_at=as_utc(now),
            skip_reason=skip_reason,
            error_code=error_code,
            error_message=(
                safe_error_message(error_message) if error_message else None
            ),
            details_json=(
                sanitize_schedule_details(details) if details is not None else {}
            ),
        )
    )
    return result.rowcount > 0


def backfill_subject(
    db: Session,
    execution_log_id: int,
    *,
    subject_type: str | None = None,
    subject_id: str | None = None,
    blocking_subject_type: str | None = None,
    blocking_subject_id: str | None = None,
) -> bool:
    """Actor/Handler 的 subject 回填：只更新给定的 ``subject_*`` 列。

    不包含状态、结束时间或错误列，与 ``finish_execution`` 两种提交顺序
    均不相互覆盖。``None`` 表示不改写该列（执行器写终态时只携带自己的
    blocking_* 列，绝不能把 Actor 已回填的 ``subject_type/subject_id``
    抹成 NULL——设计 §8/§15 按列分权）。
    """
    values: dict[str, str] = {}
    if subject_type is not None:
        values["subject_type"] = subject_type
    if subject_id is not None:
        values["subject_id"] = subject_id
    if blocking_subject_type is not None:
        values["blocking_subject_type"] = blocking_subject_type
    if blocking_subject_id is not None:
        values["blocking_subject_id"] = blocking_subject_id
    if not values:
        return False
    result = db.execute(
        update(GeoScheduleExecutionLog)
        .where(GeoScheduleExecutionLog.id == execution_log_id)
        .values(**values)
    )
    return result.rowcount > 0


def record_business_outcome(
    db: Session,
    execution_log_id: int,
    *,
    status: str,
    now: datetime,
    expected_count: int | None = None,
    error_code: str | None = None,
    detail: Mapping[str, object] | None = None,
    commit: bool = True,
) -> bool:
    """写入异步业务结果证据；不修改调度日志 status。

    - ``pending``/``dispatched`` 不是终态，不写 ``business_finished_at``；
    - ``completed``/``failed``/``partial_success``/``skipped`` 写完成时间；
    - ``expected_count`` 只表示本次计划批次期望的子业务对象数；
    - 详细计数经既有 details 脱敏/限长，只保留标量，不写异常文本或密钥。

    Actor 可能先于 Executor 终态写完成，因此本函数不校验 ``status`` 列；
    只按执行日志 ID 更新，不影响 subject/blocking 列。
    """
    if status not in BUSINESS_STATUSES:
        raise ValueError(f"invalid business status: {status!r}")
    if expected_count is not None and expected_count < 0:
        raise ValueError("business expected_count must be non-negative")
    values: dict[str, object] = {
        "business_status": status,
        "business_finished_at": (
            as_utc(now) if status in BUSINESS_TERMINAL_STATUSES else None
        ),
        "business_error_code": error_code,
    }
    if expected_count is not None:
        # 幂等重试/重复投递可能看到 0 个新建子业务对象；预期数只能单调
        # 递增，不能把首次批次记录的数量覆盖为 0，否则会把未完成报告误判完成。
        expected_value = int(expected_count)
        values["business_expected_count"] = case(
            (
                GeoScheduleExecutionLog.business_expected_count.is_(None),
                expected_value,
            ),
            (
                GeoScheduleExecutionLog.business_expected_count < expected_value,
                expected_value,
            ),
            else_=GeoScheduleExecutionLog.business_expected_count,
        )
    if detail is not None:
        values["business_detail"] = sanitize_schedule_details(detail)
    result = db.execute(
        update(GeoScheduleExecutionLog)
        .where(GeoScheduleExecutionLog.id == execution_log_id)
        .values(**values)
    )
    if commit:
        db.commit()
    return result.rowcount > 0


def recover_stale_schedule_executions(
    db: Session, *, now: datetime, batch_size: int
) -> int:
    """过期执行恢复（§9.4）：只收敛状态，不重放 Handler。

    分批选择 ``status='started'`` 且无活跃租约（``lease_expires_at IS NULL``
    或 ``<= now``）的行并条件更新为 ``failed(dispatch_outcome_unknown)``；
    保持原 ``attempt_count``，不创建新执行记录、不投递 Actor。

    NULL 租约行来自 Release A 遗留写入路径产生的 started 行（幂等键同格式，
    fix round 2 / P1）：无租约即无活跃 Release B 执行（Release B 创建路径
    恒写入非 NULL 租约），recover 兜底收敛不会误伤
    新租约，也保证不依赖 acquire 触发的槽位也能清掉遗留 started 行。
    并发副本的重复 UPDATE 因 status 已变而命中 0 行。
    调用方负责提交事务。
    """
    now_utc = as_utc(now)
    total = 0
    while True:
        ids = list(
            db.scalars(
                select(GeoScheduleExecutionLog.id)
                .where(
                    GeoScheduleExecutionLog.status == "started",
                    or_(
                        GeoScheduleExecutionLog.lease_expires_at.is_(None),
                        GeoScheduleExecutionLog.lease_expires_at <= now_utc,
                    ),
                )
                .limit(batch_size)
            )
        )
        if not ids:
            return total
        updated = db.execute(
            update(GeoScheduleExecutionLog)
            .where(
                GeoScheduleExecutionLog.id.in_(ids),
                GeoScheduleExecutionLog.status == "started",
                # 携带租约条件：SELECT 与 UPDATE 之间若该行被并发转回
                # started（新租约 attempt+1），本次收敛命中 0 行（fix round 1
                # / Minor-2），不会把新租约误收敛为 unknown；NULL 租约恒为
                # 遗留行，可安全覆盖（同上）
                or_(
                    GeoScheduleExecutionLog.lease_expires_at.is_(None),
                    GeoScheduleExecutionLog.lease_expires_at <= now_utc,
                ),
            )
            .values(
                status="failed",
                error_code="dispatch_outcome_unknown",
                error_message=safe_error_message(UNKNOWN_OUTCOME_MESSAGE),
                finished_at=now_utc,
                business_status="failed",
                business_finished_at=now_utc,
                business_error_code="dispatch_outcome_unknown",
            )
            # synchronize_session=False：避免 evaluate 策略在 identity map 含
            # DB 加载实例时做 naive/aware datetime 比较（SQLite 测试库
            # TypeError，fix round 2 / P2）；expire_all 保证同 session 后续
            # 读取能拿到收敛后的状态
            .execution_options(synchronize_session=False)
        ).rowcount
        total += updated
        db.expire_all()


def purge_finished_schedule_execution_logs(
    db: Session, *, cutoff: datetime, batch_size: int
) -> int:
    """按 ``(finished_at, id)`` 复合 keyset 分批物理删除终态日志（§6.5）。

    谓词严格为 ``status IN ('success','skipped','failed') AND finished_at < cutoff``，
    不使用 ``status != 'started'``；每批选 ID、物理删除后提交并推进 cursor，
    绝不删除 ``started`` 行。
    """
    cutoff_utc = as_utc(cutoff)
    total = 0
    last_finished_at: datetime | None = None
    last_id: int | None = None
    while True:
        stmt = (
            select(GeoScheduleExecutionLog.id, GeoScheduleExecutionLog.finished_at)
            .where(
                GeoScheduleExecutionLog.status.in_(("success", "skipped", "failed")),
                GeoScheduleExecutionLog.finished_at < cutoff_utc,
            )
            .order_by(
                GeoScheduleExecutionLog.finished_at, GeoScheduleExecutionLog.id
            )
            .limit(batch_size)
        )
        if last_finished_at is not None:
            stmt = stmt.where(
                tuple_(
                    GeoScheduleExecutionLog.finished_at,
                    GeoScheduleExecutionLog.id,
                )
                > (last_finished_at, last_id)
            )
        rows = db.execute(stmt).all()
        if not rows:
            return total
        deleted = db.execute(
            delete(GeoScheduleExecutionLog).where(
                GeoScheduleExecutionLog.id.in_([row.id for row in rows])
            )
        ).rowcount
        total += deleted
        db.commit()
        last_finished_at, last_id = rows[-1].finished_at, rows[-1].id
