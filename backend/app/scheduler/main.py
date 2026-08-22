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
    # 二期模板订阅批次（仅显式订阅项目）：周一 07:00 / 每月 1 日 07:15 / 季度首月 1 日 07:30
    scheduler_jobs.register_competitive_subscription_jobs(scheduler)
    # 每日 03:00 Asia/Shanghai 骨架分析扫描，以及 60 秒 reconciliation
    scheduler_jobs.register_skeleton_analysis_job(scheduler)
    # 事实完整性周期巡检：最近 24 小时 passed Run 复查
    scheduler_jobs.register_fact_integrity_audit_job(scheduler, factory)
    # LLM 失败审计日志保留清理：每日 03:15 物理删除过期行
    scheduler_jobs.register_llm_failure_log_purge_job(scheduler, factory)
    # 60 秒轻量兜底：Dispatcher 恢复 + 首次 URL 补偿（合并 Job，设计 §10.3）
    scheduler_jobs.register_work_citation_projection_job(scheduler, factory)
    # 每日 04:00 维护：缺失状态补建、增量对账、URL 周期复查投递
    scheduler_jobs.register_work_citation_maintenance_job(scheduler, factory)
    # Nacos 配置热更新：扫描周期/维护时间/enabled 变化 → 固定 Job ID 调整
    install_scheduler_settings_reload_hook(scheduler, factory)
    return scheduler


def install_scheduler_settings_reload_hook(
    scheduler: BlockingScheduler, session_factory: sessionmaker | None = None
) -> None:
    """注册 Nacos 热更新回调（设计 §18）：对固定 Job ID 执行重排/暂停/恢复。

    - ``WORK_CITATION_PROJECTION_SCAN_SECONDS`` 变化 → 重排 60 秒兜底 Job；
    - ``WORK_CITATION_MAINTENANCE_HOUR/MINUTE/TIMEZONE`` 变化 → 重排维护 Cron；
    - enabled 开关关闭 → ``pause_job``，重新开启 → ``resume_job``；
    - 启动时全关而未注册的 Job 在 Nacos 开启时按新配置补注册；
    - Worker 进程数/线程数属 Compose 启动参数，不在热更新范围。
    """
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    from app.core.config import register_settings_reload_hook
    from app.scheduler.jobs import (
        WORK_CITATION_MAINTENANCE_JOB_ID,
        WORK_CITATION_PROJECTION_JOB_ID,
        work_citation_daily_maintenance_fire,
        work_citation_projection_dispatch_scan_fire,
        _work_citation_dispatch_scan_should_run,
    )

    factory = session_factory or SessionLocal

    def _maintenance_trigger(new) -> CronTrigger:
        return CronTrigger(
            hour=new.WORK_CITATION_MAINTENANCE_HOUR,
            minute=new.WORK_CITATION_MAINTENANCE_MINUTE,
            timezone=new.WORK_CITATION_MAINTENANCE_TIMEZONE,
        )

    def _ensure_scan_job(new) -> None:
        job = scheduler.get_job(WORK_CITATION_PROJECTION_JOB_ID)
        if job is None:
            if _work_citation_dispatch_scan_should_run(new):
                scheduler.add_job(
                    work_citation_projection_dispatch_scan_fire,
                    trigger=IntervalTrigger(
                        seconds=new.WORK_CITATION_PROJECTION_SCAN_SECONDS
                    ),
                    kwargs={"session_factory": factory},
                    id=WORK_CITATION_PROJECTION_JOB_ID,
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=3600,
                )
            return
        if not _work_citation_dispatch_scan_should_run(new):
            scheduler.pause_job(WORK_CITATION_PROJECTION_JOB_ID)
            return
        if (
            job.trigger.interval.total_seconds()
            != new.WORK_CITATION_PROJECTION_SCAN_SECONDS
        ):
            scheduler.reschedule_job(
                WORK_CITATION_PROJECTION_JOB_ID,
                trigger=IntervalTrigger(
                    seconds=new.WORK_CITATION_PROJECTION_SCAN_SECONDS
                ),
            )
        scheduler.resume_job(WORK_CITATION_PROJECTION_JOB_ID)

    def _ensure_maintenance_job(new) -> None:
        job = scheduler.get_job(WORK_CITATION_MAINTENANCE_JOB_ID)
        if job is None:
            if new.WORK_CITATION_MAINTENANCE_ENABLED:
                scheduler.add_job(
                    work_citation_daily_maintenance_fire,
                    trigger=_maintenance_trigger(new),
                    kwargs={"session_factory": factory},
                    id=WORK_CITATION_MAINTENANCE_JOB_ID,
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=3600,
                )
            return
        if not new.WORK_CITATION_MAINTENANCE_ENABLED:
            scheduler.pause_job(WORK_CITATION_MAINTENANCE_JOB_ID)
            return
        if str(job.trigger) != str(
            _maintenance_trigger(new)
        ) or job.trigger.timezone.key != new.WORK_CITATION_MAINTENANCE_TIMEZONE:
            scheduler.reschedule_job(
                WORK_CITATION_MAINTENANCE_JOB_ID,
                trigger=_maintenance_trigger(new),
            )
        scheduler.resume_job(WORK_CITATION_MAINTENANCE_JOB_ID)

    def _on_settings_reload(old, new) -> None:  # noqa: ARG001
        _ensure_scan_job(new)
        _ensure_maintenance_job(new)

    register_settings_reload_hook(_on_settings_reload)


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
