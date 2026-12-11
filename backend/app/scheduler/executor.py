"""统一定时调度任务执行器（Task 6，设计 §10 / §18）。

``execute_schedule`` 实现统一执行流程：

1. 从 :class:`SubmittedRunTimeRegistry` 认领真实计划时刻，无法取得时
   fail closed（不猜测槽位、不执行 Handler，§10 步骤 1）；
2. 重读调度行（硬删除只记进程错误，不创建执行日志，§10 步骤 2）；
3. 配置/注册/验证非法直写 ``failed(invalid_schedule_config)`` 终态日志
   （幂等键去重，§10 步骤 5）；
4. 短事务取得执行租约（§10 步骤 4/6/7）；
5. 租约取得后再做启用/软删、配置代际、Trigger、payload、项目 scope
   预校验并收敛为稳定终态（§10 步骤 4/5）；
6. 事务外调用 Handler，异常按发生阶段映射到唯一稳定 error_code
   （§10 步骤 8/11）；
7. 条件终态写与 ``last_run_at`` 同短事务提交（§9.5/§9.3，承接清单 ③）；
   未命中只记 ``execution_lease_lost`` 进程错误与指标，不覆盖既有终态。

本模块保持领域中立：唯一的领域触点是 ``scope_type='project'`` 时的
MonitorProject 存在性检查（懒加载，与 execution_store 的
``_monitor_run_is_terminal_failed`` 同一先例）。执行器绝不写
``next_run_at``（§9.3：同步器负责权威校正）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.timezone import as_utc, now_utc
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.dispatch import (
    BrokerDispatchOutcomeUnknown,
    BrokerDispatchRejected,
)
from app.scheduler.execution_store import (
    UNKNOWN_OUTCOME_MESSAGE,
    AcquireExecutionResult,
    acquire_execution,
    backfill_subject,
    finish_execution,
    idempotency_key,
    is_idempotency_key_conflict,
)
from app.scheduler.observability import (
    ScheduleTelemetry,
    sanitize_log_message,
)
from app.scheduler.trigger import ScheduleConfigView
from app.scheduler.submitted_run_times import (
    GEO_SCHEDULE_JOB_ID_PREFIX,
    SubmittedRunTimeRegistry,
)
from app.scheduler.task_registry import (
    # 再导出稳定词汇表（无循环依赖：task_registry 不导入 executor），使计划
    # Interfaces 措辞 "executor Produces SKIP_REASONS/ERROR_CODES" 成立；
    # 词汇表单一事实来源仍在 task_registry。
    ERROR_CODES as ERROR_CODES,  # noqa: F401  re-export
    SKIP_REASONS as SKIP_REASONS,  # noqa: F401  re-export
    InvalidTaskDefinitionUse,
    InvalidTaskPayload,
    ScheduleExecutionResult,
    ScheduleTaskContext,
    TaskDefinition,
    TaskRegistry,
    UnknownTaskType,
    safe_error_message,
    validate_telemetry_label,
)
from app.scheduler.trigger import (
    InvalidScheduleConfig,
    build_schedule_trigger,
    compute_config_fingerprint,
)

logger = logging.getLogger(__name__)

#: 计划时刻认领的最长等待（与 submitted_run_times 默认一致）。
CLAIM_WAIT_SECONDS = 2.0


def job_id_for(schedule_id: int) -> str:
    """APScheduler Job ID 约定（设计 §9.1）：``geo_schedule:{schedule_id}``。"""
    return f"{GEO_SCHEDULE_JOB_ID_PREFIX}{schedule_id}"


def execute_schedule(
    schedule_id: int,
    registered_fingerprint: str,
    *,
    session_factory: sessionmaker,
    submitted_run_times: SubmittedRunTimeRegistry,
    task_registry: TaskRegistry,
    lease_seconds: int,
    telemetry: ScheduleTelemetry,
) -> None:
    """执行一次调度触发（设计 §10 步骤 1-11）。失败只影响当前任务。"""
    callback_started_at = now_utc()
    planned = submitted_run_times.claim_latest_valid(
        job_id_for(schedule_id), callback_started_at, wait_seconds=CLAIM_WAIT_SECONDS
    )
    if planned is None:
        # 无法取得真实计划时刻：不猜测槽位、不执行 Handler、不创建日志
        telemetry.increment("scheduled_run_time_unavailable")
        record_process_error(
            "scheduled_run_time_unavailable", schedule_id=schedule_id
        )
        return
    telemetry.observe(
        "schedule_dispatch_delay_seconds",
        max(0.0, (callback_started_at - planned).total_seconds()),
    )
    with session_factory() as db:
        row = db.get(GeoSchedule, schedule_id)
        if row is None:
            # 硬删除：因外键主体不存在而不创建执行日志（§10 步骤 2）
            record_process_error(
                "schedule_not_found_before_fire", schedule_id=schedule_id
            )
            return
        view = ScheduleConfigView.from_model(row)
        try:
            resolved = task_registry.resolve_and_validate(view)
        except (UnknownTaskType, InvalidTaskPayload, InvalidTaskDefinitionUse) as exc:
            # 配置/注册/验证非法：直写 failed(invalid_schedule_config)，不投递
            try:
                log_id = _write_invalid_config_log(
                    db,
                    view=view,
                    planned=planned,
                    now=callback_started_at,
                    error_message=str(exc),
                )
            except IntegrityError:
                # 直写时调度行被并发硬删除（FK 违反），记进程错误
                record_process_error(
                    "schedule_not_found_before_fire", schedule_id=schedule_id
                )
                return
            if log_id is not None:
                _emit_terminal_metric(
                    telemetry,
                    task_type=view.task_type,
                    status="failed",
                    error_code="invalid_schedule_config",
                )
                _log_execution(
                    view=view,
                    planned=planned,
                    execution_log_id=log_id,
                    attempt_count=1,
                    status="failed",
                    error_code="invalid_schedule_config",
                )
                record_process_error(
                    "invalid_schedule_config",
                    schedule_id=view.id,
                    schedule_code=view.code,
                    execution_log_id=log_id,
                    message=str(exc),
                )
            return
        try:
            acquired = acquire_execution(
                db,
                row,
                planned=planned,
                definition=resolved.definition,
                now=callback_started_at,
                lease_seconds=lease_seconds,
            )
        except IntegrityError:
            # 重读与 acquire 之间被并发硬删除（PG 上 FK 保护不可达分支）
            record_process_error(
                "schedule_not_found_before_fire", schedule_id=schedule_id
            )
            return
    if not acquired.acquired:
        return
    run_acquired_execution(
        acquired=acquired,
        view=view,
        definition=resolved.definition,
        registered_fingerprint=registered_fingerprint,
        planned=planned,
        task_registry=task_registry,
        session_factory=session_factory,
        telemetry=telemetry,
    )


def run_acquired_execution(
    *,
    acquired: AcquireExecutionResult,
    view: ScheduleConfigView,
    definition: TaskDefinition,
    registered_fingerprint: str,
    planned: datetime,
    task_registry: TaskRegistry,
    session_factory: sessionmaker,
    telemetry: ScheduleTelemetry,
) -> None:
    """Handler 前预校验 + 事务外 Handler 调用 + 终态写（§10 步骤 4/5/8-11）。"""
    callback_started_at = now_utc()
    # Phase 1：基于本次执行的最新行状态做预校验（Handler 前，只读短会话）
    with session_factory() as db:
        row = db.get(GeoSchedule, view.id)
        if row is None:
            # acquire 与执行之间被并发硬删除（PG 上 FK 不可达，防御性分支）：
            # 收敛为最保守的 dispatch_outcome_unknown，不调用 Handler
            _write_terminal(
                db,
                acquired=acquired,
                view=view,
                status="failed",
                now=callback_started_at,
                error_code="dispatch_outcome_unknown",
                error_message=UNKNOWN_OUTCOME_MESSAGE,
                planned=planned,
                telemetry=telemetry,
            )
            record_process_error(
                "schedule_not_found_before_fire",
                schedule_id=view.id,
                schedule_code=view.code,
                execution_log_id=acquired.execution_log_id,
            )
            return
        current = ScheduleConfigView.from_model(row)
        if not current.enabled or row.is_deleted:
            _write_terminal(
                db,
                acquired=acquired,
                view=current,
                status="skipped",
                now=callback_started_at,
                skip_reason="schedule_disabled_before_fire",
                planned=planned,
                telemetry=telemetry,
            )
            return
        if compute_config_fingerprint(current) != registered_fingerprint:
            # 配置代际变化：不使用旧配置投递，等待同步重排（§10 步骤 4）
            _write_terminal(
                db,
                acquired=acquired,
                view=current,
                status="skipped",
                now=callback_started_at,
                skip_reason="config_changed_before_fire",
                planned=planned,
                telemetry=telemetry,
            )
            return
        try:
            build_schedule_trigger(current)
        except InvalidScheduleConfig as exc:
            _write_terminal(
                db,
                acquired=acquired,
                view=current,
                status="failed",
                now=callback_started_at,
                error_code="invalid_schedule_config",
                error_message=str(exc),
                planned=planned,
                telemetry=telemetry,
            )
            return
        try:
            resolved = task_registry.resolve_and_validate(current)
        except (UnknownTaskType, InvalidTaskPayload, InvalidTaskDefinitionUse) as exc:
            # 重读后注册表拒绝（如任务类型被注销），指纹未覆盖的防御分支
            _write_terminal(
                db,
                acquired=acquired,
                view=current,
                status="failed",
                now=callback_started_at,
                error_code="invalid_schedule_config",
                error_message=str(exc),
                planned=planned,
                telemetry=telemetry,
            )
            return
        if current.scope_type == "project" and _project_scope_missing(
            db, current.scope_id
        ):
            _write_terminal(
                db,
                acquired=acquired,
                view=current,
                status="failed",
                now=callback_started_at,
                error_code="scope_not_found",
                error_message="schedule scope not found",
                planned=planned,
                telemetry=telemetry,
            )
            return
    # Phase 2：事务外调用 Handler（§10 步骤 8）
    context = ScheduleTaskContext(
        schedule_id=view.id,
        execution_log_id=acquired.execution_log_id,
        schedule_code=current.code,
        task_type=definition.task_type,
        scope_type=current.scope_type,
        scope_id=current.scope_id,
        planned_fire_time=planned,
        schedule_timezone=current.timezone,
        payload=resolved.payload,
    )
    try:
        result = definition.execute(context, session_factory=session_factory)
    except BrokerDispatchRejected as exc:
        _converge_failed_after_handler(
            session_factory,
            acquired=acquired,
            view=current,
            planned=planned,
            now=callback_started_at,
            error_code="broker_dispatch_failed",
            error_message=str(exc),
            telemetry=telemetry,
        )
        return
    except BrokerDispatchOutcomeUnknown as exc:
        _converge_failed_after_handler(
            session_factory,
            acquired=acquired,
            view=current,
            planned=planned,
            now=callback_started_at,
            error_code="dispatch_outcome_unknown",
            error_message=str(exc),
            telemetry=telemetry,
        )
        return
    except Exception as exc:  # noqa: BLE001 单 Handler 异常隔离（§10 步骤 11）
        _converge_failed_after_handler(
            session_factory,
            acquired=acquired,
            view=current,
            planned=planned,
            now=callback_started_at,
            error_code="handler_pre_dispatch_failed",
            error_message=str(exc),
            telemetry=telemetry,
        )
        return
    if not isinstance(result, ScheduleExecutionResult):
        _converge_failed_after_handler(
            session_factory,
            acquired=acquired,
            view=current,
            planned=planned,
            now=callback_started_at,
            error_code="handler_pre_dispatch_failed",
            error_message=f"handler returned invalid result: {type(result).__name__}",
            telemetry=telemetry,
        )
        return
    with session_factory() as db:
        _write_terminal(
            db,
            acquired=acquired,
            view=current,
            status=result.status,
            now=callback_started_at,
            skip_reason=result.skip_reason,
            details=result.details,
            update_last_run=True,
            subject_type=result.subject_type,
            subject_id=result.subject_id,
            blocking_subject_type=result.blocking_subject_type,
            blocking_subject_id=result.blocking_subject_id,
            planned=planned,
            telemetry=telemetry,
        )


def _converge_failed_after_handler(
    session_factory: sessionmaker,
    *,
    acquired: AcquireExecutionResult,
    view: ScheduleConfigView,
    planned: datetime,
    now: datetime,
    error_code: str,
    error_message: str,
    telemetry: ScheduleTelemetry,
) -> None:
    """Handler 失败终态写 + 进程级错误日志（§10.2 错误分类）。"""
    with session_factory() as db:
        _write_terminal(
            db,
            acquired=acquired,
            view=view,
            status="failed",
            now=now,
            error_code=error_code,
            error_message=error_message,
            planned=planned,
            telemetry=telemetry,
        )
    record_process_error(
        error_code,
        schedule_id=view.id,
        schedule_code=view.code,
        execution_log_id=acquired.execution_log_id,
        message=error_message,
    )


def _write_terminal(
    db: Session,
    *,
    acquired: AcquireExecutionResult,
    view: ScheduleConfigView,
    status: str,
    now: datetime,
    planned: datetime,
    skip_reason: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    details: Mapping[str, object] | None = None,
    update_last_run: bool = False,
    subject_type: str | None = None,
    subject_id: str | None = None,
    blocking_subject_type: str | None = None,
    blocking_subject_id: str | None = None,
    telemetry: ScheduleTelemetry,
) -> bool:
    """条件终态写（§9.5）：命中才提交并输出指标与结构化日志。

    未命中（租约已由恢复器/并发方收敛）只记录 ``execution_lease_lost``
    进程错误与指标，不提交任何 pending 写入；``last_run_at`` 只在该短
    事务内与终态写一起提交（承接清单 ③），并只用于 Handler 完成的路径。
    """
    if not finish_execution(
        db,
        acquired.execution_log_id,
        owned_attempt=acquired.attempt_count,
        status=status,
        now=now,
        skip_reason=skip_reason,
        error_code=error_code,
        error_message=error_message,
        details=details,
    ):
        try:
            telemetry.increment(
                "execution_lease_lost_total", task_type=view.task_type
            )
        except Exception:  # noqa: BLE001 - 指标失败不得改变终态收敛
            logger.exception("schedule lease-lost metric emission failed")
        record_process_error(
            "execution_lease_lost",
            schedule_id=view.id,
            schedule_code=view.code,
            execution_log_id=acquired.execution_log_id,
        )
        return False
    if (
        subject_type is not None
        or subject_id is not None
        or blocking_subject_type is not None
        or blocking_subject_id is not None
    ):
        backfill_subject(
            db,
            acquired.execution_log_id,
            subject_type=subject_type,
            subject_id=subject_id,
            blocking_subject_type=blocking_subject_type,
            blocking_subject_id=blocking_subject_id,
        )
    if update_last_run:
        db.execute(
            update(GeoSchedule)
            .where(GeoSchedule.id == view.id)
            .values(last_run_at=as_utc(now))
        )
    db.commit()
    _emit_terminal_metric(
        telemetry,
        task_type=view.task_type,
        status=status,
        skip_reason=skip_reason,
        error_code=error_code,
    )
    _log_execution(
        view=view,
        planned=planned,
        execution_log_id=acquired.execution_log_id,
        attempt_count=acquired.attempt_count,
        status=status,
        skip_reason=skip_reason,
        error_code=error_code,
    )
    return True


def _write_invalid_config_log(
    db: Session,
    *,
    view: ScheduleConfigView,
    planned: datetime,
    now: datetime,
    error_message: str,
) -> int | None:
    """配置/注册/验证非法时直接写入 failed(invalid_schedule_config) 日志。

    返回写入日志的 id；唯一键冲突（同槽位另一回调已写）返回 None 去重；
    FK 违反（调度行并发硬删除）原样抛出，由调用方记录进程错误。
    """
    log = GeoScheduleExecutionLog(
        schedule_id=view.id,
        planned_fire_time=as_utc(planned),
        actual_fire_time=as_utc(now),
        status="failed",
        idempotency_key=idempotency_key(view.id, planned),
        attempt_count=1,
        finished_at=as_utc(now),
        error_code="invalid_schedule_config",
        error_message=safe_error_message(error_message),
        business_status="failed",
        business_finished_at=as_utc(now),
        business_error_code="invalid_schedule_config",
        schedule_code=view.code,
        task_class=view.task_class,
        task_type=view.task_type,
        trigger_type=view.trigger_type,
        scope_type=view.scope_type,
        scope_id=view.scope_id,
    )
    db.add(log)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # rollback 后失败的插入实例仍可能残留在 session 的 new 集合中，
        # 后续 flush 会重放该 INSERT；显式移除防止脏重放（与 store 同口径）。
        if log in db.new:
            db.expunge(log)
        if not is_idempotency_key_conflict(exc):
            raise
        return None
    return log.id


def _emit_terminal_metric(
    telemetry: ScheduleTelemetry,
    *,
    task_type: str | None,
    status: str,
    skip_reason: str | None = None,
    error_code: str | None = None,
) -> None:
    """终态指标（§18）：发射前经稳定词汇表校验，避免词汇外值进入观测层。"""
    skip = skip_reason or ""
    error = error_code or ""
    try:
        validate_telemetry_label("status", status)
        validate_telemetry_label("skip_reason", skip)
        validate_telemetry_label("error_code", error)
        telemetry.increment(
            "schedule_execution_total",
            task_type=task_type or "",
            status=status,
            skip_reason=skip,
            error_code=error,
        )
    except Exception:  # noqa: BLE001 - 终态已提交，指标失败不得外溢
        logger.exception("schedule terminal metric emission failed")


def _log_execution(
    *,
    view: ScheduleConfigView,
    planned: datetime,
    execution_log_id: int | None,
    attempt_count: int,
    status: str,
    skip_reason: str | None = None,
    error_code: str | None = None,
) -> None:
    """固定字段结构化执行日志（设计 §18）：缺失写 null，不带 payload/异常栈。"""
    payload = {
        "event": "schedule_execution",
        "schedule_id": view.id,
        "schedule_code": view.code,
        "task_class": view.task_class,
        "task_type": view.task_type,
        "trigger_type": view.trigger_type,
        "planned_fire_time": as_utc(planned).isoformat(),
        "execution_log_id": execution_log_id,
        "attempt_count": attempt_count,
        "status": status,
        "skip_reason": skip_reason,
        "error_code": error_code,
    }
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    logger.info("schedule_execution %s", sanitize_log_message(line))


def record_process_error(
    error_code: str,
    *,
    schedule_id: int | None = None,
    schedule_code: str | None = None,
    execution_log_id: int | None = None,
    message: str | None = None,
) -> None:
    """进程级错误结构化日志：固定字段缺失写 null，消息脱敏限长（§18）。"""
    payload = {
        "event": "schedule_process_error",
        "error_code": error_code,
        "schedule_id": schedule_id,
        "schedule_code": schedule_code,
        "execution_log_id": execution_log_id,
        "message": safe_error_message(message) if message else None,
    }
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    logger.error("schedule_process_error %s", sanitize_log_message(line))


def _project_scope_missing(db: Session, scope_id: int | None) -> bool:
    """项目 scope 不存在或已删除（§10 步骤 5 收敛为 scope_not_found）。

    懒加载 MonitorProject（本模块唯一领域触点，与 execution_store 的
    ``_monitor_run_is_terminal_failed`` 同一先例）；非 project scope 不做
    检查，由各领域 Handler 自检。
    """
    if scope_id is None:
        return True
    from app.geo_monitoring.models import MonitorProject

    project = db.get(MonitorProject, scope_id)
    return project is None or project.is_deleted
