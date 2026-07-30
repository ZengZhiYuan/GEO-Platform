"""项目报告中心 API 测试：分页 / 筛选 / 周期相交 / 新字段 / 租户校验。"""

from __future__ import annotations

from datetime import datetime

import app.geo_monitoring.reports.storage  # noqa: F401
from app.geo_monitoring.reports.storage import GeoReport
from tests.geo_monitoring.reports.conftest import _insert_report

WEEKLY_START = datetime(2026, 7, 20, 0, 0, 0)
WEEKLY_END = datetime(2026, 7, 27, 0, 0, 0)
MONTHLY_START = datetime(2026, 7, 1, 0, 0, 0)
MONTHLY_END = datetime(2026, 8, 1, 0, 0, 0)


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
            status="pending", report_type="monthly",
            period_start=MONTHLY_START, period_end=MONTHLY_END,
        )


def test_list_project_reports_returns_all_with_new_fields(
    client, session_factory, project_id, analyzed_run
):
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    resp = client.get(f"/api/geo-monitoring/projects/{project_id}/reports")
    body = resp.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert body["data"]["total"] == 3
    by_type = {item["report_type"]: item for item in items}
    assert set(by_type) == {"single_run", "weekly", "monthly"}
    weekly = by_type["weekly"]
    assert weekly["run_id"] is None
    assert weekly["period_start"] == WEEKLY_START.isoformat()
    assert weekly["period_end"] == WEEKLY_END.isoformat()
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


def test_time_filter_returns_only_periodic_with_overlap(client, session_factory, project_id, analyzed_run):
    _seed_reports(session_factory, project_id, analyzed_run["run_id"])
    # 时间边界 → 只返回周期报告；single_run 不参与
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"start_at": "2026-07-25T00:00:00", "end_at": "2026-07-26T00:00:00"},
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
        params={"start_at": "2026-07-28T00:00:00", "end_at": "2026-07-29T00:00:00"},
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
