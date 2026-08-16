"""骨架分析 Pipeline 保留入口：create_run / enqueue_batch 取值。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.services.skeleton.pipeline import (
    SkeletonBatchEnqueueResult,
    create_skeleton_run,
    enqueue_skeleton_batch,
)
from app.geo_monitoring.models import MonitorProject

NOW = datetime(2026, 8, 9, 12, 0, 0)
TENANT_ID = 9


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_SELECT_K=30,
        GEO_GENERATE_SKELETON_TOP_SOURCES=30,
        GEO_GENERATE_SKELETON_WINDOW_DAYS=30,
        GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE=20,
        GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS=20,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS=30,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY=2,
        GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH="",
        GEO_GENERATE_SKELETON_FETCH_MAX_BYTES=2_000_000,
        GEO_GENERATE_SKELETON_FETCH_MAX_CHARS=8000,
        GEO_GENERATE_SKELETON_AGENT_MAX_STEPS=60,
        GEO_GENERATE_SKELETON_LLM_MODEL="skeleton-agent-model",
        GEO_GENERATE_LLM_MODEL="classify-model",
    )


def _project(db, *, name: str = "骨架 pipeline", tenant_id: int | None = TENANT_ID):
    row = MonitorProject(
        project_name=name,
        status="active",
        tenant_id=tenant_id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_create_skeleton_run_allows_null_tenant_id(db):
    """项目未配置 tenant_id 时可创建 run，快照为 None。"""
    row = _project(db, tenant_id=None)

    run = create_skeleton_run(
        db,
        project_id=row.id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()
    db.refresh(run)

    assert run.project_id == row.id
    assert run.tenant_id is None
    assert run.status == "pending"


def test_create_skeleton_run_freeze_select_k(db):
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=_settings(),
    )
    assert run.params["select_k"] == 30


def test_create_skeleton_run_uses_current_defaults_for_incomplete_settings(db):
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=SimpleNamespace(),
    )

    assert run.top_n == 20
    assert run.params["agent_max_steps"] == 100
    assert run.params["playwright_concurrency"] == 3
    assert run.params["select_k"] == 30
    assert "agent_concurrency" not in run.params


def test_create_skeleton_run_snapshots_select_k_immune_to_later_env_change(db):
    """params.select_k 是创建 run 时的快照：运行中改环境变量不影响已创建 run。"""
    project_id = _project(db).id
    run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SELECT_K=17,
            GEO_GENERATE_LLM_MODEL="",
            GEO_GENERATE_SKELETON_LLM_MODEL="",
        ),
    )
    db.commit()
    db.refresh(run)
    assert run.params["select_k"] == 17

    # 模拟运行中环境变量变化：新 run 用新值，历史 run 参数保持冻结
    new_run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SELECT_K=88,
            GEO_GENERATE_LLM_MODEL="",
            GEO_GENERATE_SKELETON_LLM_MODEL="",
        ),
    )
    db.commit()
    db.refresh(new_run)
    assert new_run.params["select_k"] == 88

    db.expire_all()
    assert db.get(SkeletonAnalysisRun, run.id).params["select_k"] == 17


def test_create_skeleton_run_snapshots_explicit_settings(db):
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()

    assert run.top_n == 30
    assert run.params["classify_model"] == "classify-model"
    assert run.params["agent_model"] == "skeleton-agent-model"
    assert run.params["classify_batch_size"] == 20
    assert run.params["agent_max_steps"] == 60


def test_pipeline_still_exports_batch_enqueue():
    assert callable(enqueue_skeleton_batch)
    result = SkeletonBatchEnqueueResult()
    assert result.enqueued == 0
    assert result.skipped_recent == 0
    assert result.failed == 0
