"""周期报告批次 Actor 测试。"""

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


def test_no_data_project_skipped_not_created(db, analyzed_run, monkeypatch):
    # 将 run 移出本周周期 → 周期内无可用数据
    _put_run_in_period(db, analyzed_run["run_id"], datetime(2020, 1, 1, 0, 0, 0))
    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda rid: sent.append(rid))
    result = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert result["created"] == 0
    assert result["no_data"] >= 1
    assert sent == []


def test_idempotent_create_and_dispatch(db, analyzed_run, monkeypatch):
    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda rid: sent.append(rid))

    r1 = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert r1["created"] == 1
    assert len(sent) == 1

    # 第二次：同周期已存在 pending 报告 → 复用并再次投递，不重建
    r2 = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert r2["created"] == 0
    assert r2["reused"] == 1
    assert len(sent) == 2

    # 数据库只有一条该周期的未删除报告
    rows = _weekly_rows(db, analyzed_run["project_id"])
    active = [r for r in rows if not r.is_deleted]
    assert len(active) == 1


def test_completed_report_skipped_not_redispatched(db, analyzed_run, monkeypatch):
    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    # 预置一条同周期已完成报告
    db.add(
        GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=None,
            status="completed",
            format="pdf",
            file_name="done.pdf",
            relative_storage_path=None,
            report_type="weekly",
            period_start=WEEKLY_START,
            period_end=WEEKLY_END,
            oss_id="OSS-DONE",
        )
    )
    db.commit()

    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda rid: sent.append(rid))
    result = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert result["created"] == 0
    assert result["completed"] >= 1
    assert sent == []


def test_generating_report_not_redispatched(db, analyzed_run, monkeypatch):
    """generating 报告（单报告 Actor 仍在执行）不重复投递，避免并发重复渲染/上传。"""
    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    db.add(
        GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=None,
            status="generating",
            format="pdf",
            file_name="inprogress.pdf",
            relative_storage_path=None,
            report_type="weekly",
            period_start=WEEKLY_START,
            period_end=WEEKLY_END,
        )
    )
    db.commit()

    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda rid: sent.append(rid))
    result = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert result["created"] == 0
    assert sent == []  # generating 不重复投递


def test_stale_generating_report_is_redispatched(db, analyzed_run, monkeypatch):
    """超时卡住的 generating 应被周期批次重新投递，避免永久跳过。"""
    from datetime import timedelta

    from app.core.timezone import now_store
    from app.geo_monitoring.reports.storage import REPORT_GENERATING_STALE_AFTER

    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    stuck = GeoReport(
        project_id=analyzed_run["project_id"],
        run_id=None,
        status="generating",
        format="pdf",
        file_name="stale.pdf",
        relative_storage_path=None,
        report_type="weekly",
        period_start=WEEKLY_START,
        period_end=WEEKLY_END,
    )
    db.add(stuck)
    db.commit()
    db.refresh(stuck)
    stuck.updated_at = now_store() - REPORT_GENERATING_STALE_AFTER - timedelta(seconds=1)
    db.commit()

    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda rid: sent.append(rid))
    result = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert result["created"] == 0
    assert result["reused"] == 1
    assert sent == [stuck.id]


def test_soft_deleted_report_not_revived(db, analyzed_run, monkeypatch):
    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    soft = GeoReport(
        project_id=analyzed_run["project_id"],
        run_id=None,
        status="completed",
        format="pdf",
        file_name="old.pdf",
        relative_storage_path=None,
        report_type="weekly",
        period_start=WEEKLY_START,
        period_end=WEEKLY_END,
        oss_id="OSS-OLD",
    )
    soft.is_deleted = True
    db.add(soft)
    db.commit()

    sent = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", lambda rid: sent.append(rid))
    result = report_actor.run_periodic_report_batch.fn(
        "weekly", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
    )
    assert result["created"] == 0
    assert result["deleted"] >= 1
    assert sent == []
    # 没有新建未删除的同周期报告（仅原软删除记录）
    rows = _weekly_rows(db, analyzed_run["project_id"])
    assert all(r.is_deleted for r in rows)


def _weekly_rows(db, project_id):
    from sqlalchemy import select

    return list(
        db.execute(
            select(GeoReport).where(
                GeoReport.project_id == project_id,
                GeoReport.report_type == "weekly",
                GeoReport.period_start == WEEKLY_START,
                GeoReport.period_end == WEEKLY_END,
            )
        ).scalars().all()
    )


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


def test_periodic_batch_service_returns_existing_count_shape(db, analyzed_run):
    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        run_periodic_report_batch_for_all_projects,
    )

    _put_run_in_period(db, analyzed_run["run_id"], datetime(2026, 7, 22, 12, 0, 0))
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=WEEKLY_START,
        period_end=WEEKLY_END,
    )

    result = run_periodic_report_batch_for_all_projects(
        db, request, dispatch_report=lambda _id: None
    )

    assert result.as_dict().keys() == {
        "scanned",
        "no_data",
        "created",
        "reused",
        "completed",
        "deleted",
        "enqueue_failed",
    }
    assert result.scanned >= 1
    assert result.created == 1


def test_invalid_natural_period_rejected(db, analyzed_run, monkeypatch):
    from app.core.exceptions import BusinessException

    with pytest.raises(BusinessException):
        report_actor.run_periodic_report_batch.fn(
            "weekly",
            datetime(2026, 7, 15, 0, 0, 0).isoformat(),  # 非自然周边界
            datetime(2026, 7, 27, 0, 0, 0).isoformat(),
        )


def test_invalid_report_type_rejected(db, analyzed_run):
    from app.core.exceptions import BusinessException

    with pytest.raises(BusinessException):
        report_actor.run_periodic_report_batch.fn(
            "daily", WEEKLY_START.isoformat(), WEEKLY_END.isoformat()
        )
