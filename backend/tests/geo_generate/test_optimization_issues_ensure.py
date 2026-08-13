"""待优化问题列表冷启动 ensure：service 行为。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.optimization import repo_analyses as optimization_analyses
from app.geo_generate.articles import service as article_service
from app.geo_generate.optimization import service as opt_service
from app.geo_generate.core.error_summary import build_error_summary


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
        opt_service,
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
