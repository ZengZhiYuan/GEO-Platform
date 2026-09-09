"""周期报告手动触发服务测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.reports.storage import GeoReport
from app.worker.actors import report as report_actor

WEEKLY_START = datetime(2026, 7, 19, 16, 0, 0, tzinfo=timezone.utc)
WEEKLY_END = datetime(2026, 7, 26, 16, 0, 0, tzinfo=timezone.utc)


def _put_run_in_period(db, run_id, when):
    db.get(MonitorRun, run_id).completed_at = when
    db.commit()


def test_manual_periodic_trigger_creates_weekly_report_and_dispatches(
    db, analyzed_run
):
    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        trigger_periodic_report_for_project,
    )

    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    sent_report_ids: list[int] = []
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=WEEKLY_START,
        period_end=WEEKLY_END,
        enqueue=True,
    )

    result = trigger_periodic_report_for_project(
        db,
        analyzed_run["project_id"],
        request,
        dispatch_report=sent_report_ids.append,
    )

    assert result.action == "created"
    assert result.report is not None
    assert sent_report_ids == [result.report.id]
    row = db.get(GeoReport, result.report.id)
    assert row.project_id == analyzed_run["project_id"]
    assert row.run_id is None
    assert row.report_type == "weekly"
    assert row.status == "pending"
    assert row.format == "pdf"
    assert row.relative_storage_path is None
    # SQLite 不保留 tzinfo；PostgreSQL 映射为 timestamptz。
    assert row.period_start == WEEKLY_START.replace(tzinfo=None)
    assert row.period_end == WEEKLY_END.replace(tzinfo=None)
    assert row.file_name == "目标品牌 2026 年第 30 周综合监测分析报告.pdf"


def test_periodic_file_name_formats_by_report_type():
    from app.geo_monitoring.reports.periodic_service import periodic_file_name

    brand = "宋城千古情"
    assert periodic_file_name(
        "weekly",
        datetime(2026, 7, 12, 16, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 19, 16, 0, 0, tzinfo=timezone.utc),
        brand_name=brand,
    ) == "宋城千古情 2026 年第 29 周综合监测分析报告.pdf"
    assert periodic_file_name(
        "monthly",
        datetime(2026, 5, 31, 16, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 6, 30, 16, 0, 0, tzinfo=timezone.utc),
        brand_name=brand,
    ) == "宋城千古情 2026 年 6 月综合监测分析报告.pdf"
    assert periodic_file_name(
        "quarterly",
        datetime(2026, 3, 31, 16, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 6, 30, 16, 0, 0, tzinfo=timezone.utc),
        brand_name=brand,
    ) == "宋城千古情 2026 年第二季度综合监测分析报告.pdf"
    assert periodic_file_name(
        "yearly",
        datetime(2025, 12, 31, 16, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 31, 16, 0, 0, tzinfo=timezone.utc),
        brand_name=brand,
    ) == "宋城千古情 2026 年全年综合监测分析报告.pdf"


def test_periodic_file_name_truncates_long_brand_within_db_limit():
    from app.geo_monitoring.reports.periodic_service import (
        PERIODIC_FILE_NAME_MAX_LEN,
        periodic_file_name,
    )

    brand = "品" * 255
    name = periodic_file_name(
        "weekly",
        datetime(2026, 7, 20, 0, 0, 0),
        datetime(2026, 7, 27, 0, 0, 0),
        brand_name=brand,
    )
    assert len(name) <= PERIODIC_FILE_NAME_MAX_LEN
    assert name.endswith("年第 30 周综合监测分析报告.pdf")
    assert "2026" in name


def test_manual_periodic_trigger_reuses_pending_report(db, analyzed_run):
    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        trigger_periodic_report_for_project,
    )

    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    sent_report_ids: list[int] = []
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=WEEKLY_START,
        period_end=WEEKLY_END,
    )
    first = trigger_periodic_report_for_project(
        db, analyzed_run["project_id"], request, dispatch_report=lambda _id: None
    )

    second = trigger_periodic_report_for_project(
        db, analyzed_run["project_id"], request, dispatch_report=sent_report_ids.append
    )

    assert second.action == "reused"
    assert second.report.id == first.report.id
    assert sent_report_ids == [first.report.id]


def test_manual_periodic_trigger_repairs_failed_legacy_pdf_name_before_dispatch(
    db, analyzed_run
):
    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        trigger_periodic_report_for_project,
    )

    legacy = GeoReport(
        project_id=analyzed_run["project_id"],
        run_id=None,
        status="failed",
        format="pdf",
        file_name="目标品牌 2026 年第 30 周综合监测分析报告",
        relative_storage_path=None,
        report_type="weekly",
        period_start=WEEKLY_START,
        period_end=WEEKLY_END,
    )
    db.add(legacy)
    db.commit()

    sent_report_ids: list[int] = []
    result = trigger_periodic_report_for_project(
        db,
        analyzed_run["project_id"],
        PeriodicReportTriggerRequest(
            report_type="weekly",
            period_start=WEEKLY_START,
            period_end=WEEKLY_END,
        ),
        dispatch_report=sent_report_ids.append,
    )

    assert result.action == "reused"
    assert sent_report_ids == [legacy.id]
    db.refresh(legacy)
    assert legacy.file_name == "目标品牌 2026 年第 30 周综合监测分析报告.pdf"


def test_manual_periodic_trigger_rejects_non_natural_week(db, analyzed_run):
    from app.core.exceptions import BusinessException
    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        trigger_periodic_report_for_project,
    )

    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 16, 0, 0, tzinfo=timezone.utc),
        period_end=datetime(2026, 7, 27, 16, 0, 0, tzinfo=timezone.utc),
    )

    with pytest.raises(BusinessException) as exc:
        trigger_periodic_report_for_project(
            db,
            analyzed_run["project_id"],
            request,
            dispatch_report=lambda _id: None,
        )

    assert exc.value.code == 40060
    assert "非法自然周期边界" in exc.value.message


