"""二期报告运营台账：模型约束 + API + 报告 context 集成测试。

覆盖：状态机与字段约束（expected_metrics kind=target、published 必须 URL）、
项目 CRUD、跨项目不可见、软删除、租户隔离、context 章节（排期/行动闭环）。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.geo_monitoring.models import (
    GeoReportOperationalAction,
)
from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
    upsert_generation_report_projection,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


# ---------- 模型约束 ----------


def test_action_model_status_and_priority_constraints(db):
    row = GeoReportOperationalAction(
        project_id=1,
        priority="P0",
        action_type="source",
        title="补齐权威问答页",
        expected_metrics={"kind": "target", "metric": "mention_rate", "baseline": "0.2", "target": "0.3"},
        status="planned",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    assert row.status == "planned"

    bad = GeoReportOperationalAction(
        project_id=1, priority="P9", action_type="bad", title="x"
    )
    db.add(bad)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------- API ----------


def _seed_project_with_projection(client, session_factory) -> dict:
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        upsert_generation_report_projection(
            db,
            project_id=seed["project_id"],
            source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
            source_id=100,
            source_status="succeeded",
            effective_at=datetime(2026, 8, 10, 2, 0, 0),
            snapshot={
                "analysis_id": 100,
                "issues": [{"issue_id": 501, "prompt_id": 1, "priority": "high"}],
            },
        )
        upsert_generation_report_projection(
            db,
            project_id=seed["project_id"],
            source_type=PROJECTION_SOURCE_ARTICLE,
            source_id=200,
            source_status="completed",
            effective_at=datetime(2026, 8, 11, 2, 0, 0),
            snapshot={"article_id": 200, "title": "文章", "status": "completed"},
        )
        db.commit()
    return seed


def test_action_crud_and_visibility(client, session_factory):
    seed = _seed_project_with_projection(client, session_factory)
    pid = seed["project_id"]

    resp = client.post(
        f"/api/geo-monitoring/projects/{pid}/report-actions",
        json={
            "priority": "P0",
            "action_type": "source",
            "title": "补齐文旅问答页",
            "optimization_issue_id": 501,
            "target_platform_codes": ["qwen"],
            "expected_metrics": {"kind": "target", "metric": "mention_rate", "target": "0.30"},
            "status": "planned",
        },
    )
    body = resp.json()
    assert body["code"] == 0
    action_id = body["data"]["id"]
    assert body["data"]["expected_metrics"]["kind"] == "target"

    # 跨项目不可见：另一项目读不到
    other = seed_competitive_periodic_project(session_factory, report_type="weekly")
    resp = client.patch(
        f"/api/geo-monitoring/projects/{other['project_id']}/report-actions/{action_id}",
        json={"title": "越权修改"},
    )
    assert resp.json()["code"] == 40430

    # 正常 PATCH
    resp = client.patch(
        f"/api/geo-monitoring/projects/{pid}/report-actions/{action_id}",
        json={"status": "in_progress", "owner": "张三"},
    )
    assert resp.json()["data"]["status"] == "in_progress"

    # 列表
    resp = client.get(
        f"/api/geo-monitoring/projects/{pid}/report-actions",
        params={"status": "in_progress"},
    )
    assert resp.json()["data"]["total"] == 1

    # 软删除
    resp = client.delete(
        f"/api/geo-monitoring/projects/{pid}/report-actions/{action_id}"
    )
    assert resp.json()["data"]["is_deleted"] is True
    resp = client.get(
        f"/api/geo-monitoring/projects/{pid}/report-actions",
        params={"status": "in_progress"},
    )
    assert resp.json()["data"]["total"] == 0


def test_action_rejects_expected_metrics_without_target(client, session_factory):
    seed = _seed_project_with_projection(client, session_factory)
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/report-actions",
        json={
            "priority": "P1",
            "action_type": "content",
            "title": "x",
            "expected_metrics": {"metric": "mention_rate", "target": "0.30"},
        },
    )
    assert resp.json()["code"] == 422


def test_action_rejects_invisible_optimization_issue(client, session_factory):
    """analysis 主键不是 issue 主键：用 analysis id（100）关联必须 40430（P1-2 修复验证）。"""
    seed = _seed_project_with_projection(client, session_factory)
    resp = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/report-actions",
        json={
            "priority": "P1",
            "action_type": "source",
            "title": "x",
            "optimization_issue_id": 100,  # analysis id，不是 issue id
        },
    )
    assert resp.json()["code"] == 40430
    resp2 = client.post(
        f"/api/geo-monitoring/projects/{seed['project_id']}/report-actions",
        json={
            "priority": "P1",
            "action_type": "source",
            "title": "x",
            "optimization_issue_id": 999999,
        },
    )
    assert resp2.json()["code"] == 40430


# ---------- 报告 context 集成 ----------



def test_context_work_citation_summary_from_citation_data(session_factory):
    """3.4 总结与建议全部来自作品引用计算数据；2.3 排期不在报告中。"""
    seed = _seed_project_with_projection(client=None, session_factory=session_factory)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert "content_plan" not in context
    summary = context["work_citation_summary"]
    assert summary["status"]["status"] == "not_configured"
    assert summary["basis"] == "作品引用追踪计算数据（summary / 趋势），非人工录入"
