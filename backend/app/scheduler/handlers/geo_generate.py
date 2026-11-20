"""优化分析、骨架分析与调和业务 Handler（Task 9，设计 §8/§4.2）。

三个 global scope 任务只投递既有领域 Actor，不做任何领域预检或批量工作：
批次扫描、幂等与 Worker 重试由领域 Actor 自身延续。队列延续各自领域现有
队列（优化分析与骨架分析均为各自 Actor 的 queue_name；调和 Actor 与周批次
共用 ``skeleton_analysis`` 队列）。
"""

from __future__ import annotations

from types import MappingProxyType

from app.scheduler.dispatch import dispatch_actor_message
from app.scheduler.task_registry import ScheduleExecutionResult, ScheduleTaskContext
from app.worker.actors.optimization_analysis import run_optimization_analysis_batch
from app.worker.actors.skeleton_analysis import (
    reconcile_skeleton_tasks,
    run_skeleton_analysis_batch,
)


def handle_optimization_analysis(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """优化分析周批次：向 ``optimization_analysis`` 队列投递批次 Actor。"""
    dispatch_actor_message(
        run_optimization_analysis_batch, context.execution_log_id
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType(
            {"dispatched": True, "queue": "optimization_analysis"}
        ),
    )


def handle_skeleton_analysis(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """骨架分析周批次：向 ``skeleton_analysis`` 队列投递批次 Actor。"""
    # 传计划触发时刻，避免 Worker 排队跨午夜后丢失“周日自动触发”语义
    dispatch_actor_message(
        run_skeleton_analysis_batch,
        context.planned_fire_time.isoformat(),
        context.execution_log_id,
    )
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType(
            {"dispatched": True, "queue": "skeleton_analysis"}
        ),
    )


def handle_skeleton_reconciliation(
    context: ScheduleTaskContext, *, session_factory
) -> ScheduleExecutionResult:
    """骨架调和周期任务：投递 reconcile Actor（队列同为 ``skeleton_analysis``）。"""
    dispatch_actor_message(reconcile_skeleton_tasks, context.execution_log_id)
    return ScheduleExecutionResult(
        status="success",
        details=MappingProxyType(
            {"dispatched": True, "queue": "skeleton_analysis"}
        ),
    )
