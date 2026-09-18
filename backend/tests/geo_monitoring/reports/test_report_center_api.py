"""项目报告中心 API 测试：分页 / 筛选 / 周期相交 / 新字段 / 版本范围 / 租户校验。"""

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


# ---------- 版本字段与 version_scope ----------


def _seed_generation_versions(session_factory, project_id, run_id):
    """同逻辑周期写入 gen1（completed）与 gen2（pending）两个版本。"""
    with session_factory() as db:
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=201, fmt="pdf",
            status="completed", report_type="weekly", template_code="competitive_periodic_v2",
            period_start=WEEKLY_START, period_end=WEEKLY_END, oss_id="OSS-G1",
            generation_no=1,
        )
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=202, fmt="pdf",
            status="pending", report_type="weekly", template_code="competitive_periodic_v2",
            period_start=WEEKLY_START, period_end=WEEKLY_END,
            generation_no=2, supersedes_report_id=201,
        )


def test_report_payload_includes_generation_fields(
    client, session_factory, project_id, analyzed_run
):
    """报告对象在列表响应中含 generation_no / supersedes_report_id / is_latest。"""
    _seed_generation_versions(session_factory, project_id, analyzed_run["run_id"])
    with session_factory() as db:
        db.get(GeoReport, 202).status = "completed"
        db.commit()
    resp = client.get(f"/api/geo-monitoring/projects/{project_id}/reports")
    items = resp.json()["data"]["items"]
    by_id = {item["id"]: item for item in items}
    assert set(by_id) == {201, 202}
    gen1 = by_id[201]
    gen2 = by_id[202]
    assert gen1["generation_no"] == 1
    assert gen1["supersedes_report_id"] is None
    assert gen1["is_latest"] is False
    assert gen2["generation_no"] == 2
    assert gen2["supersedes_report_id"] == 201
    assert gen2["is_latest"] is True


def test_version_scope_all_defaults_and_latest(
    client, session_factory, project_id, analyzed_run
):
    """默认 version_scope=all 返回全部版本；latest 只返回每逻辑周期最新版本。"""
    _seed_generation_versions(session_factory, project_id, analyzed_run["run_id"])
    resp = client.get(f"/api/geo-monitoring/projects/{project_id}/reports")
    data = resp.json()["data"]
    # 默认 all + status=completed：gen2 pending 被筛选掉，只留 gen1
    assert data["total"] == 1
    assert [item["id"] for item in data["items"]] == [201]
    # 显式 all 等价默认（version_scope 参数本身不改变筛选）
    resp_all = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "all", "status": "pending"},
    )
    data_all = resp_all.json()["data"]
    assert data_all["total"] == 1
    assert [item["id"] for item in data_all["items"]] == [202]
    # latest：每逻辑周期只留 generation_no 最大的未删除版本
    resp_latest = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "latest", "status": "pending"},
    )
    data_latest = resp_latest.json()["data"]
    assert data_latest["total"] == 1
    assert [item["id"] for item in data_latest["items"]] == [202]
    assert data_latest["items"][0]["is_latest"] is True


def test_version_scope_latest_applies_filters_before_dedup(
    client, session_factory, project_id, analyzed_run
):
    """status 等筛选先执行，latest 再按逻辑周期归并：gen2 未完成时仍返回 gen1。"""
    _seed_generation_versions(session_factory, project_id, analyzed_run["run_id"])
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "latest"},  # 默认 status=completed
    )
    data = resp.json()["data"]
    assert data["total"] == 1
    assert [item["id"] for item in data["items"]] == [201]  # gen2 pending 被筛选掉
    assert data["items"][0]["is_latest"] is True
    # gen2 完成后，latest + completed 切换为最新版本
    with session_factory() as db:
        db.get(GeoReport, 202).status = "completed"
        db.commit()
    resp2 = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "latest"},
    )
    data2 = resp2.json()["data"]
    assert data2["total"] == 1
    assert [item["id"] for item in data2["items"]] == [202]


def test_version_scope_invalid_value_rejected(client, project_id):
    """version_scope 不是 all/latest 时按既有 Pydantic 校验格式拒绝。"""
    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "bogus"},
    )
    body = resp.json()
    assert body["code"] == 422
    assert body["message"] == "参数校验失败"


def test_report_payload_omits_llm_audit_fields(
    client, session_factory, project_id, analyzed_run
):
    """响应不输出 report_llm_* 内部审计字段。"""
    with session_factory() as db:
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=301, fmt="pdf",
            status="completed", report_type="weekly",
            period_start=WEEKLY_START, period_end=WEEKLY_END, oss_id="OSS-LLM",
        )
        report = db.get(GeoReport, 301)
        report.report_llm_input_snapshot = {"schema_version": "1.0"}
        report.report_llm_result_json = {"overall_analysis": "内部结论"}
        report.report_llm_model = "internal-model"
        db.commit()
    resp = client.get(f"/api/geo-monitoring/projects/{project_id}/reports")
    item = resp.json()["data"]["items"][0]
    for key in (
        "report_llm_input_snapshot",
        "report_llm_input_hash",
        "report_llm_schema_version",
        "report_llm_result_json",
        "report_llm_model",
        "report_llm_generated_at",
    ):
        assert key not in item


# ---------- 跨格式版本链：历史 PDF + 新 HTML ----------

_PDF_FILE_NAME = "目标品牌 2026 年第 30 周品牌竞争分析报告（第 1 版）.pdf"
_HTML_FILE_NAME = "目标品牌 2026 年第 30 周品牌竞争分析报告(2).html"


def _seed_pdf_then_html_chain(session_factory, project_id):
    """同一逻辑周期（template_code + 周期）：gen1 历史 PDF → gen2 新 HTML，均为 completed。"""
    with session_factory() as db:
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=401, fmt="pdf",
            status="completed", report_type="weekly",
            template_code="competitive_periodic_v2",
            period_start=WEEKLY_START, period_end=WEEKLY_END,
            oss_id="OSS-G1", generation_no=1,
        )
        db.get(GeoReport, 401).file_name = _PDF_FILE_NAME
        _insert_report(
            db, project_id=project_id, run_id=None, report_id=402, fmt="html",
            status="completed", report_type="weekly",
            template_code="competitive_periodic_v2",
            period_start=WEEKLY_START, period_end=WEEKLY_END,
            oss_id="OSS-G2", generation_no=2, supersedes_report_id=401,
        )
        db.get(GeoReport, 402).file_name = _HTML_FILE_NAME
        db.commit()


def test_version_scope_latest_returns_cross_format_highest_generation(
    client, session_factory, project_id
):
    """latest 只返回跨格式版本链上 generation_no 最大的未删除版本（新 HTML，而非历史 PDF）。"""
    _seed_pdf_then_html_chain(session_factory, project_id)

    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "latest", "template_code": "competitive_periodic_v2"},
    )
    data = resp.json()["data"]

    assert data["total"] == 1
    [item] = data["items"]
    assert item["id"] == 402
    assert item["generation_no"] == 2
    assert item["format"] == "html"
    assert item["file_name"] == _HTML_FILE_NAME
    assert item["is_latest"] is True


def test_version_scope_all_returns_full_pdf_and_html_history_with_real_fields(
    client, session_factory, project_id
):
    """all 返回 PDF + HTML 全历史，每行保留自身真实格式/名称/状态/生成序号。"""
    _seed_pdf_then_html_chain(session_factory, project_id)

    resp = client.get(
        f"/api/geo-monitoring/projects/{project_id}/reports",
        params={"version_scope": "all", "template_code": "competitive_periodic_v2"},
    )
    data = resp.json()["data"]

    assert data["total"] == 2
    # 按 generation 降序返回（新版本在前）
    assert [item["generation_no"] for item in data["items"]] == [2, 1]
    by_id = {item["id"]: item for item in data["items"]}
    assert set(by_id) == {401, 402}

    pdf = by_id[401]
    assert pdf["format"] == "pdf"
    assert pdf["file_name"] == _PDF_FILE_NAME
    assert pdf["status"] == "completed"
    assert pdf["generation_no"] == 1
    assert pdf["is_latest"] is False

    html = by_id[402]
    assert html["format"] == "html"
    assert html["file_name"] == _HTML_FILE_NAME
    assert html["status"] == "completed"
    assert html["generation_no"] == 2
    assert html["is_latest"] is True
    # HTML 行保留可预览/可下载所需标识：真实 id 与 format 决定下载媒体类型
    assert html["id"] == 402
    assert html["oss_id"] == "OSS-G2"
