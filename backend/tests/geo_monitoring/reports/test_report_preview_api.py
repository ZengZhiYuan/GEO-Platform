"""运行级与周期级 HTML 报告预览接口测试。

覆盖：
- 预览返回 text/html; charset=utf-8 且包含结构化样式；
- 分析未完成时返回业务错误 40920；
- REPORT_PREVIEW_ENABLED=false 时返回预览关闭错误；
- 二期周期预览：媒体类型、Cache-Control、nosniff 与精确 CSP 契约；
- 周期预览按模板首选格式校验，单 Run structured 预览响应头保持原样。
"""

from __future__ import annotations

import pytest

from app.geo_monitoring.models import MonitorRun
from tests.geo_monitoring.agents.test_graph import _seed_run
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

# 2026-08-10 ~ 2026-08-17（Asia/Shanghai 自然周）
WEEK_START = "2026-08-09T16:00:00Z"
WEEK_END = "2026-08-16T16:00:00Z"

# 周期预览 CSP 契约（设计 §9）：自包含 HTML 的图表为内联 script + 内联 style，
# 必须显式放行 inline script/style；同时关闭一切外部加载与网络能力。
PERIODIC_PREVIEW_CSP = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; connect-src 'none'; font-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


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


def test_run_preview_headers_unchanged_by_periodic_hardening(client, analyzed_run):
    """设计非目标：单 Run structured 预览不引入周期预览的 CSP/nosniff，原响应头不回归。"""
    resp = client.get(f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports/preview")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"
    assert resp.headers["cache-control"] == "no-store"
    assert "content-security-policy" not in resp.headers
    assert "x-content-type-options" not in resp.headers


# ---------- 二期周期预览：HTML 契约（设计 §9） ----------


@pytest.fixture
def periodic_project(session_factory) -> dict:
    """二期周报项目种子（跨期 Run + 品牌/引用事实）。"""
    return seed_competitive_periodic_project(session_factory, report_type="weekly")


def _preview(client, project_id: int, *, template_code: str = "competitive_periodic_v2"):
    return client.post(
        f"/api/geo-monitoring/projects/{project_id}/reports/periodic/preview",
        json={
            "report_type": "weekly",
            "period_start": WEEK_START,
            "period_end": WEEK_END,
            "template_code": template_code,
        },
    )


def test_periodic_preview_returns_interactive_html_with_hardening_headers(
    client, periodic_project
):
    """周期预览：text/html; charset=utf-8 + no-store + nosniff + 精确 CSP，且内联交互保留。"""
    resp = _preview(client, periodic_project["project_id"])

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-security-policy"] == PERIODIC_PREVIEW_CSP
    # 预览在站内直接渲染，不作为附件下载
    assert "attachment" not in resp.headers.get("content-disposition", "")
    # 自包含交互：趋势 JSON 与 tooltip 容器必须仍在响应中（CSP 若收紧到
    # script-src 'none' / style-src 'none'，第 1.2 章图表脚本会被浏览器拒绝执行）
    assert 'id="trend-data"' in resp.text
    assert 'id="trend-tooltip"' in resp.text


def test_periodic_preview_validates_preferred_periodic_format(
    client, periodic_project, monkeypatch
):
    """预览按模板首选格式校验（html），而不是硬编码 pdf。"""
    from app.geo_monitoring.api import reports as reports_api
    from app.geo_monitoring.reports.template_registry import (
        preferred_periodic_format,
    )

    validated: list[tuple[str, str, str]] = []
    real_validate = reports_api.validate_template_for_report

    def spy(template_code: str, report_type: str, fmt: str) -> None:
        validated.append((template_code, report_type, fmt))
        real_validate(template_code, report_type, fmt)

    monkeypatch.setattr(reports_api, "validate_template_for_report", spy)

    resp = _preview(client, periodic_project["project_id"])

    assert resp.status_code == 200
    assert preferred_periodic_format("competitive_periodic_v2") == "html"
    assert validated == [("competitive_periodic_v2", "weekly", "html")]
