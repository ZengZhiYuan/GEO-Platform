"""二期竞争周期报告：跨期 scope 适配与可比性判断测试。

覆盖：当前/上期双期 scope、可比性五条件（双期数据、Prompt 集版本、Prompt 范围、
平台端点集合、数据完整度）、周/月/季对比周期边界。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.geo_monitoring.reports.competitive_periodic_scope import (
    build_competitive_scope_snapshot,
    evaluate_scope_comparability,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _sh(naive: datetime) -> datetime:
    """把 Asia/Shanghai 本地时间标记为 aware（与生产 store 时间一致）。"""
    return naive.replace(tzinfo=SHANGHAI)


def test_weekly_snapshot_comparable_with_both_periods(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert snapshot.current is not None
    assert snapshot.previous is not None
    assert snapshot.comparison.comparable is True
    assert snapshot.comparison.reason_code is None
    # 对比周期 = 紧邻上一自然周
    assert snapshot.previous_start == seed["previous_start"]
    assert snapshot.previous_end == seed["previous_end"]


def test_monthly_and_quarterly_previous_bounds(session_factory):
    cases = (
        ("monthly", _sh(datetime(2026, 8, 1, 0, 0, 0)), _sh(datetime(2026, 9, 1, 0, 0, 0))),
        ("quarterly", _sh(datetime(2026, 7, 1, 0, 0, 0)), _sh(datetime(2026, 10, 1, 0, 0, 0))),
    )
    for report_type, start, end in cases:
        seed = seed_competitive_periodic_project(
            session_factory, report_type=report_type, current_start=start
        )
        with session_factory() as db:
            snapshot = build_competitive_scope_snapshot(
                db, seed["project_id"], report_type, start, end
            )
        assert snapshot.previous is not None
        assert snapshot.comparison.comparable is True
        # 对比周期 = 紧邻上一自然周期
        assert snapshot.previous_end == start


def test_not_comparable_when_previous_period_empty(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", previous_runs=[]
    )
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert snapshot.comparison.comparable is False
    assert snapshot.comparison.reason_code == "no_previous_data"
    assert snapshot.comparison.reason_text


def test_prompt_set_version_changed_not_comparable(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        previous_runs=[
            {"prompt_set_version": "v1", "completed_at": datetime(2026, 8, 4, 12, 0, 0)}
        ],
        current_runs=[
            {"prompt_set_version": "v2", "completed_at": datetime(2026, 8, 11, 12, 0, 0)}
        ],
    )
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert snapshot.comparison.comparable is False
    assert snapshot.comparison.reason_code == "prompt_set_version_changed"


def test_platform_endpoints_changed_not_comparable(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        previous_runs=[
            {
                "platform_codes": ("qwen", "deepseek"),
                "completed_at": datetime(2026, 8, 4, 12, 0, 0),
            }
        ],
        current_runs=[
            {"platform_codes": ("qwen",), "completed_at": datetime(2026, 8, 11, 12, 0, 0)}
        ],
    )
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert snapshot.comparison.comparable is False
    assert snapshot.comparison.reason_code == "platform_endpoints_changed"


def test_completeness_gating_in_comparability(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        previous_runs=[
            {
                "analysis_status": "partial_success",
                "completed_at": datetime(2026, 8, 4, 12, 0, 0),
            }
        ],
        current_runs=[
            {"completed_at": datetime(2026, 8, 11, 12, 0, 0)}
        ],
    )
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    # 两期 analysis 状态不同（completed vs partial_success）→ 数据完整度不可比
    assert snapshot.comparison.comparable is False
    assert snapshot.comparison.reason_code == "data_completeness_changed"


def test_evaluate_scope_comparability_quality_overrides(session_factory):
    """数据完整度（complete/partial/unavailable）不满足时整体不可比。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert snapshot.comparison.comparable is True
    with_quality = evaluate_scope_comparability(
        snapshot.current,
        snapshot.previous,
        current_data_status="complete",
        previous_data_status="unavailable",
    )
    assert with_quality.comparable is False
    assert with_quality.reason_code == "data_completeness_changed"
    both_partial = evaluate_scope_comparability(
        snapshot.current,
        snapshot.previous,
        current_data_status="partial",
        previous_data_status="partial",
    )
    assert both_partial.comparable is True


def test_weekly_seed_places_runs_in_correct_periods(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert set(snapshot.current.run_ids) == set(seed["current_run_ids"])
    assert set(snapshot.previous.run_ids) == set(seed["previous_run_ids"])
