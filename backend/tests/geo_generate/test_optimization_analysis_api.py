"""优化分析 P5：人工重跑 API 契约测试。"""

from __future__ import annotations

from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.models import OptimizationAnalysis
from app.geo_generate.services.async_boundary import run_async_from_sync
from app.geo_generate.services.optimization_analysis import run_analysis_pipeline
from tests.geo_generate.optimization_analysis_factories import seed_project_graph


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


def test_manual_run_rejects_when_pending_in_progress(client, db, monkeypatch):
    """同项目已有 pending → HTTP 409 / code 40948，data 带回进行中任务。"""
    graph = seed_project_graph(db, project_name="manual-run-conflict")
    graph["project"].tenant_id = 100
    db.commit()
    project_id = graph["project_id"]

    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: None,
    )

    first = client.post(_runs_url(project_id))
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["code"] == 0
    pending_id = first_body["data"]["id"]

    second = client.post(_runs_url(project_id))
    assert second.status_code == 409
    body = second.json()
    assert body["code"] == 40948
    assert body["message"] == "优化分析任务执行中"
    assert body["data"] == {"id": pending_id, "status": "pending"}
    assert _count_analyses(db, project_id=project_id) == 1


def test_manual_run_allows_after_terminal_status(client, db, monkeypatch):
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

    run_async_from_sync(lambda: run_analysis_pipeline(session_factory, analysis_id))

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
        "app.geo_generate.services.optimization_analysis."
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
