"""APScheduler 调度 job 同步与触发。"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Callable
from uuid import uuid4

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import and_, or_, select, update

from app.core.timezone import from_store, now_store
from app.geo_monitoring.models import MonitorSchedule, TrackedWork
from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_JOB_SPECS,
    PERIODIC_REPORT_TIMEZONE,
    PeriodicJobSpec,
    compute_previous_period,
)
from app.geo_monitoring.services import schedules as schedule_service
from app.worker.actors.optimization_analysis import run_optimization_analysis_batch
from app.worker.actors.report import run_periodic_report_batch
from app.worker.actors.skeleton_analysis import (
    reconcile_skeleton_tasks,
    run_skeleton_analysis_batch,
)

if TYPE_CHECKING:
    from apscheduler.schedulers.base import BaseScheduler
    from sqlalchemy.orm import sessionmaker

logger = logging.getLogger(__name__)

JOB_ID_PREFIX = "monitor_schedule:"
PERIODIC_REPORT_JOB_PREFIX = "periodic_report:"
OPTIMIZATION_ANALYSIS_JOB_ID = "optimization_analysis:weekly"
OPTIMIZATION_ANALYSIS_TIMEZONE = "Asia/Shanghai"
SKELETON_ANALYSIS_JOB_ID = "skeleton_analysis:daily_scan"
SKELETON_RECONCILE_JOB_ID = "skeleton_analysis:reconcile"
SKELETON_ANALYSIS_TIMEZONE = "Asia/Shanghai"
_DEFAULT_SKELETON_RECONCILE_INTERVAL_SECONDS = 60
FACT_INTEGRITY_AUDIT_JOB_ID = "fact_integrity_audit"
FACT_INTEGRITY_AUDIT_INTERVAL_SECONDS = 15 * 60
LLM_FAILURE_LOG_PURGE_JOB_ID = "llm_failure_log_purge"
WORK_LINK_DISPATCH_LEASE_SECONDS = 5 * 60
# 60 秒轻量兜底 Job：Dispatcher 恢复 + 首次 URL 补偿（设计 §10.3 / 计划 §18）。
# 旧 URL 独立 interval Job（work_link_check_scan）已停用并合并进本 Job。
WORK_CITATION_PROJECTION_JOB_ID = "work_citation_projection_dispatch_scan"
# 每日 04:00 维护 Job：缺失状态补建、增量对账、URL 周期复查投递。
WORK_CITATION_MAINTENANCE_JOB_ID = "work_citation_daily_maintenance"


# 根据调度 ID 生成 APScheduler 任务唯一标识。
def build_job_id(schedule_id: int) -> str:
    return f"{JOB_ID_PREFIX}{schedule_id}"


# 将错过触发策略映射为 APScheduler 的 misfire 参数。
def build_misfire_kwargs(misfire_policy: str) -> dict:
    if misfire_policy == "ignore":
        return {
            "coalesce": False,
            "misfire_grace_time": 1,
            "max_instances": 1,
        }
    return {
        "coalesce": True,
        "misfire_grace_time": 3600,
        "max_instances": 1,
    }


# 在计划触发时刻执行一次监测运行创建。
def execute_schedule_fire(
    schedule_id: int,
    *,
    session_factory: sessionmaker,
    planned_fire_time: datetime | None = None,
):
    moment = planned_fire_time or from_store(now_store())
    with session_factory() as db:
        schedule = schedule_service.get_schedule(db, schedule_id)
        if not schedule.enabled:
            logger.info("skip disabled schedule %s", schedule_id)
            return None
        aligned = schedule_service.align_planned_fire_time(schedule, moment)
        return schedule_service.fire_schedule(db, schedule_id, aligned)


# 将数据库中启用的监测计划同步到 APScheduler 任务列表。
def sync_schedules(
    scheduler: BaseScheduler,
    session_factory: sessionmaker,
) -> None:
    with session_factory() as db:
        enabled_schedules = list(
            db.execute(
                select(MonitorSchedule).where(
                    MonitorSchedule.is_deleted.is_(False),
                    MonitorSchedule.enabled.is_(True),
                )
            )
            .scalars()
            .all()
        )
        enabled_ids = {schedule.id for schedule in enabled_schedules}

    # 移除数据库中已禁用或删除的调度任务
    for job in scheduler.get_jobs():
        if not job.id.startswith(JOB_ID_PREFIX):
            continue
        schedule_id = int(job.id.removeprefix(JOB_ID_PREFIX))
        if schedule_id not in enabled_ids:
            scheduler.remove_job(job.id)

    # 为每个启用的计划注册或更新 cron 触发器
    for schedule in enabled_schedules:
        tz = schedule_service.get_zoneinfo(schedule.timezone)
        trigger = CronTrigger.from_crontab(schedule.cron_expr, timezone=tz)
        scheduler.add_job(
            _build_fire_callable(session_factory, schedule.id),
            trigger=trigger,
            id=build_job_id(schedule.id),
            replace_existing=True,
            **build_misfire_kwargs(schedule.misfire_policy),
        )


# 构建调度触发时调用的闭包，绑定会话工厂与计划 ID。
def _build_fire_callable(
    session_factory: sessionmaker,
    schedule_id: int,
) -> Callable[[], object]:
    # APScheduler 实际执行的触发回调
    def _fire() -> object:
        return execute_schedule_fire(
            schedule_id,
            session_factory=session_factory,
        )

    return _fire


# 周期报告 Cron 触发回调：只计算上一个自然周期并投递批次 Actor，
# 不查询报告数据、不渲染 PDF、不调用 OSS。
def periodic_report_fire_callback(report_type: str, *, now_func=now_store) -> None:
    moment = now_func()
    period_start, period_end = compute_previous_period(report_type, moment)
    run_periodic_report_batch.send(
        report_type, period_start.isoformat(), period_end.isoformat()
    )


# 注册四个固定系统周期报告 Cron（不写入 geo_monitor_schedule）。
def register_periodic_report_jobs(scheduler: BaseScheduler) -> None:
    timezone = PERIODIC_REPORT_TIMEZONE
    for spec in PERIODIC_REPORT_JOB_SPECS:
        trigger = CronTrigger(
            day_of_week=spec.day_of_week,
            day=spec.day,
            month=spec.month,
            hour=spec.hour,
            minute=spec.minute,
            timezone=timezone,
        )
        scheduler.add_job(
            periodic_report_fire_callback,
            trigger=trigger,
            args=[spec.report_type],
            id=spec.job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )


# 优化分析周 Cron：只投递批次 Actor，不建批次、不读监测事实。
def optimization_analysis_fire_callback() -> None:
    run_optimization_analysis_batch.send()


# 注册每周一 06:00 Asia/Shanghai 优化分析 Cron。
def register_optimization_analysis_job(scheduler: BaseScheduler) -> None:
    trigger = CronTrigger(
        day_of_week="mon",
        hour=6,
        minute=0,
        timezone=OPTIMIZATION_ANALYSIS_TIMEZONE,
    )
    scheduler.add_job(
        optimization_analysis_fire_callback,
        trigger=trigger,
        id=OPTIMIZATION_ANALYSIS_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


# 骨架分析日扫 Cron：只投递批次 Actor；项目级 30 天幂等由批次服务判定。
def skeleton_analysis_fire_callback() -> None:
    run_skeleton_analysis_batch.send()


def skeleton_reconcile_fire_callback() -> None:
    reconcile_skeleton_tasks.send()


# 注册每日 03:00 Asia/Shanghai 骨架扫描，以及周期 reconciliation。
def register_skeleton_analysis_job(scheduler: BaseScheduler) -> None:
    trigger = CronTrigger(
        hour=3,
        minute=0,
        timezone=SKELETON_ANALYSIS_TIMEZONE,
    )
    scheduler.add_job(
        skeleton_analysis_fire_callback,
        trigger=trigger,
        id=SKELETON_ANALYSIS_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    from app.core.config import get_settings

    interval = getattr(
        get_settings(),
        "GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS",
        _DEFAULT_SKELETON_RECONCILE_INTERVAL_SECONDS,
    )
    if interval is None:
        interval = _DEFAULT_SKELETON_RECONCILE_INTERVAL_SECONDS
    scheduler.add_job(
        skeleton_reconcile_fire_callback,
        trigger=IntervalTrigger(seconds=int(interval)),
        id=SKELETON_RECONCILE_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def fact_integrity_audit_callback(
    *,
    session_factory: sessionmaker,
) -> None:
    """每 15 分钟复查最近 24 小时已通过完整性门禁的 Run。"""
    from app.geo_monitoring.services.fact_integrity import (
        audit_recent_eligible_run_integrity,
    )

    with session_factory() as db:
        result = audit_recent_eligible_run_integrity(db, within_hours=24)
        if result.failed_run_count:
            logger.warning(
                "fact integrity audit marked failed_run_count=%s run_ids=%s",
                result.failed_run_count,
                result.failed_run_ids,
            )


def register_fact_integrity_audit_job(
    scheduler: BaseScheduler,
    session_factory: sessionmaker | None = None,
) -> None:
    """注册事实完整性周期巡检（15 分钟）。"""
    from app.core.database import SessionLocal

    factory = session_factory or SessionLocal

    def _fire() -> None:
        fact_integrity_audit_callback(session_factory=factory)

    scheduler.add_job(
        _fire,
        trigger="interval",
        seconds=FACT_INTEGRITY_AUDIT_INTERVAL_SECONDS,
        id=FACT_INTEGRITY_AUDIT_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def work_link_check_scan_callback(*, session_factory: sessionmaker) -> int:
    """60 秒轻量恢复：只补偿首次检查（``last_checked_at IS NULL`` 且
    「无有效 token」），避免 Broker 发送失败后等待一天。

    候选谓词为「从未预订（token 为空且 ``next_check_at`` 为空）或租约已过期
    （``next_check_at <= now``）」：残留过期 token 的消息（已预订成功但从未
    被认领，如 broker 重启丢消息）视为无效并被重新派发新 token；旧 token
    消息到达时由 Actor 认领 CAS（token 比对）判定失效并 no-op。带有效租约的
    在飞首次检查（含已认领、token 已清空但写回前的窗口）由
    ``next_check_at > now`` 排除，不重复派发。

    周期复查（``last_checked_at IS NOT NULL``）由每日 04:00 维护投递
    （``dispatch_periodic_link_rechecks``），本扫描不为其投递消息。扫描
    事务内不访问外部 URL。
    """
    from app.core.config import get_settings
    from app.worker.actors.work_link_check import check_tracked_work_link

    runtime_settings = get_settings()
    if not (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        return 0
    now = now_store()
    dispatch_until = now + timedelta(seconds=WORK_LINK_DISPATCH_LEASE_SECONDS)
    reservations: list[tuple[int, str]] = []
    with session_factory() as db:
        candidate_ids = list(
            db.execute(
                select(TrackedWork.id)
                .where(
                    TrackedWork.is_deleted.is_(False),
                    TrackedWork.last_checked_at.is_(None),
                    or_(
                        and_(
                            TrackedWork.link_check_dispatch_token.is_(None),
                            TrackedWork.next_check_at.is_(None),
                        ),
                        TrackedWork.next_check_at <= now,
                    ),
                )
                .order_by(
                    TrackedWork.next_check_at.asc().nullsfirst(),
                    TrackedWork.id,
                )
                .limit(runtime_settings.WORK_TRACKING_LINK_CHECK_BATCH_SIZE)
            ).scalars()
        )
        for work_id in candidate_ids:
            dispatch_token = uuid4().hex
            reserved_id = db.execute(
                update(TrackedWork)
                .where(
                    TrackedWork.id == work_id,
                    TrackedWork.is_deleted.is_(False),
                    TrackedWork.last_checked_at.is_(None),
                    or_(
                        and_(
                            TrackedWork.link_check_dispatch_token.is_(None),
                            TrackedWork.next_check_at.is_(None),
                        ),
                        TrackedWork.next_check_at <= now,
                    ),
                )
                .values(
                    next_check_at=dispatch_until,
                    link_check_dispatch_token=dispatch_token,
                )
                .returning(TrackedWork.id)
            ).scalar_one_or_none()
            if reserved_id is not None:
                reservations.append((int(reserved_id), dispatch_token))
        db.commit()

    for index, (work_id, dispatch_token) in enumerate(reservations):
        try:
            check_tracked_work_link.send(work_id, dispatch_token)
        except Exception:
            with session_factory() as db:
                for pending_id, pending_token in reservations[index:]:
                    db.execute(
                        update(TrackedWork)
                        .where(
                            TrackedWork.id == pending_id,
                            TrackedWork.link_check_dispatch_token == pending_token,
                        )
                        .values(
                            next_check_at=now,
                            link_check_dispatch_token=None,
                        )
                    )
                db.commit()
            raise
    return len(reservations)


def dispatch_periodic_link_rechecks(
    *,
    session_factory: sessionmaker,
    maintenance_date: date,
    maintenance_boundary: datetime,
) -> int:
    """每日 04:00 维护调用的周期复查投递（Task 8 维护入口复用）。

    只选择 ``last_checked_at IS NOT NULL AND next_check_at <= maintenance_
    boundary`` 的到期作品；消息使用 Dramatiq ``delay`` 选项按 work/date
    确定性抖动分散到 04:00～06:00。交付租约覆盖最大抖动与启动余量：认领后
    ``next_check_at`` 位于未来，同一维护日重复 Job 无法再选中，即使重复消息
    到达，Actor 的 token CAS 也只会执行一个有效 token。
    """
    from app.core.config import get_settings
    from app.geo_monitoring.services.work_link_checker import (
        deterministic_link_check_delay_seconds,
    )
    from app.worker.actors.work_link_check import check_tracked_work_link

    runtime_settings = get_settings()
    if not (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        return 0
    jitter_seconds = getattr(
        runtime_settings, "WORK_TRACKING_LINK_CHECK_JITTER_SECONDS", 7200
    )
    max_candidates = getattr(
        runtime_settings, "WORK_CITATION_MAINTENANCE_MAX_CANDIDATES", 5000
    )
    now = now_store()
    dispatch_until = now + timedelta(
        seconds=jitter_seconds + WORK_LINK_DISPATCH_LEASE_SECONDS
    )
    maintenance_date_str = maintenance_date.isoformat()
    reservations: list[tuple[int, str, int]] = []
    with session_factory() as db:
        candidate_ids = list(
            db.execute(
                select(TrackedWork.id)
                .where(
                    TrackedWork.is_deleted.is_(False),
                    TrackedWork.last_checked_at.is_not(None),
                    TrackedWork.next_check_at.is_not(None),
                    TrackedWork.next_check_at <= maintenance_boundary,
                )
                .order_by(TrackedWork.next_check_at.asc(), TrackedWork.id)
                .limit(max_candidates)
            ).scalars()
        )
        for work_id in candidate_ids:
            dispatch_token = uuid4().hex
            delay_seconds = deterministic_link_check_delay_seconds(
                work_id, maintenance_date, jitter_seconds
            )
            reserved_id = db.execute(
                update(TrackedWork)
                .where(
                    TrackedWork.id == work_id,
                    TrackedWork.is_deleted.is_(False),
                    TrackedWork.last_checked_at.is_not(None),
                    TrackedWork.next_check_at.is_not(None),
                    TrackedWork.next_check_at <= maintenance_boundary,
                )
                .values(
                    next_check_at=dispatch_until,
                    link_check_dispatch_token=dispatch_token,
                )
                .returning(TrackedWork.id)
            ).scalar_one_or_none()
            if reserved_id is not None:
                reservations.append((int(reserved_id), dispatch_token, delay_seconds))
        db.commit()

    for index, (work_id, dispatch_token, delay_seconds) in enumerate(reservations):
        try:
            check_tracked_work_link.send_with_options(
                args=(work_id, dispatch_token, maintenance_date_str),
                delay=delay_seconds * 1000,
            )
        except Exception:
            with session_factory() as db:
                for pending_id, pending_token, _pending_delay in reservations[index:]:
                    db.execute(
                        update(TrackedWork)
                        .where(
                            TrackedWork.id == pending_id,
                            TrackedWork.link_check_dispatch_token == pending_token,
                        )
                        .values(
                            next_check_at=now,
                            link_check_dispatch_token=None,
                        )
                    )
                db.commit()
            raise
    return len(reservations)


def llm_failure_log_purge_callback(
    *,
    session_factory: sessionmaker,
) -> None:
    """按保留期物理清理过期的 LLM 失败审计日志（保留期 0 表示禁用）。"""
    from app.core.config import get_settings
    from app.core.llm_failure_log import purge_expired_llm_failure_logs

    retention_days = get_settings().LLM_FAILURE_LOG_RETENTION_DAYS
    if retention_days <= 0:
        return
    try:
        with session_factory() as db:
            deleted = purge_expired_llm_failure_logs(
                db, retention_days=retention_days
            )
    except Exception:
        # 清理异常只记录 warning，不影响其它系统 Job
        logger.warning("LLM failure log purge failed", exc_info=True)
        return
    if deleted:
        logger.info("llm failure log purge deleted=%s rows", deleted)


def register_llm_failure_log_purge_job(
    scheduler: BaseScheduler,
    session_factory: sessionmaker | None = None,
) -> None:
    """注册每日一次（03:15）的 LLM 失败日志保留清理 Job。"""
    from app.core.config import settings
    from app.core.database import SessionLocal

    factory = session_factory or SessionLocal

    def _fire() -> None:
        llm_failure_log_purge_callback(session_factory=factory)

    scheduler.add_job(
        _fire,
        trigger=CronTrigger(
            hour=3, minute=15, timezone=settings.SCHEDULER_TIMEZONE
        ),
        id=LLM_FAILURE_LOG_PURGE_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def work_citation_projection_dispatch_scan_fire(
    *, session_factory: sessionmaker
) -> int:
    """60 秒轻量兜底 Job 触发体：Dispatcher 恢复 + 首次 URL 检查补偿。

    只查询带索引的状态表与首次 URL 候选（``last_checked_at IS NULL``），
    不扫描 Citation/Event/Daily 大表；周期 URL 复查投递属 04:00 维护
    （``dispatch_periodic_link_rechecks``），本触发体不做。
    """
    from app.geo_monitoring.services.work_citation_projection import (
        work_citation_projection_scan_callback,
    )

    dispatched = work_citation_projection_scan_callback(
        session_factory=session_factory
    )
    work_link_check_scan_callback(session_factory=session_factory)
    return dispatched


def _work_citation_dispatch_scan_should_run(settings) -> bool:
    """Dispatcher 恢复或首次 URL 补偿任一能力开启即注册 60 秒兜底 Job。"""
    return bool(
        getattr(settings, "WORK_CITATION_PROJECTION_ENABLED", False)
        or (
            getattr(settings, "WORK_CITATION_TRACKING_ENABLED", False)
            and getattr(settings, "WORK_TRACKING_LINK_CHECK_ENABLED", False)
        )
    )


def register_work_citation_projection_job(
    scheduler: BaseScheduler,
    session_factory: sessionmaker | None = None,
) -> None:
    """注册 60 秒轻量兜底 Job（Dispatcher 恢复 + 首次 URL 补偿，设计 §10.3）。

    写/链路开关全关时不注册；interval 取 ``WORK_CITATION_PROJECTION_SCAN_
    SECONDS``（旧 URL interval Job 已停用合并，不再有独立周期）。
    """
    from app.core.config import get_settings
    from app.core.database import SessionLocal

    runtime_settings = get_settings()
    if not _work_citation_dispatch_scan_should_run(runtime_settings):
        return
    # 未启动的调度器上 add_job(replace_existing) 不立即去重（启动时才生效），
    # 显式幂等守卫保证重复注册不产生同 ID 的第二个 Job
    if scheduler.get_job(WORK_CITATION_PROJECTION_JOB_ID) is not None:
        return
    factory = session_factory or SessionLocal
    scheduler.add_job(
        work_citation_projection_dispatch_scan_fire,
        trigger="interval",
        seconds=runtime_settings.WORK_CITATION_PROJECTION_SCAN_SECONDS,
        kwargs={"session_factory": factory},
        id=WORK_CITATION_PROJECTION_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def work_citation_daily_maintenance_fire(*, session_factory: sessionmaker) -> object:
    """每日 04:00 维护 Job 触发体：调用维护服务（缺失状态补建、对账、复查投递）。"""
    from app.geo_monitoring.services.work_citation_projection_maintenance import (
        run_work_citation_daily_maintenance,
    )

    return run_work_citation_daily_maintenance(session_factory)


def register_work_citation_maintenance_job(
    scheduler: BaseScheduler,
    session_factory: sessionmaker | None = None,
) -> None:
    """注册每日 04:00 维护 Cron（设计 §10.3；不写入 geo_monitor_schedule）。

    时间与时区来自 ``WORK_CITATION_MAINTENANCE_HOUR/MINUTE/TIMEZONE``；
    ``WORK_CITATION_MAINTENANCE_ENABLED=false`` 时不注册。每周全量 dry-run
    开关只属于人工执行，不挂入本 Cron。
    """
    from app.core.config import get_settings
    from app.core.database import SessionLocal

    runtime_settings = get_settings()
    if not runtime_settings.WORK_CITATION_MAINTENANCE_ENABLED:
        return
    # 未启动的调度器上 add_job(replace_existing) 不立即去重（启动时才生效），
    # 显式幂等守卫保证重复注册不产生同 ID 的第二个 Job
    if scheduler.get_job(WORK_CITATION_MAINTENANCE_JOB_ID) is not None:
        return
    factory = session_factory or SessionLocal
    scheduler.add_job(
        work_citation_daily_maintenance_fire,
        trigger=CronTrigger(
            hour=runtime_settings.WORK_CITATION_MAINTENANCE_HOUR,
            minute=runtime_settings.WORK_CITATION_MAINTENANCE_MINUTE,
            timezone=runtime_settings.WORK_CITATION_MAINTENANCE_TIMEZONE,
        ),
        kwargs={"session_factory": factory},
        id=WORK_CITATION_MAINTENANCE_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


# ---------- 二期模板订阅周期任务（仅显式订阅项目） ----------

COMPETITIVE_SUBSCRIPTION_JOB_SPECS: tuple[PeriodicJobSpec, ...] = (
    PeriodicJobSpec(
        "weekly",
        "competitive_subscription:weekly",
        hour=7,
        minute=0,
        day_of_week="mon",
    ),
    PeriodicJobSpec(
        "monthly", "competitive_subscription:monthly", hour=7, minute=15, day=1
    ),
    PeriodicJobSpec(
        "quarterly",
        "competitive_subscription:quarterly",
        hour=7,
        minute=30,
        day=1,
        month="1,4,7,10",
    ),
)


def competitive_subscription_fire_callback(
    report_type: str, *, now_func=now_store
) -> None:
    """二期订阅批次触发：计算上一自然周期并投递订阅批次 Actor（Asia/Shanghai）。"""
    from app.worker.actors.report import run_competitive_subscription_batch

    moment = now_func()
    period_start, period_end = compute_previous_period(report_type, moment)
    run_competitive_subscription_batch.send(
        report_type, period_start.isoformat(), period_end.isoformat()
    )


# 注册三类二期订阅 Cron（周一 07:00 / 每月 1 日 07:15 / 每季度首月 1 日 07:30）。
def register_competitive_subscription_jobs(scheduler: BaseScheduler) -> None:
    timezone = PERIODIC_REPORT_TIMEZONE
    for spec in COMPETITIVE_SUBSCRIPTION_JOB_SPECS:
        trigger = CronTrigger(
            day_of_week=spec.day_of_week,
            day=spec.day,
            month=spec.month,
            hour=spec.hour,
            minute=spec.minute,
            timezone=timezone,
        )
        scheduler.add_job(
            competitive_subscription_fire_callback,
            trigger=trigger,
            args=[spec.report_type],
            id=spec.job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
