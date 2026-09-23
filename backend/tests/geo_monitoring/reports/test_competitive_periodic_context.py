"""二期竞争周期报告 context 构建测试（第 1 章 + 章节状态 + 叙述组装）。

覆盖：周/月/季 context 顶层结构、KPI 复用统一口径（空分母 null）、可比性传播、
趋势粒度（周=日、月=周、季=月）、竞品只含 target+启用竞品、样本量、无 LLM 调用、
无上期数据时 partial 报告、无竞品状态、上期空缺 reason code。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.reports.competitive_periodic_context import (
    _assemble_narration,
    _change_text,
    _competitor_summary,
    _fmt_percent,
    _platform_section,
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
)
from app.geo_monitoring.reports.renderer import PeriodicReportNoData
from app.geo_monitoring.services.template_subscription import upsert_template_subscription
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    append_competitive_periodic_run,
    build_v2_scope_snapshot,
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)
# 用户真实入参：2026-08-16T16:00Z = 上海 2026-08-17 周一（第 34 周）
WEEK34_START = datetime(2026, 8, 16, 16, 0, 0, tzinfo=ZoneInfo("UTC"))
MONTH_START = datetime(2026, 8, 1, 0, 0, 0, tzinfo=SHANGHAI)
MONTH_END = datetime(2026, 9, 1, 0, 0, 0, tzinfo=SHANGHAI)
QUARTER_START = datetime(2026, 7, 1, 0, 0, 0, tzinfo=SHANGHAI)
QUARTER_END = datetime(2026, 10, 1, 0, 0, 0, tzinfo=SHANGHAI)


def _weekly_context(session_factory, **kwargs):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly", **kwargs)
    with session_factory() as db:
        return seed, build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )


def test_competitor_board_rows_sorted_by_mention_rate_desc():
    from app.geo_monitoring.reports.competitive_periodic_context import (
        _competitor_board_rows,
    )

    target = {"brand_id": 1, "brand_name": "目标品牌", "mention_rate": "0.5000",
              "mention_count": 50, "is_target": True, "top1_rate": "0.5000"}
    comp_a = {"brand_id": 2, "brand_name": "竞品A", "mention_rate": "0.8000",
              "mention_count": 80, "is_target": False, "top1_rate": "0.4000"}
    comp_b = {"brand_id": 3, "brand_name": "竞品B", "mention_rate": "0.8000",
              "mention_count": 90, "is_target": False, "top1_rate": "0.6000"}
    rows = _competitor_board_rows(target, [comp_a, comp_b])
    assert [r["brand_name"] for r in rows] == ["竞品B", "竞品A", "目标品牌"]


def test_competitor_board_rows_global_order_in_context(session_factory):
    _seed, context = _weekly_context(session_factory)
    rows = context["competitor_board"]["rows"]
    assert [r["brand_name"] for r in rows] == ["目标品牌", "竞品A"]  # 同率按 brand_id 升序
    # 全表提及率单调不增
    from decimal import Decimal

    rates = [Decimal(r["mention_rate"] or "0") for r in rows]
    assert rates == sorted(rates, reverse=True)
    # 模板：1.4 无平均排名/状态列，含首位列；数值列表头右对齐（th.num）与数据列对位
    html = render_competitive_html(context)
    assert "无排名分母" not in html  # 状态列文案已移除
    assert "<th class=\"num\">提及率</th><th class=\"num\">首位</th><th class=\"num\">综合排名</th>" in html


def test_sample_core_keyword_dialogs(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["品牌词", "品类词"],
        prompt_specs=[
            {"code": "p-brand-1", "text": "品牌词问题一", "core_keyword": "品牌词"},
            {"code": "p-brand-2", "text": "品牌词问题二", "core_keyword": "品牌词",
             "invalid_count": 1},
            {"code": "p-cat-1", "text": "品类词问题", "core_keyword": "品类词"},
            {"code": "p-raw", "text": "未分组问题", "core_keyword": None},
        ],
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    coverage = context["sample_coverage"]
    assert [(d["label"], d["count"]) for d in coverage["core_keyword_dialogs"]] == [
        ("品牌词总对话数", 3),   # p-brand-1(2) + p-brand-2(1 条无效)
        ("品类词总对话数", 2),
        ("未分组总对话数", 2),
    ]
    platform_coverage = {
        row["platform_code"]: row["analysis"]["valid_answer_count"]
        for row in context["platform_snapshots"]["platforms"]
    }
    # 8 条原始回答中 p-brand-2 的 qwen 回答无效，仅剩 7 条有效回答。
    assert coverage["valid_answer_count"] == 7
    assert platform_coverage == {"qwen": 3, "deepseek": 4}
    assert sum(platform_coverage.values()) == coverage["valid_answer_count"]
    assert "exclusions" not in coverage
    assert "citation_source_count" not in coverage
    assert "prompt_set_count" in coverage  # 封面仍使用


def test_sample_and_platform_coverage_match_valid_observations(session_factory):
    """竞品范围下，报告覆盖样本必须保留真实有效回答计数。"""
    seed, context = _weekly_context(session_factory)

    coverage = context["sample_coverage"]
    platform_coverage = {
        row["platform_code"]: row["analysis"]["valid_answer_count"]
        for row in context["platform_snapshots"]["platforms"]
    }

    # 默认种子：本期 1 个 Run × 2 个平台 × 1 个 Prompt，均为有效回答。
    assert coverage["valid_answer_count"] == 2
    assert platform_coverage == {"qwen": 1, "deepseek": 1}
    assert sum(platform_coverage.values()) == coverage["valid_answer_count"]
    assert sum(item["count"] for item in coverage["core_keyword_dialogs"]) == (
        coverage["valid_answer_count"]
    )
    assert coverage["run_count"] == len(seed["current_run_ids"])


def test_competitor_board_rows_carry_top1_rate(session_factory):
    _seed, context = _weekly_context(session_factory)
    board = context["competitor_board"]
    assert board["target"]["top1_rate"] == "1.0000"    # 种子：target 全部 rank_no=1
    assert board["competitors"][0]["top1_rate"] == "0.0000"  # 竞品 rank_no=2


def test_count_valid_answers_by_prompt(session_factory):
    from app.geo_monitoring.reports.competitive_periodic_scope import (
        build_competitive_scope_snapshot,
    )
    from app.geo_monitoring.services.metric_engine import count_valid_answers_by_prompt

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
        counts = count_valid_answers_by_prompt(db, snapshot.current_scope)
    assert counts == {seed["prompt_id"]: 2}  # 1 run × 2 平台


def test_previous_period_label_uses_project_timezone(session_factory):
    """第 34 周报告：对比标签应为 2026 年第 33 周（此前按 UTC 墙钟误算为第 32 周）。"""
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", current_start=WEEK34_START
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    meta = context["report_meta"]
    assert meta["period_label"] == "2026 年第 34 周"
    assert meta["previous_period_label"] == "2026 年第 33 周"


def test_weekly_context_top_level_structure(session_factory):
    _seed, context = _weekly_context(session_factory)
    for section in (
        "report_meta",
        "data_scope",
        "overview",
        "periodic_comparison",
        "trend_series",
        "platform_snapshots",
        "competitor_board",
        "sample_coverage",
        "source_optimization",
        "work_citation_tracking",
        "work_citation_summary",
        "section_statuses",
    ):
        assert section in context
    assert context["report_meta"]["title"] == "GEO 品牌竞争分析周报"
    assert "2026 年第 33 周" in context["report_meta"]["period_label"]
    assert context["report_meta"]["report_type"] == "weekly"
    assert "platform_insights" not in context  # 1.6 平台洞察模块已移除


def test_weekly_overview_kpis_and_comparison(session_factory):
    _seed, context = _weekly_context(session_factory)
    overview = context["overview"]
    assert overview["status"]["status"] == "complete"
    keys = [k["key"] for k in overview["kpis"]]
    assert keys == [
        "brand_mention_rate",
        "brand_top1_mention_rate",
        "brand_top3_mention_rate",
        "brand_top10_mention_rate",
    ]
    mention = overview["kpis"][0]
    assert mention["current"] is not None
    assert mention["previous"] is not None
    assert mention["comparable"] is True
    assert mention["change"] is not None
    # 确定性叙述：提及率句式
    assert any("提及率" in s and "环比" in s for s in overview["summary"])

    comparison = context["periodic_comparison"]
    assert comparison["comparable"] is True
    assert comparison["reason_code"] is None
    comparison_keys = [r["key"] for r in comparison["rows"]]
    assert "share_of_voice" in comparison_keys
    assert "average_rank" in comparison_keys
    assert "comprehensive_rank" in comparison_keys


def test_weekly_trend_has_day_granularity_points(session_factory):
    _seed, context = _weekly_context(session_factory)
    trend = context["trend_series"]
    assert trend["granularity"] == "weekly"
    primary = trend["points"]["mention_rate"]
    labels = [p["label"] for p in primary]
    # 日粒度 label 为 ISO 日期，覆盖完整 14 日窗口
    assert all("-" in label for label in labels)
    assert len(primary) == 14
    assert any(p["period"] == "current" for p in primary)
    assert any(p["period"] == "previous" for p in primary)
    # 默认种子只有两天有数据 → 其余为空点（gap），不补零
    assert trend["gaps"] == 12
    assert all(p["gap"] is (p["value"] is None) for p in primary)
    # 静态趋势 SVG 已下线：章节只保留状态与缺口计数（图表由 trend_interactive 承载）
    assert "svg" not in trend and "series" not in trend
    # 缺口不标记 partial：缺数据日为常态，状态保持 complete（gaps 字段保留供审计）
    assert trend["status"]["status"] == "complete"


def test_monthly_trend_weekly_buckets(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory, report_type="monthly", current_start=MONTH_START
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "monthly", MONTH_START, MONTH_END
        )
    trend = context["trend_series"]
    assert trend["granularity"] == "monthly"
    primary = trend["points"]["mention_rate"]
    labels = [p["label"] for p in primary]
    assert all("W" in label for label in labels)  # 周粒度标签
    assert any(p["period"] == "previous" for p in primary)


def test_quarterly_trend_monthly_buckets(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory, report_type="quarterly", current_start=QUARTER_START
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "quarterly", QUARTER_START, QUARTER_END
        )
    trend = context["trend_series"]
    assert trend["granularity"] == "quarterly"
    primary = trend["points"]["mention_rate"]
    labels = [p["label"] for p in primary]
    assert all("-" in label and "W" not in label for label in labels)  # 月粒度标签


def test_platform_snapshots_and_competitor_board(session_factory):
    _seed, context = _weekly_context(session_factory)
    platforms = context["platform_snapshots"]["platforms"]
    assert len(platforms) == 2  # qwen + deepseek
    assert {p["platform_code"] for p in platforms} == {"qwen", "deepseek"}

    board = context["competitor_board"]
    assert board["target"]["brand_name"] == "目标品牌"
    assert board["target"]["is_target"] is True
    competitor_names = [c["brand_name"] for c in board["competitors"]]
    assert competitor_names == ["竞品A"]
    assert board["status"]["status"] == "complete"


def test_no_competitor_marks_partial_status(session_factory):
    _seed, context = _weekly_context(session_factory, with_competitor=False)
    board = context["competitor_board"]
    assert board["competitors"] == []
    assert board["status"]["status"] == "partial"
    assert board["status"]["reason_code"] == "no_competitors"
    # P2-1：无竞品数据时 summary 显式为 None（与无 scope / 无 target 分支一致）
    assert board.get("summary") is None


def test_previous_period_missing_gives_not_comparable_partial(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", previous_runs=[]
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    comparison = context["periodic_comparison"]
    assert comparison["comparable"] is False
    assert comparison["reason_code"] == "no_previous_data"
    assert comparison["reason"] is not None
    assert context["overview"]["kpis"][0]["previous"] is None
    assert context["overview"]["kpis"][0]["change"] is None
    # 上期缺失 → 报告整体 partial
    assert context["section_statuses"]["periodic_comparison"]["status"] == "partial"


def test_no_current_data_raises_periodic_report_no_data(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", current_runs=[]
    )
    with session_factory() as db:
        with pytest.raises(PeriodicReportNoData):
            build_competitive_periodic_context(
                db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
            )


def test_not_configured_sections_present(session_factory):
    """默认 fixture：信源/作品章节以 not_configured 占位并带原因。"""
    _seed, context = _weekly_context(session_factory)
    for section in ("source_optimization", "work_citation_tracking", "work_citation_summary"):
        assert context[section]["status"]["status"] == "not_configured"
        assert context[section]["status"]["reason"]
    # 2.3 内容发布排期已从报告移除（本期不上线）
    assert "content_plan" not in context
    assert "action_closure" not in context


def test_data_scope_snapshot_contract(session_factory):
    _seed, context = _weekly_context(session_factory)
    scope = context["data_scope"]
    assert scope["template_code"] == "competitive_periodic_v2"
    assert scope["report_type"] == "weekly"
    assert scope["timezone"] == "Asia/Shanghai"
    assert isinstance(scope["run_ids"], list)
    assert scope["comparison"]["comparable"] is True
    assert scope["data_completeness"] in {"complete", "partial"}
    assert "selection_rule" in scope


def test_live_data_scope_snapshot_contains_v3_frozen_fields(session_factory):
    """首次生成（实时路径）的快照必须写入 schema v3 双周期 Run 集合与品牌范围。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    scope = context["data_scope"]
    assert scope["scope_schema_version"] == 3
    # schema v3 追加：冻结品牌比较范围与指标定义指纹
    assert scope["brand_comparison_scope"]["target"]["brand_role"] == "target"
    assert scope["brand_comparison_scope"]["fingerprint"]
    assert scope["metric_definition_fingerprint"]
    from app.geo_monitoring.services.brand_scope import parse_brand_comparison_scope

    parsed = parse_brand_comparison_scope(scope["brand_comparison_scope"])
    assert parsed.target.display_name == "目标品牌"
    assert scope["current"]["run_ids"] == list(seed["current_run_ids"])
    assert scope["previous"]["run_ids"] == list(seed["previous_run_ids"])
    assert scope["current"]["data_completeness"] in {"complete", "partial"}
    assert scope["platform_codes"] == ["deepseek", "qwen"]  # 排序后
    assert scope["prompt_ids"] is None
    assert scope["comparison"]["comparable"] is True


def test_frozen_context_ignores_new_run_and_rejects_deleted(session_factory):
    """冻结 context 只查询冻结 Run：新 Run 不影响统计；软删除冻结 Run 报 40923。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed)

    def _build_frozen(db):
        return build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            frozen_scope_snapshot=frozen,
        )

    with session_factory() as db:
        context = _build_frozen(db)
        baseline_top1 = context["overview"]["kpis"][1]["current"]
        baseline_trend = context["trend_series"]["points"]["mention_rate"]
    # 插入新的合格 Run（非首位 rank）：冻结统计不变，实时统计变化
    append_competitive_periodic_run(session_factory, seed, target_rank=5)
    with session_factory() as db:
        context2 = _build_frozen(db)
        live_context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert context2["overview"]["kpis"][1]["current"] == baseline_top1
    assert context2["trend_series"]["points"]["mention_rate"] == baseline_trend
    # 实时路径把新 Run 纳入首位提及率（100% → 50%），冻结路径不受影响
    assert live_context["overview"]["kpis"][1]["current"] != baseline_top1
    assert context2["sample_coverage"]["run_count"] == len(seed["current_run_ids"])
    assert live_context["sample_coverage"]["run_count"] == len(seed["current_run_ids"]) + 1
    # 软删除冻结 Run（项目关联移除）→ 确定性领域错误，绝不回退实时数据
    with session_factory() as db:
        run = db.get(MonitorRun, seed["current_run_ids"][0])
        run.is_deleted = True
        db.commit()
    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            _build_frozen(db)
    assert exc.value.code == 40923
    assert exc.value.status_code == 409


def test_frozen_context_does_not_trigger_live_scope_resolution(
    session_factory, monkeypatch
):
    """把实时 scope 解析与快照构建替换为抛异常后，冻结入口仍可渲染 context。"""
    import app.geo_monitoring.reports.competitive_periodic_context as ctx_module
    import app.geo_monitoring.reports.competitive_periodic_scope as scope_module

    def _forbid(*_args, **_kwargs):
        raise AssertionError("冻结路径不得调用实时 scope 解析")

    monkeypatch.setattr(ctx_module, "build_competitive_scope_snapshot", _forbid)
    monkeypatch.setattr(ctx_module, "resolve_observation_scope", _forbid)
    monkeypatch.setattr(scope_module, "resolve_observation_scope", _forbid)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            frozen_scope_snapshot=frozen,
        )
    assert context["overview"]["kpis"][0]["current"] is not None
    assert context["trend_series"]["points"]["mention_rate"]
    assert context["periodic_comparison"]["comparable"] is True


def test_frozen_context_keeps_snapshot_comparison(session_factory):
    """冻结路径直接复用快照持久化的 comparison，不按运行时元数据重算。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(
        seed,
        comparison={
            "comparable": False,
            "reason_code": "platform_endpoints_changed",
            "reason_text": "两期平台端点集合不一致，无法环比",
        },
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            frozen_scope_snapshot=frozen,
        )
    comparison = context["periodic_comparison"]
    # 当前运行数据两期口径一致（实时重算会 comparable=True），冻结必须保持快照结论
    assert comparison["comparable"] is False
    assert comparison["reason_code"] == "platform_endpoints_changed"
    assert comparison["reason"] is not None
    assert context["overview"]["kpis"][0]["previous"] is None
    assert context["overview"]["kpis"][0]["change"] is None
    assert context["data_scope"]["comparison"]["comparable"] is False


def test_frozen_context_metadata_mismatch_raises_40923(session_factory):
    """快照元数据与报告逻辑周期不一致 → 40923。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed, period_end="2026-08-18T00:00:00+08:00")
    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            build_competitive_periodic_context(
                db,
                seed["project_id"],
                "weekly",
                seed["current_start"],
                seed["period_end"],
                frozen_scope_snapshot=frozen,
            )
    assert exc.value.code == 40923


def test_frozen_context_empty_previous_run_ids_gives_partial(session_factory):
    """空 previous.run_ids：明确无对比样本，不出 partial 之外的意外行为。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen = build_v2_scope_snapshot(seed, previous_run_ids=[])
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            frozen_scope_snapshot=frozen,
        )
    comparison = context["periodic_comparison"]
    assert comparison["comparable"] is False
    assert comparison["reason_code"] == "no_previous_data"
    assert comparison["reason"] is not None
    assert context["overview"]["kpis"][0]["previous"] is None
    assert context["overview"]["kpis"][0]["change"] is None
    # 趋势仍覆盖当前周期（仅冻结当前 Run）
    assert context["trend_series"]["points"]["mention_rate"]
    assert context["section_statuses"]["periodic_comparison"]["status"] == "partial"


def test_context_build_does_not_call_llm_or_agents(session_factory, monkeypatch):
    """构建 context 不得触发 Agent / LLM：任何 run_analysis 或 LLM 客户端创建即失败。"""
    import app.geo_monitoring.services.analysis as analysis_service
    import app.geo_monitoring.agents.llm as llm_module

    def _forbid(*_args, **_kwargs):
        raise AssertionError("context 构建不得调用 Agent LLM")

    monkeypatch.setattr(analysis_service, "run_analysis", _forbid)
    monkeypatch.setattr(llm_module, "AgentLLMClient", _forbid)
    monkeypatch.setattr(llm_module, "UnconfiguredAgentLLMClient", _forbid)
    _seed, context = _weekly_context(session_factory)
    assert context["overview"]["kpis"][0]["current"] is not None


def test_trend_gap_when_day_missing(session_factory):
    """趋势缺失时点保留为 gap（不补零）；缺监测日为常态，缺口不标记 partial。"""
    from datetime import timedelta

    from tests.geo_monitoring.reports._competitive_periodic_seeds import (
        seed_competitive_periodic_project,
    )

    # 当前周期只有一天有数据：第二个 Run 缺失 → 其余天为 gap
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        current_runs=[
            {
                "completed_at": datetime(2026, 8, 10, 12, 0, 0, tzinfo=SHANGHAI),
                "platform_codes": ("qwen",),
            }
        ],
        previous_runs=[
            {
                "completed_at": datetime(2026, 8, 3, 12, 0, 0, tzinfo=SHANGHAI),
                "platform_codes": ("qwen",),
            }
        ],
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    trend = context["trend_series"]
    assert trend["status"]["status"] == "complete"  # 缺监测日不标记 partial
    assert trend["gaps"] > 0  # gaps 字段保留供审计


def test_p13_subscription_cover_config_reaches_context(session_factory):
    """订阅封面配置（标题/地点）进入报告 context 与 HTML（P1-3 修复验证）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        upsert_template_subscription(
            db, seed["project_id"], template_code="competitive_periodic_v2",
            report_type="weekly", enabled=True,
            location_label="杭州", display_title="宋城竞争分析周报", display_subtitle="运营复盘版",
        )
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"],
            options={"subscription": {
                "location_label": "杭州", "display_title": "宋城竞争分析周报",
                "display_subtitle": "运营复盘版"}},
        )
        html = render_competitive_html(context)
    assert context["report_meta"]["title"] == "宋城竞争分析周报"
    assert context["report_meta"]["location_label"] == "杭州"
    assert context["report_meta"]["subtitle"] == "运营复盘版"
    assert "宋城竞争分析周报" in html
    assert "杭州" in html


def test_trend_section_keeps_only_status_and_gaps(session_factory):
    """静态 SVG 下线后：trend_series 只保留状态与缺口计数（图表由 trend_interactive 承载）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    trend = context["trend_series"]
    assert set(trend) == {"status", "granularity", "points", "gaps"}
    # 只为缺口计数保留提及率一条序列（top1_rate / SOV 无消费方，不再重复聚合）
    assert list(trend["points"]) == ["mention_rate"]
    assert trend["points"]["mention_rate"]
    assert trend["gaps"] == sum(1 for p in trend["points"]["mention_rate"] if p["gap"])
    assert "svg" not in trend
    assert "metric_label" not in trend


def test_platform_summary_strongest_weakest(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    summary = context["platform_snapshots"]["summary"]
    assert summary is not None
    assert "最强" in summary and "最弱" in summary


def test_platform_rows_carry_best_weak_flags(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    platforms = context["platform_snapshots"]["platforms"]
    assert platforms
    assert sum(1 for p in platforms if p["best"]) == 1
    assert sum(1 for p in platforms if p["weak"]) == 1


def test_competitor_summary_gap(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    summary = context["competitor_board"]["summary"]
    assert summary is not None
    assert "竞品A" in summary or "百分点" in summary


def _platform_row(code: str, rate: str) -> dict[str, Any]:
    return {
        "platform_code": code,
        "platform_name": code,
        "analysis": {"brand_mention_rate": rate},
    }


def test_change_text_rate_uses_percent_sign():
    """环比变化文本：率指标以 % 展示（不再是「个百分点」），持平与排名句式不变。"""
    assert _change_text(Decimal("0.5672"), Decimal("0.6344"), "rate") == "-6.72%"
    assert _change_text(Decimal("0.6344"), Decimal("0.5672"), "rate") == "+6.72%"
    assert _change_text(Decimal("0.5"), Decimal("0.5"), "rate") == "持平"
    assert _change_text(Decimal("2"), Decimal("1"), "rank") == "下降 1 位"
    assert _change_text(Decimal("1"), Decimal("2"), "rank") == "提升 1 位"


def test_assemble_narration_negative_change_uses_direction_word():
    """叙述环比句不出现「环比-6.72%」式裸符号：负数变化输出「环比下降 6.72%」。"""
    kpis = [
        {
            "key": "brand_mention_rate",
            "label": "提及率",
            "current": "45.28%",
            "previous": "52.00%",
            "change": "-6.72%",
            "comparable": True,
            "reason": None,
        }
    ]
    sentences = _assemble_narration(kpis, None, "complete")
    assert sentences and "环比下降 6.72%" in sentences[0]
    assert "环比-" not in sentences[0]


def test_fmt_percent_full_round():
    """整百比率必须为普通十进制（100%），不得出现科学计数法（1E+2%）。"""
    assert _fmt_percent(Decimal("1.00")) == "100%"
    assert _fmt_percent(Decimal("0.1234")) == "12.34%"
    assert _fmt_percent(None) is None


def test_platform_summary_tied_rate_qualifier():
    """最强与最弱提及率并列时，最弱句附加「与最强并列」限定，避免误导。"""
    section = _platform_section(
        [_platform_row("qwen", "1.0000"), _platform_row("deepseek", "1.0000")]
    )
    summary = section["summary"]
    assert "最强" in summary and "最弱" in summary
    assert "与最强并列" in summary


def test_platform_summary_distinct_rates_no_qualifier():
    """提及率不同时，最强/最弱句按实际差距输出，不附加并列限定。"""
    section = _platform_section(
        [_platform_row("qwen", "0.9000"), _platform_row("deepseek", "0.8000")]
    )
    summary = section["summary"]
    assert "最强：qwen（提及率 90%）" in summary
    assert "最弱：deepseek（提及率 80%）" in summary
    assert "与最强并列" not in summary


def test_platform_summary_single_platform_keeps_similar_note():
    """仅一个有效平台：输出「各平台表现相近」，不标最弱。"""
    section = _platform_section([_platform_row("qwen", "1.0000")])
    summary = section["summary"]
    assert "各平台表现相近" in summary
    assert "最弱" not in summary
    assert section["platforms"][0]["best"] is True
    assert section["platforms"][0]["weak"] is False


def test_competitor_summary_leading_gap_is_delta():
    """本品牌领先竞品：领先量为差距百分比（|target-leader|×100 加 %），非竞品提及率百分比。"""
    summary = _competitor_summary(
        {"brand_name": "目标品牌", "mention_rate": "0.9000"},
        [{"brand_name": "竞品A", "mention_rate": "0.8000"}],
    )
    assert "本品牌提及率 90%" in summary
    assert "领先竞品「竞品A」10.0%" in summary


def test_competitor_summary_tie_outputs_flat_sentence():
    """P1-3：本品牌与最强竞品提及率相同（target==leader）：输出持平句，不再输出「落后 0.0 个百分点」。"""
    summary = _competitor_summary(
        {"brand_name": "目标品牌", "mention_rate": "0.8000"},
        [{"brand_name": "竞品A", "mention_rate": "0.8000"}],
    )
    assert "本品牌与竞品「竞品A」提及率持平（80%）" in summary
    assert "落后" not in summary


def test_report_work_citations_use_selected_run_union(session_factory, monkeypatch):
    """实时报告的作品引用章节使用报告选中 Run 的稳定去重并集（当前+上期），
    而非按实时投影水位解析范围。"""
    from app.geo_monitoring.reports.competitive_periodic_context import (
        build_competitive_periodic_context,
    )

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    captured: list[tuple[int, ...]] = []

    def fake_section(*args, run_ids=None, **kwargs):
        captured.append(tuple(run_ids or ()))
        return {
            "status": {"status": "complete", "reason_code": "complete", "reason": ""},
            "overview": None,
            "source_stats": [],
            "works": [],
            "samples": [],
            "query_scope": None,
        }

    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.build_work_citation_section",
        fake_section,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.reports.competitive_periodic_work_citations.build_work_citation_summary_section",
        lambda *args, run_ids=None, **kwargs: {
            "status": {"status": "complete", "reason_code": "complete", "reason": ""},
            "summary": [],
            "suggestions": [],
            "trend": None,
            "basis": "计算数据",
        },
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    expected = tuple(
        dict.fromkeys(
            [
                *context["data_scope"]["current"]["run_ids"],
                *context["data_scope"]["previous"]["run_ids"],
            ]
        )
    )
    assert expected  # 两期均应有有效 Run
    assert captured == [expected]


# ---------- 2.6 全部追踪文章历史引用数据（context 接线） ----------


def build_test_history_snapshot(project_id: int, period_end: datetime) -> dict:
    """与 Worker 冻结快照同构的最小 2.6 快照（字段与 Schema 一致）。"""
    return {
        "schema_version": "1.0",
        "project_id": project_id,
        "period_end": period_end.isoformat(),
        "captured_at": period_end.isoformat(),
        "section": {
            "status": {
                "status": "complete",
                "reason_code": "complete",
                "reason": "历史引用数据已计算",
            },
            "as_of": "2026-09-14 08:00:00",
            "active_tracked_work_count": 1,
            "historically_cited_work_count": 1,
            "works": [
                {
                    "work_id": 9001,
                    "work_title": "历史文章",
                    "tracking_started_at": "2026-08-01T00:00:00Z",
                    "publish_platform": "示例来源",
                    "published_at": "2026-07-31 08:00:00",
                    "url": "https://example.com/history",
                    "citing_platforms": ["通义千问"],
                    "question_count": 1,
                    "questions": ["历史问题"],
                    "citation_count": 2,
                    "last_cited_at": "2026-09-01 09:00:00",
                }
            ],
        },
    }


def test_context_includes_live_work_citation_history(session_factory, monkeypatch):
    """实时路径：调用 builder 实时构建，并写入顶层 context 与章节状态。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    captured: dict = {}

    def fake_build(db, project_id, period_end, timezone):
        captured.update(
            project_id=project_id, period_end=period_end, timezone=timezone
        )
        return build_test_history_snapshot(project_id, period_end)

    monkeypatch.setattr(
        context_module, "build_work_citation_history_snapshot", fake_build
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
        )
    assert context["work_citation_history"]["historically_cited_work_count"] == 1
    assert context["work_citation_history"]["works"][0]["work_title"] == "历史文章"
    assert context["section_statuses"]["work_citation_history"]["status"] == "complete"
    assert captured["project_id"] == seed["project_id"]
    assert captured["period_end"] == seed["period_end"]
    assert captured["timezone"] == "Asia/Shanghai"


def test_context_uses_supplied_history_snapshot_without_live_query(
    session_factory, monkeypatch
):
    """收到冻结快照时先校验再深拷贝展示数据，绝不查询实时历史。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen_history = build_test_history_snapshot(seed["project_id"], seed["period_end"])
    monkeypatch.setattr(
        context_module,
        "build_work_citation_history_snapshot",
        lambda *args, **kwargs: pytest.fail("不得查询实时历史引用数据"),
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            options={"work_citation_history_snapshot": frozen_history},
        )
    assert context["work_citation_history"] == frozen_history["section"]
    assert context["section_statuses"]["work_citation_history"]["status"] == "complete"
    # 冻结快照不并入 data_scope，也不作为 data_scope 的新字段
    assert "work_citation_history" not in context["data_scope"]
    assert "report_work_citation_history_snapshot" not in context["data_scope"]


def test_context_frozen_history_section_is_independent_copy(
    session_factory, monkeypatch
):
    """冻结路径返回深拷贝：渲染期修改 section 不回写传入快照。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    frozen_history = build_test_history_snapshot(seed["project_id"], seed["period_end"])
    monkeypatch.setattr(
        context_module,
        "build_work_citation_history_snapshot",
        lambda *args, **kwargs: pytest.fail("不得查询实时历史引用数据"),
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            options={"work_citation_history_snapshot": frozen_history},
        )
    context["work_citation_history"]["works"].clear()
    assert len(frozen_history["section"]["works"]) == 1


def test_context_rejects_mismatched_frozen_history_snapshot(session_factory):
    """冻结快照身份不一致（project_id / period_end）：40923，绝不回退实时数据。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")

    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            build_competitive_periodic_context(
                db,
                seed["project_id"],
                "weekly",
                seed["current_start"],
                seed["period_end"],
                options={
                    "work_citation_history_snapshot": build_test_history_snapshot(
                        seed["project_id"] + 1, seed["period_end"]
                    )
                },
            )
    assert exc.value.code == 40923
    assert exc.value.status_code == 409

    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            build_competitive_periodic_context(
                db,
                seed["project_id"],
                "weekly",
                seed["current_start"],
                seed["period_end"],
                options={
                    "work_citation_history_snapshot": build_test_history_snapshot(
                        seed["project_id"], seed["period_end"] + timedelta(days=7)
                    )
                },
            )
    assert exc.value.code == 40923


def test_context_broken_frozen_history_snapshot_raises_40923_without_leak(
    session_factory,
):
    """损坏快照（schema 不支持）：40923，错误详情不含 URL 与问题正文。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    broken = build_test_history_snapshot(seed["project_id"], seed["period_end"])
    broken["schema_version"] = "9.9"
    with session_factory() as db:
        with pytest.raises(BusinessException) as exc:
            build_competitive_periodic_context(
                db,
                seed["project_id"],
                "weekly",
                seed["current_start"],
                seed["period_end"],
                options={"work_citation_history_snapshot": broken},
            )
    assert exc.value.code == 40923
    leaked = f"{exc.value.data}{exc.value.message}"
    assert "https://example.com/history" not in leaked
    assert "历史问题" not in leaked


def test_context_history_section_is_weekly_only(session_factory, monkeypatch):
    """月报不构建 2.6：不查询实时历史，章节状态为 not_applicable。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    monkeypatch.setattr(
        context_module,
        "build_work_citation_history_snapshot",
        lambda *args, **kwargs: pytest.fail("非周报不得查询实时历史引用数据"),
    )
    seed = seed_competitive_periodic_project(
        session_factory, report_type="monthly", current_start=MONTH_START
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "monthly", seed["current_start"], MONTH_END
        )
    assert context["work_citation_history"]["status"]["status"] == "not_applicable"
    assert context["work_citation_history"]["status"]["reason_code"] == (
        "not_weekly_report"
    )
    assert context["work_citation_history"]["works"] == []
    assert context["section_statuses"]["work_citation_history"]["status"] == (
        "not_applicable"
    )


def test_context_history_uses_frozen_scope_period_end(session_factory, monkeypatch):
    """冻结范围路径同样以报告周期右开边界构建 2.6（不使用生成时刻）。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    captured: dict = {}

    def fake_build(db, project_id, period_end, timezone):
        captured["period_end"] = period_end
        return build_test_history_snapshot(project_id, period_end)

    monkeypatch.setattr(
        context_module, "build_work_citation_history_snapshot", fake_build
    )
    with session_factory() as db:
        build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            frozen_scope_snapshot=build_v2_scope_snapshot(seed),
        )
    assert captured["period_end"] == seed["period_end"]


# ---------- Task 4：第 1.2 节交互趋势数据集（trend_interactive） ----------

# 依赖契约的字面量八指标与顺序（数据来源见 task-4 设计 §5.1）
_TREND_METRIC_CODES = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "share_of_voice",
    "average_rank",
    "rank_score",
    "comprehensive_rank",
)

# 数据点契约字段（Task 3 冻结）
_TREND_POINT_KEYS = {
    "date",
    "period",
    "value",
    "numerator",
    "denominator",
    "organic_answer_count",
    "excluded_brand_directed_count",
    "data_status",
}

_TREND_KEYWORD_PROMPT_SPECS = [
    {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": "文旅演艺"},
    {"code": "p2", "text": "夏季亲子游怎么选？", "core_keyword": None},
]


def _trend_context(session_factory, **kwargs) -> tuple[dict[str, Any], dict[str, Any]]:
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly", **kwargs)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    return seed, context


def test_trend_interactive_matches_dataset_contract(session_factory):
    """trend_interactive 直通 Task 3 数据集：八指标元数据、筛选维度与点字段。"""
    _seed, context = _trend_context(session_factory)
    trend = context["trend_interactive"]
    assert [metric["code"] for metric in trend["metrics"]] == list(_TREND_METRIC_CODES)
    for metric in trend["metrics"]:
        assert set(metric) == {"code", "label", "unit", "direction", "axis_reversed"}
    assert trend["default_selection"] == {
        "metric_code": "mention_rate",
        "core_keyword_id": None,
        "platform_code": None,
    }
    assert trend["platforms"] == [
        {"value": "deepseek", "label": "DeepSeek"},
        {"value": "qwen", "label": "通义千问"},
    ]
    # 四类筛选组合键齐备（默认种子无核心词 → 只有全部核心词一类）
    for metric_code in _TREND_METRIC_CODES:
        for platform in ("*", "deepseek", "qwen"):
            assert f"{metric_code}|*|{platform}" in trend["series_by_filter"]
    for point in trend["series_by_filter"]["mention_rate|*|*"]:
        assert set(point) == _TREND_POINT_KEYS


def test_trend_interactive_passes_combined_scope_and_period_boundary(
    session_factory, monkeypatch
):
    """必须传合并两期 scope 与本期首日：否则对比期点静默消失且无任何报错。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    captured: dict[str, Any] = {}
    real_builder = context_module.build_report_trend_dataset

    def _spy(db, scope, **kwargs):
        captured["run_ids"] = tuple(scope.eligible.run_ids)
        captured["kwargs"] = kwargs
        result = real_builder(db, scope, **kwargs)
        captured["result"] = result
        return result

    monkeypatch.setattr(context_module, "build_report_trend_dataset", _spy)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    kwargs = captured["kwargs"]
    assert kwargs["metric_codes"] == _TREND_METRIC_CODES
    assert kwargs["platform_codes"] == ("deepseek", "qwen")
    assert kwargs["timezone"] == "Asia/Shanghai"
    # 本期首日（上海时区自然日）= 2026-08-10
    assert kwargs["current_period_start"] == date(2026, 8, 10)
    assert set(captured["run_ids"]) == {
        *seed["current_run_ids"],
        *seed["previous_run_ids"],
    }
    # 直通：上下文不二次加工数据集
    assert context["trend_interactive"] is captured["result"]


def test_trend_interactive_has_current_and_comparison_points(session_factory):
    """current_period_start 生效：对比期点必须真实存在（本周/上周同图）。"""
    _seed, context = _trend_context(session_factory)
    trend = context["trend_interactive"]
    for metric in trend["metrics"]:
        points = trend["series_by_filter"][f"{metric['code']}|*|*"]
        assert {point["period"] for point in points} == {"current", "comparison"}, (
            metric["code"]
        )
    mention_points = trend["series_by_filter"]["mention_rate|*|*"]
    comparison = [point for point in mention_points if point["period"] == "comparison"]
    assert any(point["value"] is not None for point in comparison)


# ---------- 第 1.2 节总体对比（trend_overall） ----------


def _patch_overall_values(monkeypatch, **overrides: dict[str, Any]) -> None:
    """把构造好的原始周期聚合值注入数据集，只测展示层的口径与文案。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    real_builder = context_module.build_report_trend_dataset

    def _spy(db, scope, **kwargs):
        dataset = real_builder(db, scope, **kwargs)
        for key, periods in overrides.items():
            for period, value in periods.items():
                dataset["overall_by_filter"][key][period]["value"] = value
        return dataset

    monkeypatch.setattr(context_module, "build_report_trend_dataset", _spy)


def test_trend_overall_covers_filters_with_two_period_headers(session_factory):
    """总体对比覆盖全部筛选组合；表头带两期真实日期区间（左闭右开转显示末日）。"""
    _seed, context = _trend_context(session_factory)
    overall = context["trend_overall"]

    assert overall["available"] is True
    assert overall["periods"] == {
        "comparison": {"label": "上周", "header": "（2026.08.03 ~ 2026.08.09）上周"},
        "current": {"label": "本周", "header": "（2026.08.10 ~ 2026.08.16）本周"},
    }
    assert set(overall["rows_by_filter"]) == set(
        context["trend_interactive"]["series_by_filter"]
    )
    row = overall["rows_by_filter"]["mention_rate|*|*"]
    assert set(row) == {
        "metric_label",
        "current",
        "comparison",
        "change",
        "change_class",
        "comparable",
    }
    assert row["metric_label"] == "提及率"
    # 默认种子两期目标品牌全部被提及：100.00% → 100.00% 持平
    assert row["current"] == "100.00%"
    assert row["comparison"] == "100.00%"
    assert row["change"] == "持平"
    assert row["change_class"] == "v-flat"
    assert row["comparable"] is True


def test_trend_overall_wording_follows_metric_unit_and_direction(
    session_factory, monkeypatch
):
    """变化文案由指标单位与好坏方向决定，不由数值增减决定。"""
    _patch_overall_values(
        monkeypatch,
        **{
            "mention_rate|*|*": {"current": "0.603", "comparison": "0.556"},
            "comprehensive_rank|*|*": {"current": "1", "comparison": "3"},
            "average_rank|*|*": {"current": "2.5", "comparison": "3.46"},
            "rank_score|*|*": {"current": "0.42", "comparison": "0.55"},
            "top1_rate|*|*": {"current": "0.2", "comparison": None},
        },
    )
    _seed, context = _trend_context(session_factory)
    rows = context["trend_overall"]["rows_by_filter"]

    # 比率：按百分点差值给出两位小数文案
    rate = rows["mention_rate|*|*"]
    assert rate["current"] == "60.30%"
    assert rate["comparison"] == "55.60%"
    assert rate["change"] == "上升 4.70%"
    assert rate["change_class"] == "v-up"
    # 名次位置越小越好：3 → 1 是提升 2 位，不是数值上升
    rank = rows["comprehensive_rank|*|*"]
    assert rank["current"] == "1"
    assert rank["change"] == "提升 2 位"
    assert rank["change_class"] == "v-up"
    # 平均排名是小数名次，按两位小数给出位次差
    average = rows["average_rank|*|*"]
    assert average["current"] == "2.50"
    assert average["change"] == "提升 0.96 位"
    assert average["change_class"] == "v-up"
    # 分值越高越好：0.55 → 0.42 是下降
    score = rows["rank_score|*|*"]
    assert score["change"] == "下降 0.13"
    assert score["change_class"] == "v-down"
    # 任一期缺值即不可比：变化列「—」，不给方向
    missing = rows["top1_rate|*|*"]
    assert missing["current"] == "20.00%"
    assert missing["comparison"] == "—"
    assert missing["change"] == "—"
    assert missing["change_class"] == ""
    assert missing["comparable"] is False


def test_trend_overall_unavailable_without_period_split(session_factory, monkeypatch):
    """没有对比窗口（数据集为空）时整块不可用，模板据此不渲染该表。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    real_builder = context_module.build_report_trend_dataset

    def _spy(db, scope, **kwargs):
        dataset = real_builder(db, scope, **kwargs)
        dataset["overall_by_filter"] = {}
        return dataset

    monkeypatch.setattr(context_module, "build_report_trend_dataset", _spy)
    _seed, context = _trend_context(session_factory)
    overall = context["trend_overall"]
    assert overall["available"] is False
    assert overall["rows_by_filter"] == {}
    assert overall["periods"] == {}


def test_trend_overall_unavailable_without_metrics(session_factory, monkeypatch):
    """无可用趋势 Run（数据集空态）时总体对比同样不可用，且不报错。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module
    from app.geo_monitoring.reports.competitive_periodic_context import (
        _empty_trend_interactive,
    )

    monkeypatch.setattr(
        context_module,
        "build_report_trend_dataset",
        lambda *args, **kwargs: _empty_trend_interactive(),
    )
    _seed, context = _trend_context(session_factory)
    assert context["trend_interactive"]["overall_by_filter"] == {}
    assert context["trend_overall"]["available"] is False
    assert context["trend_overall"]["periods"] == {}


def test_trend_interactive_core_keywords_cover_observed_prompts(session_factory):
    """核心词分组并集精确覆盖有观测 Prompt（含未归类），否则全部序列静默少算。"""
    from app.geo_monitoring.models import CoreKeyword

    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=_TREND_KEYWORD_PROMPT_SPECS,
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    trend = context["trend_interactive"]
    options = trend["core_keywords"]
    assert len(options) == 2
    # 「未归类」必须有稳定非空 value（空串会被前端当成“全部核心词”）
    assert all(item["value"] for item in options)
    assert any(item["label"] == "未归类" for item in options)
    with session_factory() as db:
        keyword_id = db.execute(
            select(CoreKeyword.id).where(CoreKeyword.project_id == seed["project_id"])
        ).scalar_one()
    assert str(keyword_id) in {item["value"] for item in options}

    def _by_date(key: str) -> dict[str, dict[str, Any]]:
        return {point["date"]: point for point in trend["series_by_filter"][key]}

    all_by_date = _by_date("mention_rate|*|*")
    per_option = [_by_date(f"mention_rate|{item['value']}|*") for item in options]
    checked = 0
    for day, point in all_by_date.items():
        if point["value"] is None:
            continue
        # 分母相加 == 全部序列分母 → 每个有观测回答恰好被一个分组计入
        total = sum(int(series[day]["denominator"] or 0) for series in per_option)
        assert total == int(point["denominator"]), day
        checked += 1
    assert checked > 0
    # 两个 Prompt × 两个平台 = 4 条自然样本，全部被并集覆盖
    current_points = [
        point
        for point in all_by_date.values()
        if point["period"] == "current" and point["value"] is not None
    ]
    assert current_points and all(
        int(point["denominator"]) == 4 for point in current_points
    )


def _freeze_scope(session_factory, seed) -> dict[str, Any]:
    """请求受理时物化本行 fresh 范围快照（schema v4，含 trend_filter_scope）。"""
    from app.geo_monitoring.reports.competitive_periodic_scope import (
        build_fresh_periodic_scope_snapshot,
    )
    from app.geo_monitoring.reports.template_registry import COMPETITIVE_PERIODIC_V2

    with session_factory() as db:
        return build_fresh_periodic_scope_snapshot(
            db,
            project_id=seed["project_id"],
            period_start=seed["current_start"].date(),
            period_end=seed["period_end"].date(),
            timezone="Asia/Shanghai",
            template_code=COMPETITIVE_PERIODIC_V2,
            prompt_ids=tuple(seed["prompt_ids"]),
        )


def _frozen_context(session_factory, seed, frozen: dict[str, Any]) -> dict[str, Any]:
    with session_factory() as db:
        return build_competitive_periodic_context(
            db,
            seed["project_id"],
            "weekly",
            seed["current_start"],
            seed["period_end"],
            frozen_scope_snapshot=frozen,
        )


def _current_points_by_denominator(trend: dict[str, Any], key: str) -> list[int]:
    return [
        int(point["denominator"] or 0)
        for point in trend["series_by_filter"][key]
        if point["period"] == "current" and point["value"] is not None
    ]


def test_trend_interactive_frozen_scope_uses_frozen_dimensions(session_factory):
    """冻结 v4 范围：核心词/平台选项来自快照冻结维度，且并集覆盖冻结观测 Prompt。"""
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=_TREND_KEYWORD_PROMPT_SPECS,
    )
    fresh = _freeze_scope(session_factory, seed)
    context = _frozen_context(session_factory, seed, fresh)
    trend = context["trend_interactive"]
    frozen_entries = fresh["trend_filter_scope"]["core_keywords"]
    assert [entry["label"] for entry in frozen_entries] == ["文旅演艺"]
    frozen_values = {str(entry["id"]) for entry in frozen_entries}
    assert frozen_values.issubset({item["value"] for item in trend["core_keywords"]})
    assert trend["platforms"] == [
        {"value": entry["code"], "label": entry["label"]}
        for entry in fresh["trend_filter_scope"]["platforms"]
    ]
    # 冻结条目 Prompt + 未归类 Prompt 全部计入：本期分母 = 2 Prompt × 2 平台
    denominators = _current_points_by_denominator(trend, "mention_rate|*|*")
    assert denominators
    assert all(value == 4 for value in denominators)


def test_trend_interactive_frozen_dimension_survives_reclassification(session_factory):
    """冻结后重新归类核心词：选项与标签仍是冻结维度，且报告不报错。

    冻结分组的「单元格」由快照条目 id 声明，因此冻结后被改挂走的 Prompt 只是
    落在该单元格之外（该核心词序列收窄、极端情况下为空），而不是让报告生成失败；
    「全部核心词」序列仍由分组并集定义，样本不会从总量里丢失。
    """
    from app.geo_monitoring.models import CoreKeyword, Prompt

    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=_TREND_KEYWORD_PROMPT_SPECS,
    )
    fresh = _freeze_scope(session_factory, seed)
    frozen_entry = fresh["trend_filter_scope"]["core_keywords"][0]
    classified_prompt_id, unclassified_prompt_id = seed["prompt_ids"]
    # 冻结之后改动分类：原核心词问题改挂到新建核心词（当前分类与冻结维度不再一致）
    with session_factory() as db:
        new_keyword = CoreKeyword(
            project_id=seed["project_id"], keyword="新核心词", sort_order=5, enabled=True
        )
        db.add(new_keyword)
        db.flush()
        db.get(Prompt, classified_prompt_id).core_keyword_id = new_keyword.id
        db.commit()

    trend = _frozen_context(session_factory, seed, fresh)["trend_interactive"]
    # 选项 / 标签 / value 全部来自冻结维度：不出现冻结后新建的核心词
    assert [item["label"] for item in trend["core_keywords"]] == [
        frozen_entry["label"],
        "未归类",
    ]
    assert trend["core_keywords"][0]["value"] == str(frozen_entry["id"])
    # 被改挂走的唯一 Prompt 已不在该核心词的单元格内 → 冻结核心词序列收窄为空
    frozen_key = f"mention_rate|{frozen_entry['id']}|*"
    assert _current_points_by_denominator(trend, frozen_key) == []
    # 全部序列仍覆盖两个 Prompt（并集口径，样本不丢）
    all_denominators = _current_points_by_denominator(trend, "mention_rate|*|*")
    assert all_denominators and set(all_denominators) == {4}


def test_trend_interactive_frozen_dimension_survives_keyword_soft_delete(
    session_factory,
):
    """冻结后软删除核心词：冻结分组与序列保持不变（重试口径不漂移）。"""
    from app.geo_monitoring.models import CoreKeyword

    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=_TREND_KEYWORD_PROMPT_SPECS,
    )
    fresh = _freeze_scope(session_factory, seed)
    frozen_entry = fresh["trend_filter_scope"]["core_keywords"][0]
    with session_factory() as db:
        keyword = db.get(CoreKeyword, int(frozen_entry["id"]))
        keyword.is_deleted = True
        db.commit()

    trend = _frozen_context(session_factory, seed, fresh)["trend_interactive"]
    assert [item["label"] for item in trend["core_keywords"]] == [
        frozen_entry["label"],
        "未归类",
    ]
    frozen_key = f"mention_rate|{frozen_entry['id']}|*"
    frozen_denominators = _current_points_by_denominator(trend, frozen_key)
    assert frozen_denominators and set(frozen_denominators) == {2}
    all_denominators = _current_points_by_denominator(trend, "mention_rate|*|*")
    assert all_denominators and set(all_denominators) == {4}


def test_trend_interactive_partial_retag_keeps_generating(session_factory):
    """多 Prompt 冻结组只被改走一个 Prompt：生成不得失败，冻结标签/单元格不变。

    冻结分组把条目 ``id`` 作为已声明单元格，数据集不再按当前归类解析该组，
    因此不会触发「同组跨越多个 core_keyword_id」硬失败（旧实现会让本行报告
    在生成与每次重试时都 ValueError）。
    """
    from app.geo_monitoring.models import CoreKeyword, Prompt

    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=[
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": "文旅演艺"},
            {"code": "p2", "text": "夏季亲子游怎么选？", "core_keyword": "文旅演艺"},
            {"code": "p3", "text": "小众目的地怎么挑？", "core_keyword": None},
        ],
    )
    fresh = _freeze_scope(session_factory, seed)
    frozen_entry = fresh["trend_filter_scope"]["core_keywords"][0]
    assert len(frozen_entry["prompt_ids"]) == 2
    # 冻结之后只把其中一个 Prompt 改挂到新建核心词（部分改挂）
    with session_factory() as db:
        other_keyword = CoreKeyword(
            project_id=seed["project_id"], keyword="新核心词", sort_order=7, enabled=True
        )
        db.add(other_keyword)
        db.flush()
        db.get(Prompt, frozen_entry["prompt_ids"][0]).core_keyword_id = other_keyword.id
        db.commit()

    context = _frozen_context(session_factory, seed, fresh)  # 不得抛错
    trend = context["trend_interactive"]
    assert [item["label"] for item in trend["core_keywords"]] == [
        frozen_entry["label"],
        "未归类",
    ]
    assert trend["core_keywords"][0]["value"] == str(frozen_entry["id"])
    # 冻结单元格（声明的 id）只收录仍留在该核心词上的 Prompt：1 Prompt × 2 平台
    frozen_key = f"mention_rate|{frozen_entry['id']}|*"
    frozen_denominators = _current_points_by_denominator(trend, frozen_key)
    assert frozen_denominators and set(frozen_denominators) == {2}


def test_combined_scope_resolved_once_per_build(session_factory, monkeypatch):
    """合并两期 scope 每份报告只解析一次（状态/缺口与交互数据集共用同一 cohort）。"""
    import app.geo_monitoring.reports.competitive_periodic_context as context_module

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    calls: list[dict[str, Any]] = []
    real_resolve = context_module.resolve_observation_scope

    def _counting_resolve(db, request):
        calls.append({"start_at": request.start_at, "end_at": request.end_at})
        return real_resolve(db, request)

    monkeypatch.setattr(context_module, "resolve_observation_scope", _counting_resolve)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert len(calls) == 1, calls
    assert context["trend_series"]["points"]["mention_rate"]
    assert context["trend_interactive"]["series_by_filter"]["mention_rate|*|*"]


def test_frozen_and_live_paths_share_unclassified_option(session_factory):
    """冻结路径与实时路径的「未归类」选项必须完全一致（同一份筛选策略）。"""
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=_TREND_KEYWORD_PROMPT_SPECS,
    )
    fresh = _freeze_scope(session_factory, seed)
    frozen_trend = _frozen_context(session_factory, seed, fresh)["trend_interactive"]
    with session_factory() as db:
        live_context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    live_trend = live_context["trend_interactive"]
    assert frozen_trend["core_keywords"] == live_trend["core_keywords"]
    unclassified = [
        item for item in frozen_trend["core_keywords"] if item["label"] == "未归类"
    ]
    assert unclassified and unclassified[0]["value"] == "unclassified"
    assert sorted(frozen_trend["series_by_filter"]) == sorted(
        live_trend["series_by_filter"]
    )


def test_trend_interactive_unclassified_excludes_other_exclusions(session_factory):
    """未归类只收「无核心词」的 Prompt：因软删除被排除的 Prompt 不得被扫入。

    补集实现（观测集 − 已归类集）会把「已软删除、仍关联核心词」的 Prompt 扫进未归类，
    使同一分组跨越 NULL 与核心词两个 ``core_keyword_id``，触发数据集校验并把报告
    生成打成失败；因此用「生成成功 + 未归类分母」双向断言区分两种实现。
    """
    from app.geo_monitoring.models import Prompt

    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=[
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": "文旅演艺"},
            {"code": "p2", "text": "夏季亲子游怎么选？", "core_keyword": None},
            {"code": "p3", "text": "小众目的地怎么挑？", "core_keyword": "文旅演艺"},
        ],
    )
    # 冻结前软删除 p3：它仍有观测、仍关联核心词，但不属于冻结维度
    with session_factory() as db:
        db.get(Prompt, seed["prompt_ids"][2]).is_deleted = True
        db.commit()
    fresh = _freeze_scope(session_factory, seed)
    context = _frozen_context(session_factory, seed, fresh)
    trend = context["trend_interactive"]
    labels = [item["label"] for item in trend["core_keywords"]]
    assert labels == ["文旅演艺", "未归类"]
    unclassified = next(
        item["value"] for item in trend["core_keywords"] if item["label"] == "未归类"
    )
    # 未归类只含 p2（1 Prompt × 2 平台）；p3 的样本不得被扫入
    assert set(_current_points_by_denominator(trend, f"mention_rate|{unclassified}|*")) == {2}
    # 全部序列 = 冻结维度 p1 + 未归类 p2 = 2 Prompt × 2 平台（p3 被软删除排除）
    assert set(_current_points_by_denominator(trend, "mention_rate|*|*")) == {4}


def test_trend_interactive_available_for_monthly_report(session_factory):
    """月报 / 季报共用同一模板：交互数据集不可为空，第 1.2 节不得留白。"""
    seed = seed_competitive_periodic_project(
        session_factory, report_type="monthly", current_start=MONTH_START
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "monthly", seed["current_start"], MONTH_END
        )
    trend = context["trend_interactive"]
    assert trend["default_selection"]["metric_code"] == "mention_rate"
    points = trend["series_by_filter"]["mention_rate|*|*"]
    assert points
    assert {point["period"] for point in points} == {"current", "comparison"}


def test_trend_interactive_section_status_kept_for_trend_series(session_factory):
    """#10：章节状态码保持 trend_series，不新增平行状态键。"""
    _seed, context = _trend_context(session_factory)
    assert set(context["section_statuses"]) == {
        "overview",
        "periodic_comparison",
        "trend_series",
        "platform_snapshots",
        "competitor_board",
        "sample_coverage",
        "source_optimization",
        "work_citation_tracking",
        "work_citation_summary",
        "work_citation_history",
    }
    assert context["section_statuses"]["trend_series"]["status"] in {
        "complete",
        "partial",
    }
