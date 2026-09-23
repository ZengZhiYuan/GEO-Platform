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
    FRESH_SCOPE_ORIGIN,
    FRESH_SCOPE_SCHEMA_VERSION,
    build_competitive_scope_snapshot,
    build_competitive_scope_snapshot_from_frozen,
    build_fresh_periodic_scope_snapshot,
    evaluate_scope_comparability,
    is_fresh_scope_snapshot,
    validate_frozen_scope_snapshot,
)
from app.geo_monitoring.reports.template_registry import COMPETITIVE_PERIODIC_V2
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


def test_frozen_builder_accepts_fresh_v4_snapshot(session_factory):
    """v4 fresh 快照同样可由冻结路径重建（新版本 Worker 只读本行冻结范围）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        fresh = build_fresh_periodic_scope_snapshot(
            db,
            project_id=seed["project_id"],
            period_start=seed["current_start"].date(),
            period_end=seed["period_end"].date(),
            timezone="Asia/Shanghai",
            template_code=COMPETITIVE_PERIODIC_V2,
        )
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot_from_frozen(
            db, project_id=seed["project_id"], data_scope_snapshot=fresh
        )
    assert tuple(snapshot.current.run_ids) == tuple(seed["current_run_ids"])
    assert tuple(snapshot.previous.run_ids) == tuple(seed["previous_run_ids"])
    assert snapshot.comparison.comparable is True
    assert snapshot.current_scope is not None
    assert snapshot.combined_scope is not None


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


# ---------- fresh 范围快照 schema v4（force 请求受理时冻结） ----------


def _fresh_snapshot(session_factory, seed, **overrides):
    kwargs = dict(
        project_id=seed["project_id"],
        period_start=seed["current_start"].date(),
        period_end=seed["period_end"].date(),
        timezone="Asia/Shanghai",
        template_code=COMPETITIVE_PERIODIC_V2,
    )
    kwargs.update(overrides)
    with session_factory() as db:
        return build_fresh_periodic_scope_snapshot(db, **kwargs)


def test_fresh_snapshot_freezes_request_period_scope(session_factory):
    """v4 快照冻结请求周期范围：Run、Prompt、平台、指标指纹、品牌范围与筛选维度。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    snapshot = _fresh_snapshot(session_factory, seed, prompt_ids=tuple(seed["prompt_ids"]))
    assert snapshot["scope_schema_version"] == FRESH_SCOPE_SCHEMA_VERSION == 4
    assert snapshot["scope_origin"] == FRESH_SCOPE_ORIGIN == "fresh_period_request"
    assert snapshot["scope_materialized"] is True
    assert snapshot["template_code"] == COMPETITIVE_PERIODIC_V2
    assert snapshot["report_type"] == "weekly"
    assert snapshot["current"]["run_ids"] == list(seed["current_run_ids"])
    assert snapshot["previous"]["run_ids"] == list(seed["previous_run_ids"])
    assert snapshot["prompt_ids"] == sorted(seed["prompt_ids"])
    assert snapshot["prompt_set_version"] == "v1"
    assert snapshot["platform_codes"] == ["deepseek", "qwen"]
    assert snapshot["comparison"] == {
        "comparable": True,
        "reason_code": None,
        "reason_text": None,
    }
    assert snapshot["metric_definition_fingerprint"]
    assert snapshot["brand_comparison_scope"]["fingerprint"]
    assert snapshot["trend_filter_scope"]["platforms"] == [
        {"code": "deepseek", "label": "DeepSeek"},
        {"code": "qwen", "label": "通义千问"},
    ]
    # 校验：v4 必须可被既有冻结范围校验接受
    validate_frozen_scope_snapshot(
        snapshot,
        report_type="weekly",
        period_start=seed["current_start"],
        period_end=seed["period_end"],
    )
    assert is_fresh_scope_snapshot(snapshot) is True


def test_fresh_snapshot_serialization_is_stable_and_deduplicated(session_factory):
    """同一请求重复构建得到完全一致的快照（有序去重，便于 hash 与重试复现）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    first = _fresh_snapshot(session_factory, seed, prompt_ids=tuple(seed["prompt_ids"]))
    with session_factory() as db:
        second = build_fresh_periodic_scope_snapshot(
            db,
            project_id=seed["project_id"],
            period_start=seed["current_start"].date(),
            period_end=seed["period_end"].date(),
            timezone="Asia/Shanghai",
            template_code=COMPETITIVE_PERIODIC_V2,
            # 逆序 + 重复的请求参数：快照必须稳定为有序去重结果
            prompt_ids=tuple(reversed([*seed["prompt_ids"], *seed["prompt_ids"]])),
        )
    assert first == second


def test_fresh_snapshot_records_trend_filter_scope_for_core_keywords(session_factory):
    """核心词按当前周期实际有观测的 Prompt 归类，冻结 id/label/prompt_ids。"""
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=[
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": "文旅演艺"},
            {"code": "p2", "text": "夏季亲子游怎么选？", "core_keyword": None},
        ],
    )
    snapshot = _fresh_snapshot(session_factory, seed)
    from sqlalchemy import select

    from app.geo_monitoring.models import CoreKeyword

    with session_factory() as db:
        keyword = db.execute(
            select(CoreKeyword).where(CoreKeyword.project_id == seed["project_id"])
        ).scalars().one()
    keywords = snapshot["trend_filter_scope"]["core_keywords"]
    assert [item["label"] for item in keywords] == ["文旅演艺"]
    assert keywords[0]["id"] == keyword.id
    assert keywords[0]["prompt_ids"] == [seed["prompt_ids"][0]]
    # 无核心词的问题不进入核心词维度（归入“未归类”，由前端呈现）
    assert all(
        seed["prompt_ids"][1] not in item["prompt_ids"] for item in keywords
    )


def test_validate_frozen_scope_snapshot_rejects_incomplete_fresh_scope(session_factory):
    """v4 校验必须带 scope_origin / scope_materialized / 完整 current、previous 范围。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    base = _fresh_snapshot(session_factory, seed)
    cases: list[dict] = [
        {k: v for k, v in base.items() if k != "scope_origin"},
        {**base, "scope_origin": "legacy_copy"},
        {**base, "scope_materialized": False},
        {**base, "scope_materialized": None},
        {k: v for k, v in base.items() if k != "current"},
        {**base, "current": {"run_ids": [], "data_completeness": "complete"}},
        {k: v for k, v in base.items() if k != "previous"},
        {**base, "previous": {"run_ids": "not-a-list"}},
    ]
    for snapshot in cases:
        with pytest.raises(BusinessException) as exc:
            validate_frozen_scope_snapshot(
                snapshot,
                report_type="weekly",
                period_start=seed["current_start"],
                period_end=seed["period_end"],
            )
        assert exc.value.code == 40923, snapshot
        assert exc.value.status_code == 409


def test_validate_frozen_scope_snapshot_still_accepts_historical_v2_and_v3(
    session_factory,
):
    """历史 v2 / v3 冻结快照继续通过校验，保证旧 PDF 行仍可重试。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    v2 = build_v2_scope_snapshot(seed)
    v3 = {**v2, "scope_schema_version": 3}
    validate_frozen_scope_snapshot(
        v2,
        report_type="weekly",
        period_start=seed["current_start"],
        period_end=seed["period_end"],
    )
    validate_frozen_scope_snapshot(
        v3,
        report_type="weekly",
        period_start=seed["current_start"],
        period_end=seed["period_end"],
    )
    assert is_fresh_scope_snapshot(v2) is False
    assert is_fresh_scope_snapshot(v3) is False
    assert is_fresh_scope_snapshot(None) is False
    assert is_fresh_scope_snapshot({"scope_schema_version": 4}) is False
