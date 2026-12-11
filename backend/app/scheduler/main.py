"""独立 APScheduler 进程入口（表控调度，设计 §14）。

除 bootstrap（``system:sync_geo_schedules``）外，所有周期任务均由数据库
``geo_schedule`` 表控：``create_scheduler`` 不再出现任何领域
``register_*`` 或作品引用静态 Job，Nacos 对作品引用 Job 的直接重排 hook
已删除（Task 11）。启动顺序固定：创建 scheduler → 构建 TaskRegistry /
Submitted registry → 安装事件监听器 → 构建 executor callback → 注册
bootstrap → 启动前立即同步 → return；启动前同步失败（数据库不可访问、
表不存在、注册表初始化失败）由 ``main()`` 捕获后释放 ID generator 并
返回 1（§9.2）。

启动：
    backend/.venv/Scripts/python.exe -m app.scheduler.main
"""

from __future__ import annotations

import logging
import signal
import sys

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.id_generator_runtime import initialize_id_generator, shutdown_id_generator
from app.core.timezone import now_utc
from app.scheduler.bootstrap import (
    BootstrapDependencies,
    register_schedule_bootstrap_job,
    sync_geo_schedules,
)
from app.scheduler.executor import execute_schedule
from app.scheduler.observability import ScheduleTelemetry
from app.scheduler.submitted_run_times import (
    SubmittedRunTimeRegistry,
    install_scheduled_run_time_listeners,
)
from app.scheduler.task_registry import (
    TaskRegistry,
    register_business_task_definitions,
    register_system_maintenance_task_definitions,
    validate_telemetry_label,
)
from app.observability.scheduler_metrics import start_scheduler_metrics_server

logger = logging.getLogger(__name__)


# 配置调度进程的基础日志格式与级别。
def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def build_task_registry() -> TaskRegistry:
    """生产注册表：五类表控业务任务（含项目 monitor_run）+ 六类系统维护任务 = 十一个 task type（Task 9/10，§8）。"""
    registry = TaskRegistry()
    register_business_task_definitions(registry)
    register_system_maintenance_task_definitions(registry)
    return registry


def _build_executor_callback(
    *,
    session_factory: sessionmaker,
    submitted_run_times: SubmittedRunTimeRegistry,
    task_registry: TaskRegistry,
    telemetry: ScheduleTelemetry,
):
    """表控 Job 触发回调：kwargs ``schedule_id/config_fingerprint`` → Executor。"""

    def _callback(*, schedule_id: int, config_fingerprint: str) -> None:
        execute_schedule(
            schedule_id,
            config_fingerprint,
            session_factory=session_factory,
            submitted_run_times=submitted_run_times,
            task_registry=task_registry,
            lease_seconds=settings.SCHEDULE_EXECUTION_LEASE_SECONDS,
            telemetry=telemetry,
        )

    return _callback


def create_scheduler(
    session_factory: sessionmaker | None = None,
    *,
    telemetry: ScheduleTelemetry | None = None,
) -> BlockingScheduler:
    """创建表控调度器：bootstrap 注册 + 启动前立即同步（§9.2/§14）。

    顺序固定：scheduler → TaskRegistry/Submitted registry → 事件监听器 →
    executor callback → bootstrap Job → 立即同步 → return。同步期间构建的
    schedule_id → task_type 映射同时注入监听器（Task 4 Minor-1）。

    ``telemetry`` 传入时由调用方持有并用于导出；不传时创建进程内实例，
    兼容既有测试和嵌入调用。
    """
    factory = session_factory or SessionLocal
    scheduler = BlockingScheduler(timezone=settings.SCHEDULER_TIMEZONE)
    task_registry = build_task_registry()
    telemetry = telemetry or ScheduleTelemetry(
        label_value_validator=validate_telemetry_label
    )
    task_type_by_schedule_id: dict[int, str] = {}
    submitted_run_times = SubmittedRunTimeRegistry(
        poll_seconds=settings.SCHEDULER_POLL_SECONDS
    )
    install_scheduled_run_time_listeners(
        scheduler,
        submitted_run_times,
        telemetry,
        task_type_by_schedule_id=task_type_by_schedule_id,
    )
    executor_callback = _build_executor_callback(
        session_factory=factory,
        submitted_run_times=submitted_run_times,
        task_registry=task_registry,
        telemetry=telemetry,
    )
    dependencies = BootstrapDependencies(
        task_registry=task_registry,
        executor_callback=executor_callback,
        telemetry=telemetry,
        task_type_by_schedule_id=task_type_by_schedule_id,
    )
    register_schedule_bootstrap_job(
        scheduler,
        factory,
        dependencies,
        poll_seconds=settings.SCHEDULER_POLL_SECONDS,
    )
    # 启动前同步：失败视为进程级错误，由 main() 捕获后拒绝启动
    sync_geo_schedules(
        scheduler,
        factory,
        task_registry=task_registry,
        executor_callback=executor_callback,
        now=now_utc(),
        task_type_by_schedule_id=task_type_by_schedule_id,
    )
    return scheduler


# 调度进程主入口：校验开关、初始化号段、构建调度器并启动。
def main() -> int:
    if not settings.SCHEDULER_ENABLED:
        logger.error("SCHEDULER_ENABLED=false，拒绝启动调度进程")
        return 1

    _configure_logging()
    telemetry = ScheduleTelemetry(label_value_validator=validate_telemetry_label)
    metrics_server = None
    try:
        initialize_id_generator(SessionLocal)
        scheduler = create_scheduler(telemetry=telemetry)
    except Exception:
        logger.exception("scheduler startup failed; refusing to start")
        shutdown_id_generator()
        return 1
    telemetry.set_gauge("schedule_loop_started_at", now_utc().timestamp())
    # 指标端口失败不影响调度：记录后继续启动。
    try:
        metrics_server = start_scheduler_metrics_server(telemetry)
    except Exception:
        logger.exception("scheduler metrics server failed to start; continuing")
    stop_requested = False

    # 捕获 SIGINT/SIGTERM 以优雅停止调度器
    def _handle_stop(signum, frame) -> None:  # noqa: ARG001
        nonlocal stop_requested
        stop_requested = True
        scheduler.shutdown(wait=False)

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info(
        "monitor scheduler started (poll=%ss, timezone=%s)",
        settings.SCHEDULER_POLL_SECONDS,
        settings.SCHEDULER_TIMEZONE,
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        stop_requested = True
    finally:
        if metrics_server is not None:
            metrics_server.stop()
        shutdown_id_generator()
    if stop_requested:
        logger.info("monitor scheduler stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
