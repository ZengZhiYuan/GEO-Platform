"""优化分析 P5：人工重跑 API 契约测试与 workbench issues 冷启动 ensure。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.models import OptimizationAnalysis
from app.geo_generate.repositories import optimization_analyses
from app.geo_generate.services import articles as article_service
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.optimization.analysis import run_analysis_pipeline
from tests.geo_generate.optimization_analysis_factories import (
    create_analysis,
    create_issue,
    seed_project_graph,
)


def _runs_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/optimization-analysis-runs"


def _count_analyses(db, *, project_id: int) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(OptimizationAnalysis)
            .where(
                OptimizationAnalysis.project_id == project_id,
                OptimizationAnalysis.is_deleted.is_(False),
            )
        ).scalar_one()
    )


def test_manual_run_creates_pending_and_dispatches(client, db, monkeypatch):
    """合法项目 → code=0，pending 批次入库，analyze.send 被调用。"""
    graph = seed_project_graph(db, project_name="manual-run-ok")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: sent.append(analysis_id),
    )

    response = client.post(_runs_url(project_id))
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "pending"
    assert isinstance(data["id"], int)
    assert data["period_start"]
    assert data["period_end"]

    db.expire_all()
    row = db.get(OptimizationAnalysis, data["id"])
    assert row is not None
    assert row.status == "pending"
    assert row.project_id == project_id
    assert row.monitor_run_ids == []
    assert sent == [data["id"]]


@pytest.mark.parametrize("status", ["pending", "running"])
def test_manual_run_rejects_when_in_progress(client, db, monkeypatch, status, caplog):
    """同项目已有 pending/running → HTTP 409 / code 40948，data 带回进行中任务。

    running 冲突与中文审计日志断言并入自服务级 test_optimization_analysis_manual_trigger。
    """
    graph = seed_project_graph(db, project_name=f"manual-run-conflict-{status}")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: None,
    )

    if status == "pending":
        first = client.post(_runs_url(project_id))
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["code"] == 0
        existing_id = first_body["data"]["id"]
    else:
        # running 态无 API 入口，直接构造批次行
        end = now_store()
        row = optimization_analyses.create_analysis(
            db,
            project_id=project_id,
            target_brand_id=graph["target_brand_id"],
            period_start=end - timedelta(days=7),
            period_end=end,
            monitor_run_ids=[],
            status="running",
            tenant_id=100,
        )
        existing_id = row.id
        db.commit()

    with caplog.at_level("WARNING"):
        second = client.post(_runs_url(project_id))
    assert second.status_code == 409
    body = second.json()
    assert body["code"] == 40948
    assert body["message"] == "优化分析任务执行中"
    assert body["data"] == {"id": existing_id, "status": status}
    assert _count_analyses(db, project_id=project_id) == 1
    assert any("[优化分析]" in r.message for r in caplog.records)


def test_manual_run_allows_after_terminal_status(client, db, monkeypatch, caplog):
    """先前批次已终态时，人工触发仍可新建（绕过周幂等）。"""
    graph = seed_project_graph(db, project_name="manual-run-after-done")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: None,
    )

    first = client.post(_runs_url(project_id)).json()
    assert first["code"] == 0
    row = db.get(OptimizationAnalysis, first["data"]["id"])
    assert row is not None
    row.status = "succeeded"
    db.commit()

    with caplog.at_level("INFO"):
        second = client.post(_runs_url(project_id)).json()
    assert second["code"] == 0
    assert second["data"]["id"] != first["data"]["id"]
    assert _count_analyses(db, project_id=project_id) == 2
    assert any("[优化分析]" in r.message for r in caplog.records)


def test_manual_run_allows_after_failed_status(client, db, monkeypatch):
    """前一批 failed 后立即可人工重试（绕过周幂等；并入自 manual_trigger）。"""
    graph = seed_project_graph(db, project_name="manual-run-after-failed")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: None,
    )

    first = client.post(_runs_url(project_id)).json()
    assert first["code"] == 0
    row = db.get(OptimizationAnalysis, first["data"]["id"])
    assert row is not None
    row.status = "failed"
    db.commit()

    second = client.post(_runs_url(project_id)).json()
    assert second["code"] == 0
    assert second["data"]["id"] != first["data"]["id"]
    assert _count_analyses(db, project_id=project_id) == 2


def test_manual_run_no_eligible_run_ends_failed(client, db, session_factory, monkeypatch):
    """无 eligible Run 时批次经 pipeline 收尾为 failed。"""
    graph = seed_project_graph(db, project_name="manual-run-no-run")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: None,
    )

    body = client.post(_runs_url(project_id)).json()
    assert body["code"] == 0
    analysis_id = body["data"]["id"]

    run_analysis_pipeline(session_factory, analysis_id)

    db.expire_all()
    row = db.get(OptimizationAnalysis, analysis_id)
    assert row is not None
    assert row.status == "failed"
    assert row.error_summary


def test_manual_run_rejects_cross_tenant(db, tenant_b_client, monkeypatch):
    """跨租户访问 → 40400。"""
    graph = seed_project_graph(db, project_name="manual-run-tenant-a")
    graph["project"].tenant_id = 100
    db.commit()

    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: None,
    )

    response = tenant_b_client.post(_runs_url(graph["project_id"]))
    assert response.status_code == 200
    assert response.json()["code"] == 40400
    assert _count_analyses(db, project_id=graph["project_id"]) == 0


def test_manual_run_broker_unavailable_does_not_create_batch(client, db, monkeypatch):
    """broker 不可用 → 50343，不建批次。"""
    graph = seed_project_graph(db, project_name="manual-run-broker")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    def _raise_unavailable() -> None:
        raise BusinessException(
            message="生成分发器不可用", code=50343, status_code=503
        )

    monkeypatch.setattr(
        "app.geo_generate.services.optimization.analysis."
        "ensure_optimization_analysis_broker_available",
        _raise_unavailable,
    )
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: sent.append(analysis_id),
    )

    response = client.post(_runs_url(project_id))
    assert response.status_code == 503
    assert response.json()["code"] == 50343
    assert _count_analyses(db, project_id=project_id) == 0
    assert sent == []


# ---------------------------------------------------------------------------
# workbench issues 冷启动 ensure（并入自 test_optimization_issues_ensure）
# ---------------------------------------------------------------------------


def _create_row(db, *, project_id: int, status: str, target_brand_id: int, tenant_id: int = 100):
    end = now_store()
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=end - timedelta(days=7),
        period_end=end,
        monitor_run_ids=[],
        status=status,
        started_at=end if status != "pending" else None,
        completed_at=end if status in ("succeeded", "failed") else None,
        error_summary=(
            build_error_summary(message="boom", stage="pipeline")
            if status == "failed"
            else None
        ),
        tenant_id=tenant_id,
    )


def test_workbench_issues_ensures_once_when_no_analysis(db, target_brand):
    sent: list[int] = []
    analysis, issues, status = article_service.get_workbench_issues(
        db,
        project_id=target_brand.project_id,
        dispatch=sent.append,
    )
    assert analysis is None
    assert issues == []
    assert status == "pending"
    assert len(sent) == 1

    analysis2, issues2, status2 = article_service.get_workbench_issues(
        db,
        project_id=target_brand.project_id,
        dispatch=sent.append,
    )
    assert analysis2 is None
    assert issues2 == []
    assert status2 == "pending"
    assert len(sent) == 1


def test_workbench_issues_failed_does_not_ensure(db, target_brand):
    _create_row(
        db,
        project_id=target_brand.project_id,
        status="failed",
        target_brand_id=target_brand.id,
    )
    db.commit()
    sent: list[int] = []
    analysis, issues, status = article_service.get_workbench_issues(
        db,
        project_id=target_brand.project_id,
        dispatch=sent.append,
    )
    assert analysis is None
    assert issues == []
    assert status == "failed"
    assert sent == []


@pytest.mark.parametrize("in_flight", ["pending", "running"])
def test_workbench_issues_in_flight_does_not_ensure(db, target_brand, in_flight):
    _create_row(
        db,
        project_id=target_brand.project_id,
        status=in_flight,
        target_brand_id=target_brand.id,
    )
    db.commit()
    sent: list[int] = []
    analysis, issues, status = article_service.get_workbench_issues(
        db,
        project_id=target_brand.project_id,
        dispatch=sent.append,
    )
    assert analysis is None
    assert issues == []
    assert status == in_flight
    assert sent == []


def test_workbench_issues_succeeded_empty_issues_no_ensure(db, target_brand):
    row = _create_row(
        db,
        project_id=target_brand.project_id,
        status="succeeded",
        target_brand_id=target_brand.id,
    )
    db.commit()
    sent: list[int] = []
    analysis, issues, status = article_service.get_workbench_issues(
        db,
        project_id=target_brand.project_id,
        dispatch=sent.append,
    )
    assert analysis is not None
    assert analysis.id == row.id
    assert issues == []
    assert status == "succeeded"
    assert sent == []


def test_workbench_issues_broker_unavailable_returns_none(db, target_brand, monkeypatch):
    def _boom() -> None:
        raise BusinessException(message="生成分发器不可用", code=50343, status_code=503)

    monkeypatch.setattr(
        "app.geo_generate.services.optimization.analysis."
        "ensure_optimization_analysis_broker_available",
        _boom,
    )
    sent: list[int] = []
    analysis, issues, status = article_service.get_workbench_issues(
        db,
        project_id=target_brand.project_id,
        dispatch=sent.append,
    )
    assert analysis is None
    assert issues == []
    assert status == "none"
    assert sent == []
    assert (
        optimization_analyses.get_latest_analysis(
            db, project_id=target_brand.project_id
        )
        is None
    )


# ---------------------------------------------------------------------------
# workbench optimization-issues 端点（并入自 test_article_api）
# ---------------------------------------------------------------------------


def _issues_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/optimization-issues"


def _platform(
    *,
    code: str,
    name: str,
    needs_optimization: bool,
) -> dict:
    return {
        "platform_code": code,
        "platform_name": name,
        "evaluation_type": "mention_rate",
        "evaluation_status": "evaluated",
        "valid_sample_count": 10,
        "excluded_sample_count": 0,
        "needs_optimization": needs_optimization,
        "exclusion_reason": None,
        "metrics": {"mention_rate": "0.4000" if needs_optimization else "0.8000"},
    }


@pytest.fixture
def succeeded_analysis_with_issues(db, target_brand):
    """一个 succeeded 批次 + 2 条问题（platform_results 含 true/false）。"""
    end = now_store()
    analysis = create_analysis(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        period_end=end,
        monitor_run_ids=[1001, 1002],
    )
    issue_a = create_issue(
        db,
        analysis_id=analysis.id,
        project_id=target_brand.project_id,
        prompt_id=301,
        platform_results=[
            _platform(code="deepseek", name="DeepSeek", needs_optimization=True),
            _platform(code="doubao", name="豆包", needs_optimization=False),
        ],
    )
    issue_b = create_issue(
        db,
        analysis_id=analysis.id,
        project_id=target_brand.project_id,
        prompt_id=302,
        platform_results=[
            _platform(code="wenxin", name="文心一言", needs_optimization=True),
            _platform(code="kimi", name="Kimi", needs_optimization=False),
        ],
    )
    db.commit()
    db.refresh(analysis)
    db.refresh(issue_a)
    db.refresh(issue_b)
    return analysis, [issue_a, issue_b]


def test_optimization_issues_cold_start_returns_pending(client, target_brand, monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: sent.append(analysis_id),
    )
    response = client.get(_issues_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["analysis"] is None
    assert data["issues"] == []
    assert data["total"] == 0
    assert data["analysis_run_status"] == "pending"
    assert len(sent) == 1

    response2 = client.get(_issues_url(target_brand.project_id))
    data2 = response2.json()["data"]
    assert data2["analysis_run_status"] == "pending"
    assert len(sent) == 1


def test_optimization_issues_returns_latest_batch_and_derives_platforms(
    client, succeeded_analysis_with_issues, target_brand
):
    analysis, issues = succeeded_analysis_with_issues
    response = client.get(_issues_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]

    assert data["analysis"]["id"] == analysis.id
    assert data["analysis"]["monitor_run_ids"] == [1001, 1002]
    assert data["analysis"]["analyzed_range_count"] == 2
    assert data["analysis_run_status"] == "succeeded"
    assert data["total"] == 2
    assert len(data["issues"]) == 2
    assert [item["id"] for item in data["issues"]] == [issues[0].id, issues[1].id]

    first = data["issues"][0]
    assert first["optimization_platforms"] == [
        {"platform_code": "deepseek", "platform_name": "DeepSeek"}
    ]
    second = data["issues"][1]
    assert second["optimization_platforms"] == [
        {"platform_code": "wenxin", "platform_name": "文心一言"}
    ]

    for item in data["issues"]:
        assert "platform_results" not in item
        assert "reason_prompt" not in item
        assert item["prompt_type"] == "category_recommendation"
        assert item["prompt_type_label"] == "品类推荐"
        assert item["priority"] == "high"
        assert item["optimization_reason"]


def test_optimization_issues_prefers_newer_succeeded_batch(client, db, target_brand):
    older_end = now_store() - timedelta(days=14)
    newer_end = now_store() - timedelta(days=7)

    older = create_analysis(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        period_end=older_end,
        monitor_run_ids=[1],
    )
    create_issue(
        db,
        analysis_id=older.id,
        project_id=target_brand.project_id,
        prompt_id=401,
        platform_results=[
            _platform(code="deepseek", name="DeepSeek", needs_optimization=True),
        ],
    )
    newer = create_analysis(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        period_end=newer_end,
        monitor_run_ids=[2, 3],
        completed_at=newer_end + timedelta(minutes=1),
    )
    newer_issue = create_issue(
        db,
        analysis_id=newer.id,
        project_id=target_brand.project_id,
        prompt_id=402,
        platform_results=[
            _platform(code="doubao", name="豆包", needs_optimization=True),
        ],
    )
    db.commit()

    response = client.get(_issues_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["analysis"]["id"] == newer.id
    assert data["analysis"]["analyzed_range_count"] == 2
    assert data["analysis_run_status"] == "succeeded"
    assert data["total"] == 1
    assert len(data["issues"]) == 1
    assert data["issues"][0]["id"] == newer_issue.id
    assert data["issues"][0]["optimization_platforms"] == [
        {"platform_code": "doubao", "platform_name": "豆包"}
    ]
