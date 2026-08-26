"""二期竞争周期报告：跨期 scope 适配与可比性判断测试。

覆盖：当前/上期双期 scope、可比性五条件（双期数据、Prompt 集版本、Prompt 范围、
平台端点集合、数据完整度）、周/月/季对比周期边界、冻结快照离线重建。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.reports.competitive_periodic_scope import (
    build_competitive_scope_snapshot,
    build_competitive_scope_snapshot_from_frozen,
    evaluate_scope_comparability,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    append_competitive_periodic_run,
    build_v2_scope_snapshot,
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


# ---------- 冻结快照离线重建（强制再生专用） ----------


def test_frozen_snapshot_builder_replays_exact_run_ids(session_factory):
    """冻结重建只使用快照内的 current / previous Run ID，与实时路径选中一致。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed)
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot_from_frozen(
            db, project_id=seed["project_id"], data_scope_snapshot=frozen
        )
    assert tuple(snapshot.current.run_ids) == tuple(seed["current_run_ids"])
    assert tuple(snapshot.previous.run_ids) == tuple(seed["previous_run_ids"])
    assert snapshot.comparison.comparable is True
    assert snapshot.current_scope is not None
    assert snapshot.previous_scope is not None
    assert snapshot.combined_scope is not None
    assert set(snapshot.combined_scope.eligible.run_ids) == set(
        [*seed["current_run_ids"], *seed["previous_run_ids"]]
    )


def test_frozen_snapshot_ignores_new_eligible_run(session_factory):
    """插入新的合格 Run 后，冻结重建仍只返回冻结 Run；实时路径会纳入新 Run。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed)
    new_run_id = append_competitive_periodic_run(session_factory, seed)
    with session_factory() as db:
        frozen_snapshot = build_competitive_scope_snapshot_from_frozen(
            db, project_id=seed["project_id"], data_scope_snapshot=frozen
        )
        live_snapshot = build_competitive_scope_snapshot(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert set(frozen_snapshot.current.run_ids) == set(seed["current_run_ids"])
    assert set(frozen_snapshot.previous.run_ids) == set(seed["previous_run_ids"])
    assert new_run_id in set(live_snapshot.current.run_ids)
    # 冻结锚点不变（仍是原当前周期 Run），实时路径锚点已变为新 Run
    assert (
        frozen_snapshot.current_scope.eligible.anchor_run_id
        == seed["current_run_ids"][-1]
    )
    assert live_snapshot.current_scope.eligible.anchor_run_id == new_run_id


def test_frozen_builder_rejects_missing_or_ineligible_run(session_factory):
    """不存在的 Run → 40923 确定性领域错误，不得静默替换为实时数据。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed, current_run_ids=[10_000_000])
    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            build_competitive_scope_snapshot_from_frozen(
                db, project_id=seed["project_id"], data_scope_snapshot=frozen
            )
    assert exc.value.code == 40923
    assert exc.value.status_code == 409
    # 错误详情不得泄露 Run ID
    assert "10000000" not in str(exc.value.data)


def test_frozen_builder_rejects_soft_deleted_run(session_factory):
    """冻结 Run 被软删除（项目关联移除）→ 40923，绝不回退实时数据。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        run = db.get(MonitorRun, seed["current_run_ids"][0])
        run.is_deleted = True
        db.commit()
    frozen = build_v2_scope_snapshot(seed)
    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            build_competitive_scope_snapshot_from_frozen(
                db, project_id=seed["project_id"], data_scope_snapshot=frozen
            )
    assert exc.value.code == 40923


def test_frozen_builder_empty_previous_run_ids_explicit_no_comparison(session_factory):
    """空 previous.run_ids 是明确的无对比样本范围，不回退查找实时上期。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed, previous_run_ids=[])
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot_from_frozen(
            db, project_id=seed["project_id"], data_scope_snapshot=frozen
        )
    assert snapshot.previous is None
    assert snapshot.previous_scope is None
    assert snapshot.combined_scope is not None
    assert set(snapshot.combined_scope.eligible.run_ids) == set(seed["current_run_ids"])
    assert snapshot.comparison.comparable is False
    assert snapshot.comparison.reason_code == "no_previous_data"


def test_frozen_builder_rejects_invalid_snapshots(session_factory):
    """schema v1、current/previous 缺字段、Run ID 类型错误均 40923。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    base = build_v2_scope_snapshot(seed)
    cases: list[dict] = [
        {**base, "scope_schema_version": 1},
        {**base, "template_code": "structured"},
        {**base, "current": None},
        {**base, "current": {"data_completeness": "complete"}},
        {**base, "current": {"run_ids": "not-a-list", "data_completeness": "complete"}},
        {**base, "previous": None},
        {**base, "previous": {"data_completeness": "complete"}},
    ]
    for snapshot in cases:
        with session_factory() as db:
            with pytest.raises(BusinessException) as exc:
                build_competitive_scope_snapshot_from_frozen(
                    db, project_id=seed["project_id"], data_scope_snapshot=snapshot
                )
        assert exc.value.code == 40923, snapshot
