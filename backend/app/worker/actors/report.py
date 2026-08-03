"""报告生成 Dramatiq Actor。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

import dramatiq

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.geo_monitoring.reports.storage import ReportStorage
from app.worker import broker as _broker  # noqa: F401

logger = logging.getLogger(__name__)

_session_factory: Callable[[], Session] | None = None


# 注入可替换的数据库会话工厂，便于测试。
def configure_session_factory(factory: Callable[[], Session]) -> None:
    global _session_factory
    _session_factory = factory


# 重置会话工厂为默认的 SessionLocal。
def reset_session_factory() -> None:
    global _session_factory
    _session_factory = None


# 打开数据库会话，优先使用已注入的工厂。
def _open_session() -> Session:
    if _session_factory is not None:
        return _session_factory()
    return SessionLocal()


# 定时清理超过保留期且未标记保留的报告文件。
@dramatiq.actor(queue_name="report", max_retries=0)
def cleanup_expired_reports_task() -> int:
    """清理超过保留期且未标记保留的报告文件。"""
    from app.geo_monitoring.reports.storage import purge_expired_reports

    db = _open_session()
    storage = ReportStorage(get_settings().REPORT_STORAGE_DIR)
    try:
        removed = purge_expired_reports(
            db,
            storage,
            retention_days=get_settings().REPORT_RETENTION_DAYS,
        )
        logger.info("purged %s expired reports", removed)
        return removed
    finally:
        db.close()


# 消费报告队列消息，渲染并上传单 Run / 周期报告到 OSS。
@dramatiq.actor(queue_name="report", max_retries=0)
def generate_report_task(report_id: int) -> None:
    from app.geo_monitoring.reports.oss_client import get_oss_client
    from app.geo_monitoring.reports.storage import process_report_generation

    db = _open_session()
    storage = ReportStorage(get_settings().REPORT_STORAGE_DIR)
    try:
        report = process_report_generation(
            db, report_id, oss_client=get_oss_client(), storage=storage
        )
        logger.info(
            "report generated report_id=%s report_type=%s status=%s size=%s",
            report_id,
            report.report_type,
            report.status,
            report.file_size,
        )
    except Exception:
        logger.exception("report generation failed report_id=%s", report_id)
        raise
    finally:
        db.close()


# 投递单报告 Actor，失败由调用方计入 enqueue_failed。
def _dispatch_report(report_id: int) -> None:
    generate_report_task.send(report_id)


# 周期报告批次 Actor：扫描有效项目、按页面 daily_latest scope 检查数据、
# 幂等建档并投递单报告 Actor。不渲染 PDF、不调用 OSS。
@dramatiq.actor(queue_name="report", max_retries=0)
def run_periodic_report_batch(
    report_type: str, period_start_iso: str, period_end_iso: str
) -> dict:
    from datetime import datetime

    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        run_periodic_report_batch_for_all_projects,
    )

    request = PeriodicReportTriggerRequest(
        report_type=report_type,
        period_start=datetime.fromisoformat(period_start_iso),
        period_end=datetime.fromisoformat(period_end_iso),
        enqueue=True,
    )
    db = _open_session()
    try:
        counts = run_periodic_report_batch_for_all_projects(
            db, request, dispatch_report=_dispatch_report
        ).as_dict()
        logger.info("periodic batch report_type=%s counts=%s", report_type, counts)
        return counts
    finally:
        db.close()
