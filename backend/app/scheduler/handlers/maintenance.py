"""系统维护任务 Handler（Task 10，设计 §4.3/§8/§13.1/§13.2）。

Scheduler 只投递、Worker 执行：六个 system task Handler 只做有限只读预检
（fact_integrity_audit 允许 ``SELECT 1 LIMIT 1`` 候选预检）、Settings 能力
开关判断或显式时区校验（failed_collection_backfill 只校验时区后投递，
schedule_execution_log_purge 直接投递），重活全部落在领域 Actor
（``app.worker.actors.schedule_tasks``）；投递前 Session 必须关闭。

维护时区显式透传（设计 §13.1）：每日维护 Handler 使用自身
``ExecutionContext.schedule_timezone``；投影恢复 Handler 按固定 code
``work_citation.daily_maintenance`` 读取该行的时区（无论 enabled 与否）。
缺行或时区非法一律抛异常，由 Executor 按 ``handler_pre_dispatch_failed``
结束，绝不回退 ``WORK_CITATION_MAINTENANCE_TIMEZONE``。
"""

from __future__ import annotations

from datetime import timedelta, timezone
from types import MappingProxyType

from sqlalchemy import and_, or_, select

from app.core.timezone import now_store, validate_timezone_name
from app.geo_monitoring.models import MonitorRun
from app.models.schedule import GeoSchedule
from app.scheduler.dispatch import dispatch_actor_message
from app.scheduler.task_registry import ScheduleExecutionResult, ScheduleTaskContext
from app.worker.actors.schedule_tasks import (
    run_failed_collection_backfill_scan,
    run_fact_integrity_audit,
    run_llm_failure_log_purge,
    run_schedule_execution_log_purge,
    run_work_citation_daily_maintenance_task,
    run_work_citation_projection_recovery,
)

#: 作品引用每日维护调度行的固定 code（无论 enabled 与否均可读取其时区）。
DAILY_MAINTENANCE_SCHEDULE_CODE = "work_citation.daily_maintenance"

#: 事实巡检候选预检的时间窗：与领域 audit service within_hours=24 对齐。
FACT_AUDIT_LOOKBACK_HOURS = 24


def _get_settings():
    from app.core.config import get_settings

    return get_settings()


def _require_timezone(timezone_name: str | None, *, where: str) -> str:
    """校验并返回显式时区；缺失或非法抛 RuntimeError → handler_pre_dispatch_failed。"""
    if not timezone_name:
        raise RuntimeError(f"maintenance timezone is missing ({where})")
    try:
        return validate_timezone_name(timezone_name)
    except ValueError as exc:
        raise RuntimeError(
            f"maintenance timezone is invalid ({where}): {timezone_name}"
        ) from exc


def _resolve_daily_maintenance_row_timezone(session_factory) -> str:
    """按固定 code 读取 daily maintenance 调度行时区（无论 enabled 与否）。

    缺行或时区缺失/非法抛 RuntimeError，由 Executor 按
    ``handler_pre_dispatch_failed`` 结束；不能回退 Settings（设计 §13.1）。
    """
    with session_factory() as db:
        row = db.execute(
            select(GeoSchedule)
            .where(
                GeoSchedule.code == DAILY_MAINTENANCE_SCHEDULE_CODE,
                GeoSchedule.is_deleted.is_(False),
            )
            .limit(1)
        ).scalar_one_or_none()
    if row is None:
        raise RuntimeError(
            f"schedule row missing for fixed code {DAILY_MAINTENANCE_SCHEDULE_CODE}"
        )
    return _require_timezone(row.timezone, where=DAILY_MAINTENANCE_SCHEDULE_CODE)


def handle_fact_integrity_audit(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """事实完整性巡检：SELECT 1 LIMIT 1 候选预检 + 投递 analysis 队列。

    无候选（近 24h 无已发布 Run）返回 ``skipped(no_candidates)`` 且不投递；
    有候选只投递 ``run_fact_integrity_audit``，复查逻辑全部在 Worker 执行。
    """
    cutoff = now_store() - timedelta(hours=FACT_AUDIT_LOOKBACK_HOURS)
    with session_factory() as db:
        candidate_id = db.execute(
            select(MonitorRun.id)
            .where(
                MonitorRun.is_deleted.is_(False),
                MonitorRun.fact_integrity_status == "passed",
                MonitorRun.fact_schema_version.is_not(None),
                or_(
                    MonitorRun.fact_integrity_checked_at >= cutoff,
                    and_(
                        MonitorRun.fact_integrity_checked_at.is_(None),
                        MonitorRun.completed_at >= cutoff,
                    ),
                    MonitorRun.completed_at >= cutoff,
                ),
            )
            .limit(1)
        ).scalar_one_or_none()
    if candidate_id is None:
        return ScheduleExecutionResult(status="skipped", skip_reason="no_candidates")

    dispatch_actor_message(run_fact_integrity_audit, context.execution_log_id)
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "analysis"}),
    )


def handle_llm_failure_log_purge(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """LLM 失败日志清理：保留期 0 表示禁用 → ``skipped(feature_disabled)``。"""
    if getattr(_get_settings(), "LLM_FAILURE_LOG_RETENTION_DAYS", 0) <= 0:
        return ScheduleExecutionResult(
            status="skipped", skip_reason="feature_disabled"
        )

    dispatch_actor_message(
        run_llm_failure_log_purge, context.execution_log_id
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "maintenance"}),
    )


def handle_schedule_execution_log_purge(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """调度执行日志清理：投递 maintenance 队列 Actor。"""
    dispatch_actor_message(
        run_schedule_execution_log_purge, context.execution_log_id
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "maintenance"}),
    )


def handle_projection_recovery(
    context: ScheduleTaskContext,
    settings=None,
    *,
    session_factory=None,
) -> ScheduleExecutionResult:
    """作品引用投影恢复：投影分支 OR 链接检查分支（设计 §13.2）。

    ``projection_branch = WORK_CITATION_PROJECTION_ENABLED``；
    ``link_check_branch = WORK_CITATION_TRACKING_ENABLED AND
    WORK_TRACKING_LINK_CHECK_ENABLED``。两分支均关 → ``feature_disabled``
    且不投递；任一开启则投递 ``run_work_citation_projection_recovery``，
    时区按固定 code 读取 daily maintenance 调度行（缺行/非法 → 抛异常按
    ``handler_pre_dispatch_failed`` 结束）；测试路径可传入
    ``session_factory=None`` 回退 ``context.schedule_timezone``。
    """
    if settings is None:
        settings = _get_settings()
    projection_branch = bool(getattr(settings, "WORK_CITATION_PROJECTION_ENABLED", False))
    link_check_branch = bool(
        getattr(settings, "WORK_CITATION_TRACKING_ENABLED", False)
        and getattr(settings, "WORK_TRACKING_LINK_CHECK_ENABLED", False)
    )
    if not (projection_branch or link_check_branch):
        return ScheduleExecutionResult(
            status="skipped", skip_reason="feature_disabled"
        )

    if session_factory is not None:
        maintenance_timezone = _resolve_daily_maintenance_row_timezone(session_factory)
    else:
        maintenance_timezone = _require_timezone(
            context.schedule_timezone, where="context.schedule_timezone"
        )
    dispatch_actor_message(
        run_work_citation_projection_recovery,
        maintenance_timezone,
        context.execution_log_id,
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "work_tracking"}),
    )


def handle_work_citation_daily_maintenance(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """作品引用每日 04:00 维护：能力开关门禁 + 计划时刻/时区投递。

    开关只读 Settings 能力开关（投影或链接检查任一能力开启即可投递，调度行
    enabled 是唯一启停事实）；时区取 ``context.schedule_timezone``（即调度行
    时区），缺失/非法 → ``handler_pre_dispatch_failed``。投递
    ``run_work_citation_daily_maintenance_task`` 携带计划时刻（UTC ISO）与
    显式时区；旧 ``WORK_CITATION_MAINTENANCE_ENABLED/HOUR/MINUTE/TIMEZONE``
    不再作为第二门禁（设计 §13.1）。
    """
    settings = _get_settings()
    projection_branch = bool(
        getattr(settings, "WORK_CITATION_PROJECTION_ENABLED", False)
    )
    link_check_branch = bool(
        getattr(settings, "WORK_CITATION_TRACKING_ENABLED", False)
        and getattr(settings, "WORK_TRACKING_LINK_CHECK_ENABLED", False)
    )
    if not (projection_branch or link_check_branch):
        return ScheduleExecutionResult(
            status="skipped", skip_reason="feature_disabled"
        )

    schedule_timezone = _require_timezone(
        context.schedule_timezone, where="context.schedule_timezone"
    )
    dispatch_actor_message(
        run_work_citation_daily_maintenance_task,
        context.planned_fire_time.astimezone(timezone.utc).isoformat(),
        schedule_timezone,
        context.execution_log_id,
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "work_tracking"}),
    )


def handle_failed_collection_backfill(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """失败采集每日补采扫描：只校验显式时区并投递 maintenance 队列。

    不查询 MonitorRun、不读取 Provider 配置、不持有 Session；候选筛选与
    认领规则全部由扫描 Actor 委托领域 Service 执行。时区取
    ``context.schedule_timezone``（即调度行时区），缺失/非法 →
    ``handler_pre_dispatch_failed`` 且不投递；``success`` 仅表示 Broker
    已接受扫描消息，不代表任何 Run 已补采。
    """
    schedule_timezone = _require_timezone(
        context.schedule_timezone, where="context.schedule_timezone"
    )
    dispatch_actor_message(
        run_failed_collection_backfill_scan,
        context.planned_fire_time.astimezone(timezone.utc).isoformat(),
        schedule_timezone,
        context.execution_log_id,
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "maintenance"}),
    )
