"""骨架分析批次投递：active 项目扫描 + 30 天数据幂等 + 单项目隔离。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.services.skeleton.pipeline import enqueue_skeleton_batch
from tests.geo_generate.skeleton.conftest import (
    NOW,
    _create_project,
    _seed_run,
)


def _settings(interval_days: int = 30) -> SimpleNamespace:
    # 其余骨架参数经 getattr 默认值兜底，无需全量声明。
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS=interval_days,
        GEO_GENERATE_LLM_MODEL="classify-model",
    )


def _project_runs(db, project_id: int) -> list[SkeletonAnalysisRun]:
    return list(
        db.execute(
            select(SkeletonAnalysisRun)
            .where(SkeletonAnalysisRun.project_id == project_id)
            .order_by(SkeletonAnalysisRun.id)
        )
        .scalars()
        .all()
    )


def test_enqueue_creates_run_and_dispatches_for_due_project(db):
    """无近期 run 的 active 项目：建 pending run 并投递；超期 run 不阻塞。"""
    fresh = _create_project(db, name="骨架批次-新项目")
    stale = _create_project(db, name="骨架批次-超期项目")
    _seed_run(
        db,
        project_id=stale.id,
        status="succeeded",
        created_at=NOW - timedelta(days=31),
    )

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings()
    )

    assert result.enqueued == 2
    assert result.skipped_recent == 0
    assert result.failed == 0
    fresh_runs = _project_runs(db, fresh.id)
    stale_runs = _project_runs(db, stale.id)
    assert len(fresh_runs) == 1
    assert fresh_runs[0].status == "pending"
    assert len(stale_runs) == 2
    assert stale_runs[-1].status == "pending"
    assert sorted(sent) == sorted([fresh_runs[0].id, stale_runs[-1].id])


def test_enqueue_sunday_scheduled_run_freezes_next_monday_week_start(db):
    project = _create_project(db, name="骨架批次-周日")
    sunday = datetime(
        2026, 10, 18, 22, 0, tzinfo=ZoneInfo("Asia/Shanghai")
    )

    enqueue_skeleton_batch(
        db, dispatch=lambda _run_id: None, now=sunday, settings=_settings()
    )

    run = _project_runs(db, project.id)[0]
    assert run.params["trigger_type"] == "scheduled"
    assert run.params["week_start"] == "2026-10-19"


@pytest.mark.parametrize("recent_status", ["pending", "running", "succeeded", "partial_success"])
def test_enqueue_skips_project_with_recent_non_failed_run(db, recent_status):
    project = _create_project(db, name=f"骨架批次-近期-{recent_status}")
    _seed_run(
        db,
        project_id=project.id,
        status=recent_status,
        created_at=NOW - timedelta(days=10),
    )

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings()
    )

    assert result.enqueued == 0
    assert result.skipped_recent == 1
    assert sent == []
    assert len(_project_runs(db, project.id)) == 1


def test_enqueue_weekly_slot_not_blocked_by_previous_slot_run(db):
    """周级调度：上周同一时刻晚几秒创建的 run 不拦住本周批次。"""
    project = _create_project(db, name="骨架批次-周级边界")
    _seed_run(
        db,
        project_id=project.id,
        status="succeeded",
        created_at=NOW - timedelta(days=7) + timedelta(seconds=20),
    )

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings(interval_days=7)
    )

    assert result.enqueued == 1
    assert result.skipped_recent == 0
    assert sent == [_project_runs(db, project.id)[-1].id]


def test_enqueue_weekly_slot_still_skips_run_within_interval(db):
    """周级调度：距上次 run 不足 7 天时仍按时长幂等跳过。"""
    project = _create_project(db, name="骨架批次-周级近期")
    _seed_run(
        db,
        project_id=project.id,
        status="succeeded",
        created_at=NOW - timedelta(days=6),
    )

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings(interval_days=7)
    )

    assert result.enqueued == 0
    assert result.skipped_recent == 1
    assert sent == []


def test_enqueue_retries_after_recent_failed_run(db):
    """近期仅有 failed run：不阻塞，建新 run 重试。"""
    project = _create_project(db, name="骨架批次-失败重试")
    _seed_run(
        db,
        project_id=project.id,
        status="failed",
        created_at=NOW - timedelta(days=1),
    )

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings()
    )

    assert result.enqueued == 1
    runs = _project_runs(db, project.id)
    assert len(runs) == 2
    assert runs[-1].status == "pending"
    assert sent == [runs[-1].id]


def test_enqueue_ignores_inactive_or_deleted_projects(db):
    _create_project(db, name="骨架批次-停用", status="disabled")
    _create_project(db, name="骨架批次-已删", is_deleted=True)

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings()
    )

    assert result.enqueued == 0
    assert result.skipped_recent == 0
    assert result.failed == 0
    assert sent == []


def test_dispatch_failure_marks_run_failed_and_isolates_projects(db):
    """投递失败：该 run 条件置 failed，不影响其他项目。"""
    bad = _create_project(db, name="骨架批次-投递失败")
    good = _create_project(db, name="骨架批次-投递成功")

    sent: list[int] = []
    bad_run_ids: list[int] = []

    def dispatch(run_id: int) -> None:
        run = db.get(SkeletonAnalysisRun, run_id)
        if run.project_id == bad.id:
            bad_run_ids.append(run_id)
            raise RuntimeError("broker down")
        sent.append(run_id)

    result = enqueue_skeleton_batch(
        db, dispatch=dispatch, now=NOW, settings=_settings()
    )

    assert result.enqueued == 1
    assert result.failed == 1
    db.expire_all()
    failed_run = db.get(SkeletonAnalysisRun, bad_run_ids[0])
    assert failed_run.status == "failed"
    assert failed_run.error_summary is not None
    assert failed_run.error_summary["message"] == "dispatch_failed"
    assert failed_run.error_summary["stage"] == "dispatch"
    assert failed_run.error_summary["exc_type"] == "RuntimeError"
    assert failed_run.completed_at is not None
    good_runs = _project_runs(db, good.id)
    assert len(good_runs) == 1
    assert good_runs[0].status == "pending"
    assert sent == [good_runs[0].id]


def test_enqueue_project_without_tenant_still_enqueues(db):
    """项目 tenant_id 为空仍可建 run：快照为 None，计入 enqueued。"""
    no_tenant = _create_project(db, name="骨架批次-无租户", tenant_id=None)
    ok = _create_project(db, name="骨架批次-有租户")

    sent: list[int] = []
    result = enqueue_skeleton_batch(
        db, dispatch=sent.append, now=NOW, settings=_settings()
    )

    assert result.failed == 0
    assert result.enqueued == 2
    runs_no_tenant = _project_runs(db, no_tenant.id)
    assert len(runs_no_tenant) == 1
    assert runs_no_tenant[0].tenant_id is None
    assert len(_project_runs(db, ok.id)) == 1
