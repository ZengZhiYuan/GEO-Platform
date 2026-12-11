"""竞争订阅周期报告业务 Handler（Task 9，设计 §8/§4.2）。

global scope 任务只投递既有订阅批次 Actor：按计划触发时刻（而非实际
Handler 开始时间）计算上一个自然周，把确定的 period ISO 传给 Actor；
报告渲染、幂等与 Worker 重试由领域 Actor 自身延续。
"""

from __future__ import annotations

from types import MappingProxyType
from zoneinfo import ZoneInfo

from app.geo_monitoring.reports.period import compute_previous_period
from app.scheduler.dispatch import dispatch_actor_message
from app.scheduler.task_registry import ScheduleExecutionResult, ScheduleTaskContext
from app.worker.actors.report import run_competitive_subscription_batch

#: 周期报告固定业务时区（与 period.PERIODIC_REPORT_TIMEZONE 一致）。
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def handle_competitive_subscription(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """竞争订阅周批次：按计划时刻算上一自然周并投递 Actor（Asia/Shanghai）。"""
    period_start, period_end = compute_previous_period(
        context.payload.report_type, context.planned_fire_time.astimezone(_SHANGHAI)
    )
    dispatch_actor_message(
        run_competitive_subscription_batch,
        context.payload.report_type,
        period_start.astimezone(_SHANGHAI).isoformat(),
        period_end.astimezone(_SHANGHAI).isoformat(),
        context.execution_log_id,
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType({"dispatched": True, "queue": "report"}),
    )
