"""报告生成 Dramatiq Actor。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

import dramatiq

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.storage import (
    GeoReport,
    ReportStorage,
    is_stale_generating_report,
)
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields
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


# 周期报告文件名。
def _periodic_file_name(report_type: str, period_start, period_end) -> str:
    return (
        f"report-{report_type}-"
        f"{period_start.strftime('%Y%m%d')}-{period_end.strftime('%Y%m%d')}.pdf"
    )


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

    from app.geo_monitoring.models import MonitorProject
    from app.geo_monitoring.reports.period import (
        PERIODIC_REPORT_TYPES,
        is_natural_period,
    )
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope

    period_start = datetime.fromisoformat(period_start_iso)
    period_end = datetime.fromisoformat(period_end_iso)
    if report_type not in PERIODIC_REPORT_TYPES:
        raise BusinessException(message=f"非法周期类型: {report_type}", code=40060)
    if not is_natural_period(report_type, period_start, period_end):
        raise BusinessException(message="非法自然周期边界", code=40060)

    db = _open_session()
    counts = {
        "scanned": 0,
        "no_data": 0,
        "created": 0,
        "reused": 0,
        "completed": 0,
        "deleted": 0,
        "enqueue_failed": 0,
    }
    try:
        projects = list(
            db.execute(
                select(MonitorProject).where(
                    MonitorProject.status == "active",
                    MonitorProject.is_deleted.is_(False),
                )
            ).scalars().all()
        )
        for project in projects:
            counts["scanned"] += 1
            existing = db.execute(
                select(GeoReport).where(
                    GeoReport.project_id == project.id,
                    GeoReport.report_type == report_type,
                    GeoReport.period_start == period_start,
                    GeoReport.period_end == period_end,
                    GeoReport.format == "pdf",
                )
            ).scalars().first()

            if existing is not None:
                # 软删除的同周期报告占键：跳过，不复活、不重建
                if existing.is_deleted:
                    counts["deleted"] += 1
                    continue
                # 已完成：跳过，不重复投递
                if existing.status == "completed":
                    counts["completed"] += 1
                    continue
                # 新鲜 generating：单报告 Actor 仍在执行，不重复投递。
                # 超时卡住的 generating：重新投递，由单报告 Actor 原子回收认领。
                if existing.status == "generating" and not is_stale_generating_report(
                    existing
                ):
                    continue
                # pending / failed / stale generating：复用并投递单报告 Actor
                try:
                    _dispatch_report(existing.id)
                    counts["reused"] += 1
                except Exception:  # noqa: BLE001
                    counts["enqueue_failed"] += 1
                    logger.exception(
                        "periodic enqueue failed report_id=%s", existing.id
                    )
                continue

            # 无既有报告 → 按页面 daily_latest scope 检查周期数据（左闭右开）
            scope = resolve_metric_scope(
                db,
                project.id,
                run_id=None,
                start_at=period_start,
                end_at=period_end,
                end_exclusive=True,
            )
            if not scope.run_ids or scope.anchor_run_id is None:
                counts["no_data"] += 1
                logger.info(
                    "periodic skip no_data project_id=%s report_type=%s",
                    project.id,
                    report_type,
                )
                continue

            report = GeoReport(
                project_id=project.id,
                run_id=None,
                status="pending",
                format="pdf",
                file_name=_periodic_file_name(report_type, period_start, period_end),
                relative_storage_path=None,
                report_type=report_type,
                period_start=period_start,
                period_end=period_end,
            )
            stamp_tenant_fields(report)
            db.add(report)
            try:
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
                # 并发下被别处先建：复用既有（若可用且未完成）
                other = db.execute(
                    select(GeoReport).where(
                        GeoReport.project_id == project.id,
                        GeoReport.report_type == report_type,
                        GeoReport.period_start == period_start,
                        GeoReport.period_end == period_end,
                        GeoReport.format == "pdf",
                    )
                ).scalars().first()
                if (
                    other is not None
                    and not other.is_deleted
                    and other.status != "completed"
                ):
                    try:
                        _dispatch_report(other.id)
                        counts["reused"] += 1
                    except Exception:  # noqa: BLE001
                        counts["enqueue_failed"] += 1
                continue
            db.refresh(report)
            try:
                _dispatch_report(report.id)
                counts["created"] += 1
            except Exception:  # noqa: BLE001
                counts["enqueue_failed"] += 1
                report.status = "failed"
                report.error_message = "周期报告入队失败"
                db.commit()

        logger.info("periodic batch report_type=%s counts=%s", report_type, counts)
        return counts
    finally:
        db.close()
