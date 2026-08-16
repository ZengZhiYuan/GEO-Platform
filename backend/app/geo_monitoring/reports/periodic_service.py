"""Shared periodic report creation service for scheduler and manual API."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_TIMEZONE,
    PERIODIC_REPORT_TYPES,
    is_natural_period,
)
from app.geo_monitoring.reports.storage import GeoReport, is_stale_generating_report
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields

logger = logging.getLogger(__name__)

_ENQUEUE_FAILED_MESSAGE = "周期报告入队失败"
_QUARTER_LABELS = {1: "第一", 2: "第二", 3: "第三", 4: "第四"}
# 与 GeoReport.file_name = String(255) 对齐，避免长品牌名在生产库插入失败。
PERIODIC_FILE_NAME_MAX_LEN = 255
_PDF_EXTENSION = ".pdf"


@dataclass(frozen=True)
class PeriodicReportTriggerRequest:
    report_type: str
    period_start: datetime
    period_end: datetime
    enqueue: bool = True


@dataclass(frozen=True)
class PeriodicReportTriggerResult:
    project_id: int
    action: str
    report: GeoReport | None
    enqueue_failed: bool = False
    error_message: str | None = None


def _fit_file_name(brand: str, period_suffix: str) -> str:
    """保留完整周期后缀，必要时截断品牌名前缀，保证总长不超过库字段上限。"""
    max_len = PERIODIC_FILE_NAME_MAX_LEN
    if len(period_suffix) >= max_len:
        return period_suffix[:max_len]
    brand_budget = max_len - len(period_suffix)
    return f"{brand[:brand_budget]}{period_suffix}"


def _ensure_pdf_extension(file_name: str) -> str:
    """为历史周期 PDF 文件名补齐扩展名，且不超过数据库字段上限。"""
    if file_name.lower().endswith(_PDF_EXTENSION):
        return file_name
    return f"{file_name[: PERIODIC_FILE_NAME_MAX_LEN - len(_PDF_EXTENSION)]}{_PDF_EXTENSION}"


def periodic_file_name(
    report_type: str,
    period_start: datetime,
    period_end: datetime,
    *,
    brand_name: str,
) -> str:
    """按周期类型生成报告展示名（写入 ``GeoReport.file_name``）。"""
    brand = (brand_name or "").strip() or "未命名品牌"
    local_start = (
        period_start.astimezone(ZoneInfo(PERIODIC_REPORT_TIMEZONE))
        if period_start.tzinfo
        else period_start
    )
    if report_type == "weekly":
        iso_year, iso_week, _ = local_start.isocalendar()
        return _fit_file_name(
            brand, f" {iso_year} 年第 {iso_week} 周综合监测分析报告.pdf"
        )
    if report_type == "monthly":
        return _fit_file_name(
            brand, f" {local_start.year} 年 {local_start.month} 月综合监测分析报告.pdf"
        )
    if report_type == "quarterly":
        quarter = (local_start.month - 1) // 3 + 1
        return _fit_file_name(
            brand,
            f" {local_start.year} 年{_QUARTER_LABELS[quarter]}季度综合监测分析报告.pdf",
        )
    if report_type == "yearly":
        return _fit_file_name(
            brand, f" {local_start.year} 年全年综合监测分析报告.pdf"
        )
    raise BusinessException(message=f"非法周期类型: {report_type}", code=40060)


def _repair_existing_periodic_pdf_file_name(db: Session, report: GeoReport) -> None:
    """在重试旧失败周期 PDF 前持久化其缺失的扩展名。"""
    if report.format != "pdf":
        return
    repaired_name = _ensure_pdf_extension(report.file_name)
    if repaired_name == report.file_name:
        return
    report.file_name = repaired_name
    db.commit()


def _resolve_target_brand_name(db: Session, project_id: int) -> str:
    from app.geo_monitoring.models import Brand, MonitorProject

    target = db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalars().first()
    if target is not None and target.brand_name and target.brand_name.strip():
        return target.brand_name.strip()
    project = db.get(MonitorProject, project_id)
    if project is not None and project.project_name and project.project_name.strip():
        return project.project_name.strip()
    return "未命名品牌"


def _validate_period_request(request: PeriodicReportTriggerRequest) -> None:
    if request.report_type not in PERIODIC_REPORT_TYPES:
        raise BusinessException(message=f"非法周期类型: {request.report_type}", code=40060)
    if not is_natural_period(request.report_type, request.period_start, request.period_end):
        raise BusinessException(message="非法自然周期边界", code=40060)


def _find_existing_report(
    db: Session,
    *,
    project_id: int,
    request: PeriodicReportTriggerRequest,
) -> GeoReport | None:
    return db.execute(
        select(GeoReport).where(
            GeoReport.project_id == project_id,
            GeoReport.report_type == request.report_type,
            GeoReport.period_start == request.period_start,
            GeoReport.period_end == request.period_end,
            GeoReport.format == "pdf",
        )
    ).scalars().first()


def _dispatch_if_requested(
    db: Session,
    report: GeoReport,
    *,
    request: PeriodicReportTriggerRequest,
    dispatch_report: Callable[[int], None],
) -> tuple[bool, str | None]:
    if not request.enqueue:
        return False, None
    try:
        dispatch_report(report.id)
    except Exception:  # noqa: BLE001
        # 客户端只回固定文案；异常细节仅写服务端日志，避免泄露内部地址/连接信息。
        logger.exception(
            "periodic enqueue failed report_id=%s", report.id
        )
        report.status = "failed"
        report.error_message = _ENQUEUE_FAILED_MESSAGE
        db.commit()
        return True, _ENQUEUE_FAILED_MESSAGE
    return False, None


def trigger_periodic_report_for_project(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportTriggerResult:
    _validate_period_request(request)
    existing = _find_existing_report(db, project_id=project_id, request=request)
    if existing is not None:
        if existing.is_deleted:
            return PeriodicReportTriggerResult(project_id, "deleted", None)
        if existing.status == "completed":
            return PeriodicReportTriggerResult(project_id, "completed", existing)
        if existing.status == "generating" and not is_stale_generating_report(existing):
            return PeriodicReportTriggerResult(project_id, "generating", existing)
        _repair_existing_periodic_pdf_file_name(db, existing)
        enqueue_failed, error_message = _dispatch_if_requested(
            db, existing, request=request, dispatch_report=dispatch_report
        )
        return PeriodicReportTriggerResult(
            project_id,
            "reused",
            existing,
            enqueue_failed=enqueue_failed,
            error_message=error_message,
        )

    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=None,
        start_at=request.period_start,
        end_at=request.period_end,
        end_exclusive=True,
    )
    if not scope.run_ids or scope.anchor_run_id is None:
        return PeriodicReportTriggerResult(project_id, "no_data", None)

    report = GeoReport(
        project_id=project_id,
        run_id=None,
        status="pending",
        format="pdf",
        file_name=periodic_file_name(
            request.report_type,
            request.period_start,
            request.period_end,
            brand_name=_resolve_target_brand_name(db, project_id),
        ),
        relative_storage_path=None,
        report_type=request.report_type,
        period_start=request.period_start,
        period_end=request.period_end,
    )
    stamp_tenant_fields(report)
    db.add(report)
    try:
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        existing_after_race = _find_existing_report(
            db, project_id=project_id, request=request
        )
        if (
            existing_after_race is not None
            and not existing_after_race.is_deleted
            and existing_after_race.status != "completed"
        ):
            enqueue_failed, error_message = _dispatch_if_requested(
                db,
                existing_after_race,
                request=request,
                dispatch_report=dispatch_report,
            )
            return PeriodicReportTriggerResult(
                project_id,
                "reused",
                existing_after_race,
                enqueue_failed=enqueue_failed,
                error_message=error_message,
            )
        raise
    db.refresh(report)
    enqueue_failed, error_message = _dispatch_if_requested(
        db, report, request=request, dispatch_report=dispatch_report
    )
    return PeriodicReportTriggerResult(
        project_id,
        "created",
        report,
        enqueue_failed=enqueue_failed,
        error_message=error_message,
    )


@dataclass
class PeriodicReportBatchResult:
    scanned: int = 0
    no_data: int = 0
    created: int = 0
    reused: int = 0
    completed: int = 0
    deleted: int = 0
    enqueue_failed: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "scanned": self.scanned,
            "no_data": self.no_data,
            "created": self.created,
            "reused": self.reused,
            "completed": self.completed,
            "deleted": self.deleted,
            "enqueue_failed": self.enqueue_failed,
        }


def run_periodic_report_batch_for_all_projects(
    db: Session,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportBatchResult:
    from app.geo_monitoring.models import MonitorProject

    _validate_period_request(request)
    result = PeriodicReportBatchResult()
    projects = list(
        db.execute(
            select(MonitorProject).where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
            )
        ).scalars().all()
    )
    for project in projects:
        result.scanned += 1
        item = trigger_periodic_report_for_project(
            db, project.id, request, dispatch_report=dispatch_report
        )
        if item.action == "no_data":
            result.no_data += 1
        elif item.action == "created":
            result.created += 1
        elif item.action == "reused":
            result.reused += 1
        elif item.action == "completed":
            result.completed += 1
        elif item.action == "deleted":
            result.deleted += 1
        if item.enqueue_failed:
            result.enqueue_failed += 1
    return result
