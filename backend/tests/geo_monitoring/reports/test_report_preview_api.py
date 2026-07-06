"""运行级 HTML 报告预览接口测试。

覆盖：
- 预览返回 text/html; charset=utf-8 且包含结构化样式；
- 分析未完成时返回业务错误 40920；
- REPORT_PREVIEW_ENABLED=false 时返回预览关闭错误。
"""

from __future__ import annotations

import pytest

from app.geo_monitoring.models import MonitorRun
from tests.geo_monitoring.agents.test_graph import _seed_run


@pytest.fixture
def unfinished_run(session_factory):
    """种子一个未执行分析的运行，analysis_status 不在完成态。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "pending"
        db.commit()
    return seeded


def test_preview_run_report_returns_html(client, analyzed_run):
    resp = client.get(f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports/preview")

    assert resp.status_code == 200
    content_type = resp.headers["content-type"]
    assert "text/html" in content_type
    assert "charset=utf-8" in content_type
    html = resp.text
    # 结构化 HTML 样式类与核心模块
    assert "report-page" in html
    assert "kpi-grid" in html
    assert "报告简介" in html
    assert "优化建议" in html
    # 预览不缓存
    assert resp.headers.get("cache-control") == "no-store"


def test_preview_rejects_unfinished_analysis(client, unfinished_run):
    resp = client.get(
        f"/api/geo-monitoring/runs/{unfinished_run['run_id']}/reports/preview"
    )

    body = resp.json()
    assert body["code"] == 40920
    assert resp.status_code == 409


def test_preview_rejects_unknown_run(client):
    resp = client.get("/api/geo-monitoring/runs/999999/reports/preview")
    body = resp.json()
    # 复用 get_run：运行不存在
    assert body["code"] == 40400


def test_preview_rejects_unknown_template(client, analyzed_run):
    resp = client.get(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports/preview?template=legacy"
    )
    body = resp.json()
    # 第一阶段仅支持 structured
    assert body["code"] == 40060
    assert resp.status_code == 400


def test_preview_disabled_by_config(client, analyzed_run, monkeypatch):
    monkeypatch.setenv("REPORT_PREVIEW_ENABLED", "false")
    from app.core.config import get_settings

    get_settings.cache_clear()

    resp = client.get(f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports/preview")
    body = resp.json()
    assert body["code"] == 40320
    assert resp.status_code == 403
