"""项目报告中心 API 测试：分页 / 筛选 / 周期相交 / 新字段 / 租户校验。"""

from __future__ import annotations

from datetime import datetime, timezone

import app.geo_monitoring.reports.storage  # noqa: F401
from app.geo_monitoring.reports.storage import GeoReport
from tests.geo_monitoring.reports.conftest import _insert_report

WEEKLY_START = datetime(2026, 7, 19, 16, 0, 0, tzinfo=timezone.utc)
WEEKLY_END = datetime(2026, 7, 26, 16, 0, 0, tzinfo=timezone.utc)
MONTHLY_START = datetime(2026, 6, 30, 16, 0, 0, tzinfo=timezone.utc)
MONTHLY_END = datetime(2026, 7, 31, 16, 0, 0, tzinfo=timezone.utc)


def _seed_reports(session_factory, project_id, run_id):
    with session_factory() as db:
        _insert_report(
            db, project_id=project_id, run_id=run_id, report_id=100,
            fmt="pdf", status="completed", report_type="single_run",
        )
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=101, fmt="pdf",
            status="completed", report_type="weekly",
            period_start=WEEKLY_START, period_end=WEEKLY_END, oss_id="OSS-W",
        )
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=102, fmt="pdf",
            status="completed", report_type="monthly",
            period_start=MONTHLY_START, period_end=MONTHLY_END, oss_id="OSS-M",
        )
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=103, fmt="pdf",
            status="pending", report_type="yearly",
            period_start=datetime(2025, 12, 31, 16, 0, 0, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, 16, 0, 0, tzinfo=timezone.utc),
        )


def test_list_project_reports_defaults_to_completed_only(
    client, session_factory, project_id, analyzed_run
):
    """报告中心默认只返回 status=completed，不展示 pending/generating/failed。"""
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    resp = client.get(f"/api/geo-monitoring/projects/{project_id}/reports")
    body = resp.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert body["data"]["total"] == 3
    assert {item["status"] for item in items} == {"completed"}
    by_type = {item["report_type"]: item for item in items}
    assert set(by_type) == {"single_run", "weekly", "monthly"}
    weekly = by_type["weekly"]
    assert weekly["run_id"] is None
    assert weekly["period_start"] == "2026-07-19T16:00:00Z"
    assert weekly["period_end"] == "2026-07-26T16:00:00Z"
    assert weekly["oss_id"] == "OSS-W"
    assert weekly["relative_storage_path"] is None


def test_filter_by_report_type_and_status(client, session_factory, project_id, analyzed_run):
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"report_type": "weekly"},
    )
    items = resp.json()["data"]["items"]
    assert len(items) == 1 and items[0]["report_type"] == "weekly"

    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"status": "pending"},
    )
    items = resp.json()["data"]["items"]
    assert len(items) == 1 and items[0]["status"] == "pending"
    assert items[0]["report_type"] == "yearly"


def test_filter_by_keyword_fuzzy_matches_file_name(
    client, session_factory, project_id, analyzed_run
):
    with session_factory() as db:
        _insert_report(
            db,
            project_id=project_id,
            run_id=None,
            report_id=201,
            fmt="pdf",
            status="completed",
            report_type="weekly",
            period_start=WEEKLY_START,
            period_end=WEEKLY_END,
            oss_id="OSS-W",
        )
        weekly = db.get(GeoReport, 201)
        weekly.file_name = "宋城千古情 2026 年第 30 周综合监测分析报告"
        _insert_report(
            db,
            project_id=project_id,
            run_id=None,
            report_id=202,
            fmt="pdf",
            status="completed",
            report_type="monthly",
            period_start=MONTHLY_START,
            period_end=MONTHLY_END,
        )
        monthly = db.get(GeoReport, 202)
        monthly.file_name = "宋城千古情 2026 年 7 月综合监测分析报告"
        db.commit()

    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"keyword": "第 30 周"},
    )
    body = resp.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert len(items) == 1
    assert items[0]["report_type"] == "weekly"
    assert "第 30 周" in items[0]["file_name"]

    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"keyword": "千古情"},
    )
    assert resp.json()["data"]["total"] == 2


def test_filter_by_keyword_treats_percent_and_underscore_literally(
    client, session_factory, project_id, analyzed_run
):
    with session_factory() as db:
        _insert_report(
            db,
            project_id=project_id,
            run_id=None,
            report_id=301,
            fmt="pdf",
            status="completed",
            report_type="weekly",
            period_start=WEEKLY_START,
            period_end=WEEKLY_END,
        )
        literal = db.get(GeoReport, 301)
        literal.file_name = "品牌A_测试%报告"
        _insert_report(
            db,
            project_id=project_id,
            run_id=None,
            report_id=302,
            fmt="pdf",
            status="completed",
            report_type="monthly",
            period_start=MONTHLY_START,
            period_end=MONTHLY_END,
        )
        # 不含字面 A_ / 测试%，但会被未转义的 LIKE 通配符误命中
        wildcard_bait = db.get(GeoReport, 302)
        wildcard_bait.file_name = "品牌ABC任意报告"
        db.commit()

    # 未转义时 "%A_%" 会匹配 "ABC"；转义后只应命中含字面 "A_" 的标题
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"keyword": "A_"},
    )
    items = resp.json()["data"]["items"]
    assert [item["id"] for item in items] == [301]

    # 未转义时 "%测试%%" 过宽；转义后要求字面百分号
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"keyword": "测试%"},
    )
    items = resp.json()["data"]["items"]
    assert [item["id"] for item in items] == [301]


def test_time_filter_returns_only_periodic_with_overlap(client, session_factory, project_id, analyzed_run):
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    # 时间边界 → 只返回周期报告；single_run 不参与
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"start_at": "2026-07-25T00:00:00Z", "end_at": "2026-07-26T00:00:00Z"},
    )
    items = resp.json()["data"]["items"]
    types = {item["report_type"] for item in items}
    assert "single_run" not in types
    # weekly [7-20,7-27) 与 [7-25,7-26) 相交；monthly [7-1,8-1) 也相交
    assert types == {"weekly", "monthly"}


def test_time_filter_excludes_non_overlapping_period(client, session_factory, project_id, analyzed_run):
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    # weekly 周期结束于 7-27，start_at=7-28 与之不相交
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"start_at": "2026-07-28T00:00:00Z", "end_at": "2026-07-29T00:00:00Z"},
    )
    items = resp.json()["data"]["items"]
    types = {item["report_type"] for item in items}
    assert "weekly" not in types
    assert types == {"monthly"}  # monthly [7-1,8-1) 仍与该区间相交


def test_pagination(client, session_factory, project_id, analyzed_run):
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"page": 1, "page_size": 2},
    )
    data = resp.json()["data"]
    assert data["page"] == 1 and data["page_size"] == 2
    assert data["total"] == 3
    assert len(data["items"]) == 2


def test_unknown_project_rejected(client):
    resp = client.get("/api/geo-monitoring/projects/99999999/reports")
    body = resp.json()
    assert body["code"] != 0  # 监测项目不存在 / 租户校验失败
