"""骨架分析人工触发 API / service 契约。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.services.skeleton import pipeline as pipeline
from app.geo_monitoring.models import MonitorProject
from tests.geo_generate.skeleton.test_skeleton_preparation import _seed_citations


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
            db, project_id=project.id, dispatch=sent.extend
        )

    assert run.status == "succeeded"
    assert run.source_count == 0
    assert run.combo_total == 0
    assert run.completed_at is not None
    assert sent == []
    assert any("[骨架分析]" in r.message for r in caplog.records)
    joined = " ".join(r.message for r in caplog.records)
    assert f"run_id={run.id}" in joined
    assert f"project_id={project.id}" in joined
    assert "elapsed_ms=" in joined
    assert "https://" not in joined


@pytest.mark.parametrize("status", ["pending", "running"])
def test_trigger_manual_skeleton_run_rejects_in_progress(db, status):
    project = _create_project(db, name=f"skel-conflict-{status}")
    existing = _seed_run(db, project_id=project.id, status=status)

    with pytest.raises(BusinessException) as ei:
        pipeline.trigger_manual_skeleton_run(
            db, project_id=project.id, dispatch=lambda _ids: None
        )

    assert ei.value.code == 40948
    assert ei.value.status_code == 409
    assert ei.value.message == "骨架分析任务执行中"
    assert ei.value.data == {"id": existing.id, "status": status}
    assert _count_runs(db, project_id=project.id) == 1


def test_trigger_manual_skeleton_run_dispatch_failure_keeps_running(db):
    project = _create_project(db, name="skel-dispatch-fail")
    _seed_citations(db, project_id=project.id, domains=2, urls_per_domain=1)

    def _boom(_ids) -> None:
        raise RuntimeError("broker down")

    run = pipeline.trigger_manual_skeleton_run(
        db, project_id=project.id, dispatch=_boom
    )

    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run.id)
    assert persisted.status == "running"
    assert persisted.source_count == 2
    assert persisted.error_summary is None


def test_api_returns_running_with_counts(client, db, monkeypatch):
    project = _create_project(db, name="skel-sync-ok")
    _seed_citations(db, project_id=project.id, domains=3, urls_per_domain=2)
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation."
        "_dispatch_classification_task_ids",
        lambda ids, **_kwargs: dispatched.extend(ids),
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.classification.classify_source_urls",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("classification LLM must not run during sync init")
        ),
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "running"
    assert data["source_count"] == 3
    assert data["url_total"] == 6
    assert data["combo_total"] == 0
    assert data["combo_succeeded"] == 0
    assert data["combo_skipped"] == 0
    assert data["combo_failed"] == 0
    assert data["initialization_elapsed_ms"] >= 0
    assert data["error_message"] is None
    assert len(dispatched) == 3


def test_api_zero_sources_returns_succeeded(client, db, monkeypatch):
    project = _create_project(db, name="skel-sync-empty")
    dispatched: list[int] = []
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation."
        "_dispatch_classification_task_ids",
        lambda ids, **_kwargs: dispatched.extend(ids),
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.classification.classify_source_urls",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("classification LLM must not run during sync init")
        ),
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "succeeded"
    assert data["source_count"] == 0
    assert data["url_total"] == 0
    assert data["combo_total"] == 0
    assert data["combo_succeeded"] == 0
    assert data["combo_skipped"] == 0
    assert data["combo_failed"] == 0
    assert data["initialization_elapsed_ms"] >= 0
    assert data["error_message"] is None
    assert dispatched == []


def test_api_conflict_returns_40948(client, db, monkeypatch):
    project = _create_project(db, name="skel-api-conflict")
    existing = _seed_run(db, project_id=project.id, status="running")
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation."
        "_dispatch_classification_task_ids",
        lambda _ids, **_kwargs: None,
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
        "app.geo_generate.services.skeleton.preparation."
        "_dispatch_classification_task_ids",
        lambda ids, **_kwargs: sent.extend(ids),
    )

    response = client.post(_runs_url(project.id))
    assert response.status_code == 503
    assert response.json()["code"] == 50343
    assert _count_runs(db, project_id=project.id) == 0
    assert sent == []


def test_api_rejects_cross_tenant(db, tenant_b_client, monkeypatch):
    project = _create_project(db, name="skel-api-tenant-a", tenant_id=100)
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation."
        "_dispatch_classification_task_ids",
        lambda _ids, **_kwargs: None,
    )

    response = tenant_b_client.post(_runs_url(project.id))
    assert response.status_code == 200
    assert response.json()["code"] == 40400
    assert _count_runs(db, project_id=project.id) == 0
