"""优化分析 P3：批量调度、周幂等与 pre-filter。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.geo_generate.models import OptimizationAnalysis
from app.geo_generate.repositories import optimization_analyses
from app.geo_generate.services.optimization.analysis import (
    _week_start_store,
    enqueue_weekly_batch,
)
from app.geo_monitoring.models import MonitorProject
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_PERIOD_END,
    create_organic_mention_cohort,
    seed_project_graph,
)

TENANT_ID = 9
PERIOD_END = DEFAULT_PERIOD_END  # 2026-08-08 Sat 06:00 → 本周周一 2026-08-03 00:00


def test_week_start_store_uses_shanghai_natural_week_for_aware_utc_value():
    """周一 06:00 上海调度应归入本周，而不是 UTC 周日的上周。"""
    period_end = datetime(2026, 8, 9, 22, 0, tzinfo=timezone.utc)

    assert _week_start_store(period_end) == datetime(
        2026, 8, 9, 16, 0, tzinfo=timezone.utc
    )


def _seed_active_with_runs(db, *, project_name: str):
    graph = seed_project_graph(db, project_name=project_name)
    graph["project"].tenant_id = TENANT_ID
    db.flush()
    # run_no 全局唯一；多项目同库时用 project_id 前缀避免冲突
    prefix = f"P{graph['project_id']}"
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (1, 0)},
        base_completed_at=DEFAULT_PERIOD_END - timedelta(days=2),
        run_no_prefix=prefix,
    )
    return graph


def _create_week_analysis(db, *, project_id: int, target_brand_id: int, status: str):
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=PERIOD_END - timedelta(days=7),
        period_end=PERIOD_END,
        monitor_run_ids=[],
        status=status,
        tenant_id=TENANT_ID,
    )


def _pending_for_project(db, project_id: int) -> list[OptimizationAnalysis]:
    return list(
        db.execute(
            select(OptimizationAnalysis).where(
                OptimizationAnalysis.project_id == project_id,
                OptimizationAnalysis.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


def test_enqueue_scans_only_active_projects(db):
    g1 = _seed_active_with_runs(db, project_name="active-a")
    g2 = _seed_active_with_runs(db, project_name="active-b")
    disabled = seed_project_graph(db, project_name="disabled-x")
    disabled["project"].status = "disabled"
    disabled["project"].tenant_id = TENANT_ID
    db.flush()
    create_organic_mention_cohort(
        db,
        project_id=disabled["project_id"],
        prompt_set_id=disabled["prompt_set_id"],
        prompt_id=disabled["prompt_ids"][0],
        platform_codes=disabled["platform_codes"],
        mention_plan={"deepseek": (1, 0)},
        base_completed_at=DEFAULT_PERIOD_END - timedelta(days=2),
        run_no_prefix=f"D{disabled['project_id']}",
    )
    db.commit()

    dispatched: list[int] = []
    result = enqueue_weekly_batch(
        db, period_end=PERIOD_END, dispatch=dispatched.append
    )

    assert result.enqueued == 2
    assert len(dispatched) == 2
    assert not _pending_for_project(db, disabled["project_id"])
    assert len(_pending_for_project(db, g1["project_id"])) == 1
    assert len(_pending_for_project(db, g2["project_id"])) == 1


def test_enqueue_skips_idempotent_non_failed_in_week(db):
    graph = _seed_active_with_runs(db, project_name="idem-pending")
    _create_week_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        status="pending",
    )
    db.commit()

    dispatched: list[int] = []
    result = enqueue_weekly_batch(
        db, period_end=PERIOD_END, dispatch=dispatched.append
    )

    assert result.skipped_idempotent >= 1
    assert result.enqueued == 0
    assert dispatched == []
    assert len(_pending_for_project(db, graph["project_id"])) == 1


def test_enqueue_allows_retry_when_only_failed_in_week(db):
    graph = _seed_active_with_runs(db, project_name="retry-failed")
    _create_week_analysis(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        status="failed",
    )
    db.commit()

    dispatched: list[int] = []
    result = enqueue_weekly_batch(
        db, period_end=PERIOD_END, dispatch=dispatched.append
    )

    assert result.enqueued == 1
    assert len(dispatched) == 1
    rows = _pending_for_project(db, graph["project_id"])
    assert len(rows) == 2
    assert any(r.status == "pending" and r.id == dispatched[0] for r in rows)


def test_enqueue_prefilter_skips_without_eligible_runs(db):
    graph = seed_project_graph(db, project_name="no-runs")
    graph["project"].tenant_id = TENANT_ID
    db.commit()

    dispatched: list[int] = []
    result = enqueue_weekly_batch(
        db, period_end=PERIOD_END, dispatch=dispatched.append
    )

    assert result.skipped_prefilter >= 1
    assert result.enqueued == 0
    assert dispatched == []
    assert _pending_for_project(db, graph["project_id"]) == []


def test_enqueue_isolates_dispatch_failure(db):
    g_ok = _seed_active_with_runs(db, project_name="dispatch-ok")
    g_bad = _seed_active_with_runs(db, project_name="dispatch-bad")
    db.commit()

    fail_project_id = g_bad["project_id"]
    dispatched: list[int] = []

    def dispatch(analysis_id: int) -> None:
        row = optimization_analyses.get_by_id(db, analysis_id)
        assert row is not None
        if int(row.project_id) == fail_project_id:
            raise RuntimeError("dispatch boom")
        dispatched.append(analysis_id)

    result = enqueue_weekly_batch(db, period_end=PERIOD_END, dispatch=dispatch)

    assert result.failed >= 1
    assert result.enqueued == 1
    assert len(dispatched) == 1
    ok_rows = _pending_for_project(db, g_ok["project_id"])
    assert len(ok_rows) == 1
    assert ok_rows[0].id == dispatched[0]
    # 失败项目：先建再投递，投递失败后条件置 failed（不残留孤儿 pending），仍计入 failed
    fail_rows = _pending_for_project(db, fail_project_id)
    assert len(fail_rows) == 1
    assert fail_rows[0].status == "failed"
    assert fail_rows[0].error_summary is not None
    assert fail_rows[0].error_summary["message"] == "投递优化分析任务失败"
    assert fail_rows[0].error_summary["stage"] == "dispatch"
    assert fail_rows[0].error_summary["exc_type"] == "RuntimeError"


def test_enqueue_marks_failed_and_allows_retry_after_dispatch_failure(db):
    graph = _seed_active_with_runs(db, project_name="dispatch-retry")
    db.commit()
    project_id = graph["project_id"]

    def boom(analysis_id: int) -> None:
        raise RuntimeError("dispatch boom")

    first = enqueue_weekly_batch(db, period_end=PERIOD_END, dispatch=boom)
    assert first.failed >= 1
    assert first.enqueued == 0
    first_rows = _pending_for_project(db, project_id)
    assert len(first_rows) == 1
    assert first_rows[0].status == "failed"
    assert first_rows[0].error_summary is not None
    assert first_rows[0].error_summary["message"] == "投递优化分析任务失败"
    assert first_rows[0].error_summary["stage"] == "dispatch"

    # 仅剩 failed → 周幂等不屏蔽，可重新建 pending 并投递成功
    dispatched: list[int] = []
    second = enqueue_weekly_batch(
        db, period_end=PERIOD_END, dispatch=dispatched.append
    )
    assert second.enqueued == 1
    assert len(dispatched) == 1
    rows = _pending_for_project(db, project_id)
    assert sorted(r.status for r in rows) == ["failed", "pending"]
    assert any(r.status == "pending" and r.id == dispatched[0] for r in rows)


def test_enqueue_ignores_archived_project(db):
    active = _seed_active_with_runs(db, project_name="active-only")
    archived = seed_project_graph(db, project_name="archived-y")
    archived["project"].status = "archived"
    archived["project"].tenant_id = TENANT_ID
    db.flush()
    create_organic_mention_cohort(
        db,
        project_id=archived["project_id"],
        prompt_set_id=archived["prompt_set_id"],
        prompt_id=archived["prompt_ids"][0],
        platform_codes=archived["platform_codes"],
        mention_plan={"deepseek": (1, 0)},
        base_completed_at=DEFAULT_PERIOD_END - timedelta(days=2),
        run_no_prefix=f"A{archived['project_id']}",
    )
    db.commit()

    dispatched: list[int] = []
    result = enqueue_weekly_batch(
        db, period_end=PERIOD_END, dispatch=dispatched.append
    )

    assert result.enqueued == 1
    assert len(_pending_for_project(db, active["project_id"])) == 1
    assert _pending_for_project(db, archived["project_id"]) == []
    # 确认库内确实存在非 active 项目，避免误测「只建了一个项目」
    statuses = {
        p.status
        for p in db.execute(select(MonitorProject)).scalars().all()
    }
    assert "archived" in statuses
    assert "active" in statuses
