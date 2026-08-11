"""骨架分析人工触发 API / service 契约。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.services import skeleton_pipeline as pipeline
from app.geo_monitoring.models import MonitorProject


def _runs_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/skeleton-analysis-runs"


def _create_project(db, *, name: str, tenant_id: int = 100) -> MonitorProject:
    row = MonitorProject(project_name=name, status="active", tenant_id=tenant_id)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _seed_run(
    db,
    *,
    project_id: int,
    status: str,
    tenant_id: int = 100,
) -> SkeletonAnalysisRun:
    now = datetime(2026, 8, 11, 1, 0, 0)
    run = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=tenant_id,
        status=status,
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _count_runs(db, *, project_id: int) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(SkeletonAnalysisRun)
            .where(
                SkeletonAnalysisRun.project_id == project_id,
                SkeletonAnalysisRun.is_deleted.is_(False),
            )
        ).scalar_one()
    )


def test_trigger_manual_skeleton_run_creates_and_dispatches(db, caplog):
    project = _create_project(db, name="skel-manual-ok")
    sent: list[int] = []

    with caplog.at_level("INFO"):
        run = pipeline.trigger_manual_skeleton_run(
            db, project_id=project.id, dispatch=sent.append
        )

    assert run.status == "pending"
    assert sent == [run.id]
    assert any("[骨架分析]" in r.message for r in caplog.records)


@pytest.mark.parametrize("status", ["pending", "running"])
def test_trigger_manual_skeleton_run_rejects_in_progress(db, status):
    project = _create_project(db, name=f"skel-conflict-{status}")
    existing = _seed_run(db, project_id=project.id, status=status)

    with pytest.raises(BusinessException) as ei:
        pipeline.trigger_manual_skeleton_run(
            db, project_id=project.id, dispatch=lambda _id: None
        )

    assert ei.value.code == 40948
    assert ei.value.status_code == 409
    assert ei.value.message == "骨架分析任务执行中"
    assert ei.value.data == {"id": existing.id, "status": status}
    assert _count_runs(db, project_id=project.id) == 1


def test_trigger_manual_skeleton_run_dispatch_failure_fails_pending(db):
    project = _create_project(db, name="skel-dispatch-fail")

    def _boom(_run_id: int) -> None:
        raise RuntimeError("broker down")

    with pytest.raises(BusinessException) as ei:
        pipeline.trigger_manual_skeleton_run(
            db, project_id=project.id, dispatch=_boom
        )

    assert ei.value.code == 50343
    assert ei.value.status_code == 503
    db.expire_all()
    rows = list(
        db.execute(
            select(SkeletonAnalysisRun).where(
                SkeletonAnalysisRun.project_id == project.id
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].status == "failed"
    assert rows[0].error_summary is not None
    assert rows[0].error_summary["message"] == "dispatch_failed"
    assert rows[0].error_summary["stage"] == "dispatch"
    assert rows[0].error_summary["exc_type"] == "RuntimeError"


def test_api_creates_pending_and_dispatches(client, db, monkeypatch):
    project = _create_project(db, name="skel-api-ok")
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.skeleton_analysis.analyze_skeleton_run.send",
        lambda run_id: sent.append(run_id),
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "pending"
    assert isinstance(data["id"], int)
    assert data["window_start"]
    assert data["window_end"]
    assert sent == [data["id"]]


def test_api_conflict_returns_40948(client, db, monkeypatch):
    project = _create_project(db, name="skel-api-conflict")
    existing = _seed_run(db, project_id=project.id, status="running")
    monkeypatch.setattr(
        "app.worker.actors.skeleton_analysis.analyze_skeleton_run.send",
        lambda run_id: None,
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40948
    assert body["message"] == "骨架分析任务执行中"
    assert body["data"] == {"id": existing.id, "status": "running"}
    assert _count_runs(db, project_id=project.id) == 1


def test_api_broker_unavailable_zero_writes(client, db, monkeypatch):
    project = _create_project(db, name="skel-api-broker")

    def _raise() -> None:
        raise BusinessException(
            message="生成分发器不可用", code=50343, status_code=503
        )

    monkeypatch.setattr(
        "app.geo_generate.services.generation_dispatch."
        "ensure_generation_broker_available",
        _raise,
    )
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.skeleton_analysis.analyze_skeleton_run.send",
        lambda run_id: sent.append(run_id),
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 503
    assert response.json()["code"] == 50343
    assert _count_runs(db, project_id=project.id) == 0
    assert sent == []


def test_api_rejects_cross_tenant(db, tenant_b_client, monkeypatch):
    project = _create_project(db, name="skel-api-tenant-a", tenant_id=100)
    monkeypatch.setattr(
        "app.worker.actors.skeleton_analysis.analyze_skeleton_run.send",
        lambda run_id: None,
    )

    response = tenant_b_client.post(_runs_url(project.id))
    assert response.status_code == 200
    assert response.json()["code"] == 40400
    assert _count_runs(db, project_id=project.id) == 0
