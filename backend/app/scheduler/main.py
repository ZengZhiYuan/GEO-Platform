"""独立 APScheduler 进程入口。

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
from app.scheduler import jobs as scheduler_jobs

logger = logging.getLogger(__name__)


# 配置调度进程的基础日志格式与级别。
def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


# 创建阻塞式调度器并注册监测计划同步轮询任务。
def create_scheduler(session_factory: sessionmaker | None = None) -> BlockingScheduler:
    factory = session_factory or SessionLocal
    scheduler = BlockingScheduler(timezone=settings.SCHEDULER_TIMEZONE)

    # 周期性从数据库同步启用的 cron 调度任务
    def sync_job() -> None:
        scheduler_jobs.sync_schedules(scheduler, factory)

    scheduler.add_job(
        sync_job,
        trigger="interval",
        seconds=settings.SCHEDULER_POLL_SECONDS,
        id="sync_monitor_schedules",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    sync_job()  # 启动时立即同步一次

    # 注册四个固定系统周期报告 Cron（周/月/季/年），不写入 geo_monitor_schedule
    scheduler_jobs.register_periodic_report_jobs(scheduler)
    # 每周一 06:00 Asia/Shanghai 优化分析批次
    scheduler_jobs.register_optimization_analysis_job(scheduler)
    # 每日 03:00 Asia/Shanghai 骨架分析扫描，以及 60 秒 reconciliation
    scheduler_jobs.register_skeleton_analysis_job(scheduler)
    # 事实完整性周期巡检：最近 24 小时 passed Run 复查
    scheduler_jobs.register_fact_integrity_audit_job(scheduler, factory)
    # LLM 失败审计日志保留清理：每日 03:15 物理删除过期行
    scheduler_jobs.register_llm_failure_log_purge_job(scheduler, factory)
    # 可选作品链接检查补偿扫描：首次投递失败和到期复查均可恢复。
    scheduler_jobs.register_work_link_check_job(scheduler, factory)
    # 可选作品引用投影补偿扫描：pending / 过期 running / 可重试 failed 与无状态 Run 补建。
    scheduler_jobs.register_work_citation_projection_job(scheduler, factory)
    return scheduler


# 调度进程主入口：校验开关、初始化号段、注册信号处理并启动调度器。
def main() -> int:
    if not settings.SCHEDULER_ENABLED:
        logger.error("SCHEDULER_ENABLED=false，拒绝启动调度进程")
        return 1

    _configure_logging()
    try:
        initialize_id_generator(SessionLocal)
    except Exception:
        logger.exception("id generator initialization failed; refusing scheduler start")
        shutdown_id_generator()
        return 1

    scheduler = create_scheduler()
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
        shutdown_id_generator()
    if stop_requested:
        logger.info("monitor scheduler stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
