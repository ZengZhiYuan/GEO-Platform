"""骨架分析 Pipeline 保留入口：create_run / enqueue_batch 取值。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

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


def test_create_skeleton_run_allows_null_tenant_id(db):
    """项目未配置 tenant_id 时可创建 run，快照为 None。"""
    row = MonitorProject(
        project_name="骨架无租户",
        status="active",
        tenant_id=None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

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


def test_create_skeleton_run_uses_current_defaults_for_incomplete_settings(db):
    row = MonitorProject(
        project_name="骨架 pipeline",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    run = create_skeleton_run(
        db,
        project_id=row.id,
        now=NOW,
        settings=SimpleNamespace(),
    )

    assert run.top_n == 20
    assert run.params["agent_max_steps"] == 100
    assert run.params["playwright_concurrency"] == 3
    assert "agent_concurrency" not in run.params


def test_create_skeleton_run_snapshots_explicit_settings(db):
    row = MonitorProject(
        project_name="骨架显式参数",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    run = create_skeleton_run(
        db,
        project_id=row.id,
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
