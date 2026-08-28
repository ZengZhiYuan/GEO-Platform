"""monitor_run 调度 Handler（Task 8）。

只读预检 + Broker 投递（设计 §8）：项目暂停/非活动、同幂等键非失败 Run、
同项目运行中 Run 均跳过；预检通过才向 collection 队列投递
:data:`run_scheduled_monitor`。MonitorRun 创建与 subject 回填全部在 Worker
侧完成（:func:`execute_dispatched_monitor_run`），本 Handler 不持有任何
MonitorRun 写入。

竞态语义：预检在短 Session 内完成并关闭；skip 时通过返回结果携带
blocking_subject_*，由 Executor 在日志行单点回填（Task 16 已删除
Release A 旧列双写）；投递前 Session 已关闭。
"""

from __future__ import annotations

from datetime import timezone
from types import MappingProxyType

from app.geo_monitoring.services import schedules as schedule_service
from app.scheduler.dispatch import dispatch_actor_message
from app.scheduler.task_registry import ScheduleExecutionResult, ScheduleTaskContext
from app.worker.actors.schedule_tasks import run_scheduled_monitor


def handle_monitor_run(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """monitor_run 只读预检与投递（设计 §8/§10.1）。

    作用域防御：注册表已对 project scope 白名单校验，此处仅兜底非 project
    作用域（未来扩展或脏数据），返回 ``feature_disabled`` 稳定跳过词。
    """
    if context.scope_type != "project" or context.scope_id is None:
        return ScheduleExecutionResult(status="skipped", skip_reason="feature_disabled")

    idempotency_key = schedule_service.build_idempotency_key(
        context.schedule_id, context.planned_fire_time
    )
    # 只读预检在短 Session 内完成并关闭，投递前无持有中的事务
    with session_factory() as db:
        preflight = schedule_service.preflight_scheduled_monitor(
            db, project_id=context.scope_id, idempotency_key=idempotency_key
        )

    if preflight.action == "skip":
        if (
            preflight.skip_reason == "running_run_exists"
            and preflight.blocking_run_id is not None
        ):
            # Task 16：已删除 Release A 旧列双写，blocking 引用只通过返回
            # 结果携带，由 Executor 单点回填 blocking_subject_*
            return ScheduleExecutionResult(
                status="skipped",
                skip_reason="running_run_exists",
                blocking_subject_type="monitor_run",
                blocking_subject_id=str(preflight.blocking_run_id),
            )
        return ScheduleExecutionResult(
            status="skipped", skip_reason=preflight.skip_reason
        )

    dispatch_actor_message(
        run_scheduled_monitor,
        context.schedule_id,
        context.execution_log_id,
        context.planned_fire_time.astimezone(timezone.utc).isoformat(),
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "collection"}),
    )
