"""调度任务的 Dramatiq Actor（Task 8）。

将 MonitorRun 创建从 Scheduler 线程移入 Worker：Executor 只负责投递消息，
本 Actor 在 collection 队列消费后重复只读预检并创建/复用 MonitorRun、
回填执行日志 subject（设计 §8/§15）。竞态冲突只写领域日志并返回，
不触发 Broker 重试；重试上限 3 用于消费端崩溃等基础设施场景。
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import datetime, timedelta

import dramatiq

from app.core import llm_failure_log as llm_failure_log_service
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.timezone import now_utc
from app.geo_monitoring.services import (
    fact_integrity as fact_integrity_service,
)
from app.geo_monitoring.services import (
    scheduled_collection_backfill as scheduled_collection_backfill_service,
)
from app.geo_monitoring.services import (
    work_citation_projection as work_citation_projection_service,
)
from app.geo_monitoring.services import (
    work_citation_projection_maintenance as work_citation_maintenance_service,
)
from app.geo_monitoring.services import schedules as schedule_service
from app.scheduler import execution_store as execution_store_service
from app.worker import broker as _broker  # noqa: F401
from app.worker.actors.collection import backfill_failed_collections

logger = logging.getLogger(__name__)


def _record_business_outcome(
    execution_log_id: int | None,
    *,
    status: str,
    expected_count: int | None = 1,
    error_code: str | None = None,
    detail: dict | None = None,
) -> None:
    """把 Worker 实际完成结果写回执行日志；失败只记日志，不改变业务返回。"""
    if execution_log_id is None:
        return
    try:
        with SessionLocal() as db:
            execution_store_service.record_business_outcome(
                db,
                int(execution_log_id),
                status=status,
                now=now_utc(),
                expected_count=expected_count,
                error_code=error_code,
                detail=detail,
            )
    except Exception:  # noqa: BLE001 - 观测证据失败不得改变业务结果
        logger.exception(
            "schedule business outcome recording failed execution_log_id=%s",
            execution_log_id,
        )


@dramatiq.actor(queue_name="collection", max_retries=3)
def run_scheduled_monitor(
    schedule_id: int,
    execution_log_id: int,
    planned_fire_time_iso: str,
) -> None:
    """消费 monitor_run 投递消息：解析计划时刻后执行领域 service。

    领域 service 在 Actor 内重复预检；竞态冲突只写领域日志并返回；
    创建/复用 MonitorRun 后调用 backfill_subject（Release A 同时写
    run_id）。planned_fire_time 以 UTC ISO 字符串传输，避免时区歧义。
    """
    schedule_service.execute_dispatched_monitor_run(
        SessionLocal,
        schedule_id=schedule_id,
        execution_log_id=execution_log_id,
        planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
    )


# ---------------------------------------------------------------------------
# Task 10：系统维护重任务 Actor（Scheduler 只投递、Worker 执行）
# ---------------------------------------------------------------------------


@dramatiq.actor(queue_name="analysis", max_retries=3)
def run_fact_integrity_audit(execution_log_id: int | None = None) -> None:
    """事实完整性巡检（分析队列）：复查最近 24h 已发布 Run 的完整性。"""
    try:
        with SessionLocal() as db:
            result = fact_integrity_service.audit_recent_eligible_run_integrity(
                db, within_hours=24
            )
        _record_business_outcome(
            execution_log_id,
            status="completed",
            detail=_safe_dataclass_detail(result),
        )
    except Exception as exc:
        _record_business_outcome(
            execution_log_id, status="failed", error_code=type(exc).__name__
        )
        raise


@dramatiq.actor(queue_name="maintenance", max_retries=3)
def run_llm_failure_log_purge(execution_log_id: int | None = None) -> None:
    """LLM 失败日志清理（维护队列）：按保留期物理清理过期审计日志。

    保留期 0 表示禁用；Handler 侧已按同一配置跳过，Actor 内防御性再判断。
    """
    retention_days = get_settings().LLM_FAILURE_LOG_RETENTION_DAYS
    if retention_days <= 0:
        _record_business_outcome(execution_log_id, status="skipped")
        return
    try:
        with SessionLocal() as db:
            llm_failure_log_service.purge_expired_llm_failure_logs(
                db, retention_days=retention_days
            )
        _record_business_outcome(execution_log_id, status="completed")
    except Exception as exc:
        _record_business_outcome(
            execution_log_id, status="failed", error_code=type(exc).__name__
        )
        raise


@dramatiq.actor(queue_name="maintenance", max_retries=3)
def run_schedule_execution_log_purge(execution_log_id: int | None = None) -> None:
    """调度执行日志清理（维护队列）：按保留期 keyset 批量删除终态日志。"""
    cfg = get_settings()
    try:
        with SessionLocal() as db:
            removed = execution_store_service.purge_finished_schedule_execution_logs(
                db,
                cutoff=now_utc()
                - timedelta(days=cfg.SCHEDULE_EXECUTION_LOG_RETENTION_DAYS),
                batch_size=cfg.SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE,
            )
        _record_business_outcome(
            execution_log_id, status="completed", detail={"removed": removed}
        )
    except Exception as exc:
        _record_business_outcome(
            execution_log_id, status="failed", error_code=type(exc).__name__
        )
        raise


@dramatiq.actor(queue_name="maintenance", max_retries=3)
def run_failed_collection_backfill_scan(
    planned_fire_time_iso: str,
    schedule_timezone: str,
    execution_log_id: int | None = None,
) -> None:
    """失败采集每日补采扫描（维护队列）：委托领域 Service 找候选并逐 Run 补采。

    ``planned_fire_time_iso``、``schedule_timezone`` 与 ``execution_log_id``
    由 Handler 透传；目标日期由 Service 从计划时刻按调度时区计算，候选筛选、
    认领门禁与逐 Run 投递全部在 Service 内执行，本 Actor 不复制候选 SQL 或
    认领规则。完成证据表示扫描 Actor 已完成；逐 Run 补采结果由每日 Run 指标
    单独观察。
    """
    try:
        summary = (
            scheduled_collection_backfill_service.execute_scheduled_collection_backfill_scan(
                SessionLocal,
                planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
                schedule_timezone=schedule_timezone,
                dispatch=backfill_failed_collections.send,
            )
        )
        _record_business_outcome(
            execution_log_id,
            status=(
                "partial_success"
                if getattr(summary, "dispatch_failed_count", 0) > 0
                else "completed"
            ),
            detail=_safe_dataclass_detail(summary),
        )
    except Exception as exc:
        _record_business_outcome(
            execution_log_id, status="failed", error_code=type(exc).__name__
        )
        raise


@dramatiq.actor(queue_name="work_tracking", max_retries=3)
def run_work_citation_projection_recovery(
    maintenance_timezone: str,
    execution_log_id: int | None = None,
) -> None:
    """作品引用投影恢复（work_tracking 队列）：投影分支 OR 链接检查分支。

    ``maintenance_timezone`` 由 Handler 按 daily maintenance 调度行时区
    显式透传（设计 §13.1），两分支合并执行、分别计数（设计 §13.2）。
    """
    try:
        result = (
            work_citation_projection_service.execute_projection_recovery_branches(
                SessionLocal,
                get_settings(),
                maintenance_timezone=maintenance_timezone,
            )
        )
        _record_business_outcome(
            execution_log_id,
            status=(
                "partial_success"
                if getattr(result, "branch_errors", ())
                else "completed"
            ),
            detail=_safe_dataclass_detail(result),
        )
    except Exception as exc:
        _record_business_outcome(
            execution_log_id, status="failed", error_code=type(exc).__name__
        )
        raise


@dramatiq.actor(queue_name="work_tracking", max_retries=3)
def run_work_citation_daily_maintenance_task(
    planned_fire_time_iso: str,
    schedule_timezone: str,
    execution_log_id: int | None = None,
) -> None:
    """作品引用每日 04:00 维护（work_tracking 队列）。

    ``planned_fire_time_iso`` 与 ``schedule_timezone`` 来自调度行计划时刻与
    显式时区（Handler → Actor 消息透传）；维护边界由 service 从计划时刻
    计算，日维护 Actor 再把 ``schedule_timezone`` 传给周期链接复查。
    """
    try:
        result = work_citation_maintenance_service.run_work_citation_daily_maintenance(
            SessionLocal,
            planned_fire_time=datetime.fromisoformat(planned_fire_time_iso),
            schedule_timezone=schedule_timezone,
        )
        _record_business_outcome(
            execution_log_id,
            status=(
                "skipped"
                if getattr(result, "lease_acquired", True) is False
                else "completed"
            ),
            detail=_safe_dataclass_detail(result),
        )
    except Exception as exc:
        _record_business_outcome(
            execution_log_id, status="failed", error_code=type(exc).__name__
        )
        raise


def _safe_dataclass_detail(value: object) -> dict | None:
    """把领域结果 dataclass 转为脱敏标量明细；非 dataclass 返回 None。"""
    try:
        data = asdict(value)  # type: ignore[arg-type]
    except TypeError:
        return None
    return data if isinstance(data, dict) else None
