"""优化分析人工触发：进行中冲突与中文审计日志。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.optimization.models import OptimizationAnalysis
from app.geo_generate.optimization import repo_analyses as optimization_analyses
from app.geo_generate.optimization import service as opt_service
from tests.geo_generate.optimization_analysis_factories import seed_project_graph


def _seed(db, *, name: str = "opt-manual"):
    graph = seed_project_graph(db, project_name=name)
    graph["project"].tenant_id = 100
    db.commit()
    return graph


def _create_row(db, *, project_id: int, target_brand_id: int, status: str):
    end = now_store()
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=end - timedelta(days=7),
        period_end=end,
        monitor_run_ids=[],
        status=status,
        tenant_id=100,
    )


@pytest.mark.parametrize("status", ["pending", "running"])
def test_trigger_manual_run_rejects_when_in_progress(db, status, caplog):
    graph = _seed(db, name=f"opt-conflict-{status}")
    existing = _create_row(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        status=status,
    )
    db.commit()

    with caplog.at_level("WARNING"):
        with pytest.raises(BusinessException) as ei:
            opt_service.trigger_manual_run(
                db,
                project_id=graph["project_id"],
                dispatch=lambda _id: None,
            )

    assert ei.value.code == 40948
    assert ei.value.status_code == 409
    assert ei.value.message == "优化分析任务执行中"
    assert ei.value.data == {"id": existing.id, "status": status}
    assert any("[优化分析]" in r.message for r in caplog.records)


def test_trigger_manual_run_creates_when_only_succeeded(db, caplog):
    graph = _seed(db, name="opt-manual-ok")
    _create_row(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        status="succeeded",
    )
    db.commit()
    sent: list[int] = []

    with caplog.at_level("INFO"):
        analysis = opt_service.trigger_manual_run(
            db,
            project_id=graph["project_id"],
            dispatch=sent.append,
        )

    assert isinstance(analysis, OptimizationAnalysis)
    assert analysis.status == "pending"
    assert sent == [analysis.id]
    assert any("[优化分析]" in r.message for r in caplog.records)


def test_trigger_manual_run_bypasses_week_idempotency(db):
    """同周已有 succeeded 仍可人工新建（绕过周幂等）。"""
    graph = _seed(db, name="opt-manual-week")
    _create_row(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        status="succeeded",
    )
    db.commit()
    sent: list[int] = []

    first = opt_service.trigger_manual_run(
        db, project_id=graph["project_id"], dispatch=sent.append
    )
    # 第一次新建后仍 pending，第二次应冲突；用 fail 清掉再测周幂等绕过
    first.status = "failed"
    db.commit()

    second = opt_service.trigger_manual_run(
        db, project_id=graph["project_id"], dispatch=sent.append
    )
    assert second.id != first.id
    assert len(sent) == 2
