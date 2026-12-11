"""表控调度的数据库同步 bootstrap（Task 11，设计 §9/§18）。

``system:sync_geo_schedules`` 是唯一代码注册的周期任务（bootstrap 自身节拍由
Settings/Nacos 的 ``SCHEDULER_POLL_SECONDS`` 控制，表内 Trigger 不覆盖）：

1. 每轮 tick 读取 ``geo_schedule`` 启用且未软删行 → 通用字段只读视图；
2. 差异同步到 APScheduler：Job 不存在才 add；kwargs 指纹不同才重排
   （remove + add，不使用 replace_existing，避免 stopped scheduler 上的
   去重歧义）；指纹相同保持原 Job，不重置 Interval 首次运行时间；
3. ``next_run_at`` 恒由 ``compute_next_run_at(view, now)`` 计算（绝不读
   ``job.next_run_time``，§9.2），与 ``sync_error_*`` 一起“值变化才 UPDATE”
   （§9.3），1,000 行稳定调度零写入；
4. 单行非法（规范化/Trigger/注册表/payload，含带外写入的非法 cron、非法
   时区、非 dict ``task_payload`` 及类型错误）只移除残留 Job 并写
   ``sync_error_*``，不阻塞其他行（§9.1 步骤 8）；配置恢复后清空
   ``sync_error_*``；
5. 收敛过期 ``started`` 执行日志（§9.4，显式 ``db.commit()``），与同步互不
   影响；同步与恢复结果写入 telemetry 计数、快照与仪表（§18）；
6. 十个平台必需调度 code 缺失时逐 code 输出结构化 warning 并设置
   ``schedule_required_platform_missing`` gauge（§12.2）。

数据库不可访问、表不存在或注册表初始化失败属于进程级错误：由 ``main()``
捕获后释放 ID generator 并拒绝启动（§9.2）。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfoNotFoundError

from apscheduler.schedulers.base import BaseScheduler
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.timezone import as_utc, now_utc
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.execution_store import recover_stale_schedule_executions
from app.scheduler.executor import job_id_for
from app.scheduler.observability import ScheduleTelemetry
from app.scheduler.trigger import ScheduleConfigView
from app.scheduler.submitted_run_times import GEO_SCHEDULE_JOB_ID_PREFIX
from app.scheduler.task_registry import (
    InvalidTaskDefinitionUse,
    InvalidTaskPayload,
    TaskRegistry,
    TERMINAL_STATUSES,
    UnknownTaskType,
    safe_error_message,
)
from app.scheduler.trigger import (
    InvalidScheduleConfig,
    build_misfire_options,
    build_schedule_trigger,
    compute_config_fingerprint,
    compute_next_run_at,
)

logger = logging.getLogger(__name__)

#: 十个稳定平台调度 code（Task 12 迁移建立；此处先行定义缺失告警口径，§12.2）。
REQUIRED_PLATFORM_SCHEDULE_CODES = frozenset({
    "optimization_analysis.weekly",
    "skeleton_analysis.daily",
    "competitive_subscription.weekly",
    "skeleton.reconciliation",
    "monitoring.fact_integrity_audit",
    "monitoring.failed_collection_backfill",
    "system.llm_failure_log_purge",
    "system.schedule_execution_log_purge",
    "work_citation.projection_recovery",
    "work_citation.daily_maintenance",
})

#: 非法配置统一错误码（§10.2 error_code 词汇表）。
INVALID_SYNC_ERROR_CODE = "invalid_schedule_config"

#: 过期执行恢复批次大小（§9.4）。
RECOVERY_BATCH_SIZE = 500

#: 同步失败统一从 Registry/Trigger/payload 异常映射到该错误码；单行非法
#: 可被后续修复轮自动清除（``sync_error_*`` 置 NULL 视为恢复）。
#:
#: fix round 1（质量审查 Important-1）追加 ValueError 与 ZoneInfoNotFoundError
#: （KeyError 子类，与 ValueError 无继承重叠，直接并列即可）：API 写路径虽
#: 前置拦截 40050/40051，但直改库、运维脚本等带外写入可绕过，使
#: ``CronTrigger.from_crontab`` 抛 ValueError、``ZoneInfo(view.timezone)`` 抛
#: ZoneInfoNotFoundError、``ScheduleConfigView.from_model`` 对非 dict
#: ``task_payload`` 的 ``dict()`` 转换抛 ValueError。per-row 块内只有配置
#: 驱动的操作（投影 /
#: Trigger 构建 / 注册表校验 / next_run_at 计算），这些异常不可能来自
#: 业务逻辑缺陷，纳入元组后单行非法只移除自身 Job 并写 ``sync_error_*``，
#: 不再中止整轮同步（§9.2 单行非法不影响启动）。
#:
#: fix round 2（scoped re-review P2）追加 TypeError 与 AttributeError：同族
#: 防御。实测 SQLite 方言与 SQLAlchemy 处理器在读写两侧归一化可强制值
#: （``'60'`` → 60、ISO 时间字符串 → datetime），PostgreSQL 类型列在写入期
#: 拒绝畸形值，两库下 per-row 块内暂无真实 TypeError / AttributeError 触发点
#: （不可解析的畸形值在 ORM hydration 期即抛错，属 load 层，不在本边界内）；
#: 并列元组作为防御纵深，保证任何绕过归一化到达块内的畸形值（如非字符串
#: 进入 ``ZoneInfo``、非 datetime 进入 ``as_utc`` 链）只隔离自身行。
_INVALID_CONFIG_EXCEPTIONS = (
    InvalidScheduleConfig,
    UnknownTaskType,
    InvalidTaskPayload,
    InvalidTaskDefinitionUse,
    ValueError,
    ZoneInfoNotFoundError,
    TypeError,
    AttributeError,
)


@dataclass(frozen=True, slots=True)
class SyncSummary:
    """一轮同步的结果计数（§9.1）：``db_updates`` 为值变化才写入的行数。"""

    added: int = 0
    rescheduled: int = 0
    removed: int = 0
    unchanged: int = 0
    invalid: int = 0
    db_updates: int = 0


@dataclass(frozen=True, slots=True)
class BootstrapDependencies:
    """bootstrap 每轮 tick 的共享上下文（含 MINOR-1 的 task_type 映射）。"""

    task_registry: TaskRegistry
    executor_callback: Callable[..., None]
    telemetry: ScheduleTelemetry
    #: schedule_id → task_type，sync 期间重建，供 MAX_INSTANCES 事件归因。
    task_type_by_schedule_id: dict[int, str]


def load_enabled_schedule_rows(db: Session) -> list[GeoSchedule]:
    """只读取 enabled 且未软删行（§9.1 步骤 1）。"""
    return list(
        db.scalars(
            select(GeoSchedule).where(
                GeoSchedule.enabled.is_(True),
                GeoSchedule.is_deleted.is_(False),
            )
        ).all()
    )


def remove_stale_geo_jobs(
    scheduler: BaseScheduler, db: Session, enabled_ids: set[int]
) -> int:
    """只移除 ``geo_schedule:`` 前缀且不在 enabled 集合中的 Job（§9.1 步骤 3）。

    非 ``geo_schedule:`` 前缀 Job（bootstrap、历史系统 Job）一律不动；
    ID 非数字的 ``geo_schedule:`` Job 视为失效一并移除。移除 Job 时把数据库
    对应行（禁用/软删/失效残留）的 ``next_run_at`` 置空（§9.1 步骤 3 文本
    契约：``移除...Job，并将对应 next_run_at 置空``）。禁用行 API 显示
    ``next_run_at`` 置空符合预期（§9.3）；重新启用时 API 写 provisional
    ``next_run_at``、下一轮同步按新 Trigger 重算自愈。值变化才写（§9.3）：
    已为 NULL 的行不重复 UPDATE；硬删除行无行可更新。
    """
    removed = 0
    for job in list(scheduler.get_jobs()):
        if not job.id.startswith(GEO_SCHEDULE_JOB_ID_PREFIX):
            continue
        suffix = job.id.removeprefix(GEO_SCHEDULE_JOB_ID_PREFIX)
        if not suffix.isdigit() or int(suffix) not in enabled_ids:
            scheduler.remove_job(job.id)
            removed += 1
            if suffix.isdigit():
                row = db.get(GeoSchedule, int(suffix))
                if row is not None:
                    _assign_value(row, "next_run_at", None)
    return removed


def _assign_value(row: GeoSchedule, attr: str, value: object) -> bool:
    """值变化才赋值（§9.3）：datetime 统一 ``as_utc`` 规范化后再比较。

    SQLite 下 DateTime 列读出为 naive，比较前必须归一，否则 naive == aware
    恒为 False，导致每轮无条件 UPDATE。
    """
    current = getattr(row, attr)
    if isinstance(current, datetime) or isinstance(value, datetime):
        current = as_utc(current) if current is not None else None
        value = as_utc(value) if value is not None else None
    if current == value:
        return False
    setattr(row, attr, value)
    return True


def _align_sync_state(
    row: GeoSchedule,
    *,
    next_run_at: datetime | None,
    clear_errors: bool,
    error_code: str | None,
    error_message: str | None,
    error_at: datetime | None,
) -> int:
    """差异写 ``next_run_at`` 与 ``sync_error_*``；返回实际变更列数。"""
    changed = 0
    if _assign_value(row, "next_run_at", next_run_at):
        changed += 1
    for attr, value in (
        ("sync_error_code", error_code if not clear_errors else None),
        ("sync_error_message", error_message if not clear_errors else None),
        ("sync_error_at", error_at if not clear_errors else None),
    ):
        if _assign_value(row, attr, value):
            changed += 1
    return changed


def _add_schedule_job(
    scheduler: BaseScheduler,
    executor_callback: Callable[..., None],
    view: ScheduleConfigView,
    fingerprint: str,
    trigger,
) -> None:
    """注册表控 Job：kwargs 只绑定 schedule_id 与 config_fingerprint（§9.1）。"""
    scheduler.add_job(
        executor_callback,
        trigger=trigger,
        kwargs={"schedule_id": view.id, "config_fingerprint": fingerprint},
        id=job_id_for(view.id),
        **build_misfire_options(view.misfire_policy),
    )


def _mark_invalid(
    scheduler: BaseScheduler,
    db: Session,
    row: GeoSchedule,
    exc: Exception,
    now: datetime,
) -> int:
    """单行非法：移除残留 Job，差异写 ``next_run_at=NULL`` 与 ``sync_error_*``。"""
    job_id = job_id_for(row.id)
    if scheduler.get_job(job_id) is not None:
        scheduler.remove_job(job_id)
    message = safe_error_message(f"{type(exc).__name__}: {exc}")
    return _align_sync_state(
        row,
        next_run_at=None,
        clear_errors=False,
        error_code=INVALID_SYNC_ERROR_CODE,
        error_message=message,
        error_at=as_utc(now),
    )


def sync_one_schedule(
    scheduler: BaseScheduler,
    db: Session,
    row: GeoSchedule,
    task_registry: TaskRegistry,
    executor_callback: Callable[..., None],
    now: datetime,
) -> SyncSummary:
    """单行差异同步（§9.1 步骤 4-7）：只读投影 → 校验 → 指纹 → add/reschedule/unchanged。

    投影（``ScheduleConfigView.from_model``）与校验（Trigger 组合、注册表、
    payload）都在 per-row 隔离边界内：坏行（含带外写入的非法 cron / 非法
    时区 /
    非 dict ``task_payload``）只移除自身 Job 并写 ``sync_error_*``，不中止
    整轮同步（fix round 1，§9.2）；成功路径按指纹比较，Job 不存在才 add，
    kwargs 指纹不同才 remove+add，相同保持原 Job（不重置 Interval 首次
    运行时间）。
    """
    try:
        view = ScheduleConfigView.from_model(row)
        trigger = build_schedule_trigger(view)
        task_registry.resolve_and_validate(view)
        next_run_at = compute_next_run_at(view, now)
    except _INVALID_CONFIG_EXCEPTIONS as exc:
        db_updates = _mark_invalid(scheduler, db, row, exc, now)
        return SyncSummary(invalid=1, db_updates=db_updates)

    fingerprint = compute_config_fingerprint(view)
    job_id = job_id_for(view.id)
    existing = scheduler.get_job(job_id)
    if existing is None:
        _add_schedule_job(scheduler, executor_callback, view, fingerprint, trigger)
        added = 1
        rescheduled = 0
        unchanged = 0
    elif existing.kwargs.get("config_fingerprint") != fingerprint:
        scheduler.remove_job(job_id)
        _add_schedule_job(scheduler, executor_callback, view, fingerprint, trigger)
        added = 0
        rescheduled = 1
        unchanged = 0
    else:
        added = 0
        rescheduled = 0
        unchanged = 1

    row = db.get(GeoSchedule, view.id)
    db_updates = 0
    if row is not None:
        # 配置恢复：清空 sync_error_*；next_run_at 权威校正（§9.3）
        db_updates = _align_sync_state(
            row,
            next_run_at=next_run_at,
            clear_errors=True,
            error_code=None,
            error_message=None,
            error_at=None,
        )
    return SyncSummary(
        added=added,
        rescheduled=rescheduled,
        unchanged=unchanged,
        db_updates=db_updates,
    )


def sync_geo_schedules(
    scheduler: BaseScheduler,
    session_factory: sessionmaker,
    *,
    task_registry: TaskRegistry,
    executor_callback: Callable[..., None],
    now: datetime,
    task_type_by_schedule_id: Mapping[int, str] | None = None,
) -> SyncSummary:
    """整库差异同步（§9.1 全流程）。

    ``task_type_by_schedule_id``（可选，MINOR-1）：sync 期间按当前启用行重建
    schedule_id → task_type 映射（``task_type`` 回退语义与规范化视图一致，
    fix round 1 起直接由原始行构建，坏行不再先行 normalize），供
    MAX_INSTANCES 事件 {task_type} 标签归因；``main.py`` 将同一 dict 注入
    事件监听器。
    """
    with session_factory() as db:
        rows = load_enabled_schedule_rows(db)
        if task_type_by_schedule_id is not None:
            task_type_by_schedule_id.clear()
            task_type_by_schedule_id.update(
                {row.id: row.task_type or "monitor_run" for row in rows}
            )
        removed = remove_stale_geo_jobs(scheduler, db, {row.id for row in rows})
        added = rescheduled = unchanged = invalid = db_updates = 0
        for row in rows:
            delta = sync_one_schedule(
                scheduler, db, row, task_registry, executor_callback, now
            )
            added += delta.added
            rescheduled += delta.rescheduled
            unchanged += delta.unchanged
            invalid += delta.invalid
            db_updates += delta.db_updates
        db.commit()
        return SyncSummary(
            added=added,
            rescheduled=rescheduled,
            removed=removed,
            unchanged=unchanged,
            invalid=invalid,
            db_updates=db_updates,
        )


def _refresh_sync_gauges(
    scheduler: BaseScheduler, session_factory: sessionmaker, telemetry: ScheduleTelemetry
) -> None:
    """每轮同步的 gauge 快照（§18）：全部使用聚合 SQL，禁止逐 schedule 查询。

    - ``schedule_enabled_total``：启用且未软删行数；
    - ``schedule_registered_total``：APScheduler 中 ``geo_schedule:`` Job 数；
    - ``schedule_config_error_total``：带 ``sync_error_code`` 的行数；
    - ``schedule_required_platform_missing``：十个平台 code 缺失个数；
    - ``schedule_execution_log_total`` / ``schedule_oldest_terminal_finished_at``：
      执行日志总量与最老终态 finished_at（同一条聚合 SQL）。
    """
    with session_factory() as db:
        enabled_total = db.scalar(
            select(func.count())
            .select_from(GeoSchedule)
            .where(
                GeoSchedule.enabled.is_(True),
                GeoSchedule.is_deleted.is_(False),
            )
        )
        config_error_total = db.scalar(
            select(func.count())
            .select_from(GeoSchedule)
            .where(
                GeoSchedule.sync_error_code.is_not(None),
                GeoSchedule.is_deleted.is_(False),
            )
        )
        present_codes = set(
            db.scalars(
                select(GeoSchedule.code).where(
                    GeoSchedule.code.is_not(None),
                    GeoSchedule.is_deleted.is_(False),
                )
            ).all()
        )
        log_total, oldest_terminal_finished_at = db.execute(
            select(
                func.count(),
                func.min(
                    case(
                        (
                            GeoScheduleExecutionLog.status.in_(TERMINAL_STATUSES),
                            GeoScheduleExecutionLog.finished_at,
                        ),
                        else_=None,
                    )
                ),
            ).select_from(GeoScheduleExecutionLog)
        ).one()

    registered_total = sum(
        1
        for job in scheduler.get_jobs()
        if job.id.startswith(GEO_SCHEDULE_JOB_ID_PREFIX)
    )
    _safe_telemetry(
        telemetry.set_gauge, "schedule_enabled_total", float(enabled_total or 0)
    )
    _safe_telemetry(
        telemetry.set_gauge, "schedule_registered_total", float(registered_total)
    )
    _safe_telemetry(
        telemetry.set_gauge,
        "schedule_config_error_total",
        float(config_error_total or 0),
    )
    _safe_telemetry(
        telemetry.set_gauge, "schedule_execution_log_total", float(log_total or 0)
    )
    # 日志清理后最老终态可能消失：写 0 明确表示“不存在”，避免残留旧时间戳。
    _safe_telemetry(
        telemetry.set_gauge,
        "schedule_oldest_terminal_finished_at",
        (
            as_utc(oldest_terminal_finished_at).timestamp()
            if oldest_terminal_finished_at is not None
            else 0.0
        ),
    )

    missing = REQUIRED_PLATFORM_SCHEDULE_CODES - present_codes
    _safe_telemetry(
        telemetry.set_gauge,
        "schedule_required_platform_missing",
        float(len(missing)),
    )
    for code in sorted(missing):
        logger.warning(
            "schedule_required_platform_missing code=%s", code
        )


def _safe_telemetry(call: Callable[..., object], *args, **kwargs) -> None:
    """指标记录失败不得让调度 tick 失败或改变调度语义。"""
    try:
        call(*args, **kwargs)
    except Exception:  # noqa: BLE001
        logger.exception("schedule telemetry recording failed")


def bootstrap_tick(scheduler, session_factory, dependencies) -> None:
    """bootstrap 每轮 tick（§9）：同步 → 过期恢复 → 计数 → 仪表 → 快照。

    tick 心跳只随真实循环推进递增；异常时记录失败指标后原样抛出，沿用
    APScheduler 既有错误处理，不吞掉调度错误。
    """
    telemetry = dependencies.telemetry
    tick_started = time.perf_counter()
    _safe_telemetry(
        telemetry.set_gauge, "schedule_tick_started_at", now_utc().timestamp()
    )
    try:
        summary = sync_geo_schedules(
            scheduler,
            session_factory,
            task_registry=dependencies.task_registry,
            executor_callback=dependencies.executor_callback,
            now=now_utc(),
            task_type_by_schedule_id=dependencies.task_type_by_schedule_id,
        )
        with session_factory() as db:
            recovered = recover_stale_schedule_executions(
                db, now=now_utc(), batch_size=RECOVERY_BATCH_SIZE
            )
            db.commit()
        _safe_telemetry(telemetry.record_sync, summary)
        _safe_telemetry(
            telemetry.increment,
            "schedule_dispatch_outcome_unknown_recovery_total",
            amount=recovered,
        )
        _refresh_sync_gauges(scheduler, session_factory, telemetry)
    except BaseException:
        _safe_telemetry(telemetry.increment, "schedule_tick_failure_total")
        _safe_telemetry(
            telemetry.set_gauge,
            "schedule_tick_last_failure_at",
            now_utc().timestamp(),
        )
        raise
    else:
        _safe_telemetry(telemetry.increment, "schedule_tick_total")
        _safe_telemetry(
            telemetry.set_gauge,
            "schedule_tick_success_at",
            now_utc().timestamp(),
        )
        _safe_telemetry(
            telemetry.observe,
            "schedule_tick_duration_seconds",
            time.perf_counter() - tick_started,
        )
        logger.info("schedule telemetry snapshot=%s", telemetry.snapshot())


def register_schedule_bootstrap_job(scheduler, session_factory, dependencies, poll_seconds):
    """注册唯一代码固定周期任务 ``system:sync_geo_schedules``（设计 §4.1）。"""
    scheduler.add_job(
        bootstrap_tick,
        trigger="interval",
        seconds=poll_seconds,
        kwargs={
            "scheduler": scheduler,
            "session_factory": session_factory,
            "dependencies": dependencies,
        },
        id="system:sync_geo_schedules",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
