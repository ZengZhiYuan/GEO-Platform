"""二期竞争周期报告 context 构建测试（第 1 章 + 章节状态 + 叙述组装）。

覆盖：周/月/季 context 顶层结构、KPI 复用统一口径（空分母 null）、可比性传播、
趋势粒度（周=日、月=周、季=月）、竞品只含 target+启用竞品、样本量、无 LLM 调用、
无上期数据时 partial 报告、无竞品状态、上期空缺 reason code。
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sqlalchemy import select

from app.geo_monitoring.reports.competitive_periodic_context import (
    _build_trend_svg,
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
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)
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
    assert trend["svg"] is not None
    assert trend["svg"].startswith("<svg")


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
    """趋势缺失时点保留为 gap（不补零），SVG 断线。"""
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
    assert trend["status"]["status"] == "partial"
    assert trend["gaps"] > 0


def test_platform_insights_anchored_with_generation_time(session_factory):
    """平台洞察：锚点 Run + 生成时间（AgentExecution.finished_at 推导）+ 非确定性标签。"""
    from datetime import timedelta

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.observation_models import PlatformInsight
    from app.geo_monitoring.services.analysis import AgentExecution

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        run = db.get(MonitorRun, seed["current_run_ids"][0])
        insight = PlatformInsight(
            id=next_segment_id(),
            run_id=run.id,
            platform_code="qwen",
            insight_code="platform_summary",
            analysis_version=1,
            status="success",
            content_json={
                "risk": "medium",
                "insights": {
                    "summary": "洞察文案：平台场景覆盖不足",
                    "mention_rate": "0.99",  # 故意错误数值，不得成为 KPI
                    "suggestions": [
                        {"title": "补齐场景内容", "detail": "围绕低分场景补充权威问答"}
                    ],
                },
            },
        )
        db.add(insight)
        db.add(
            AgentExecution(
                run_id=run.id,
                platform_code="qwen",
                agent_code="generate_insights",
                status="success",
                schema_version="1.0",
                input_snapshot={},
                output_json={},
                started_at=datetime(2026, 8, 11, 8, 0, 0, tzinfo=SHANGHAI),
                finished_at=datetime(2026, 8, 11, 8, 1, 0, tzinfo=SHANGHAI),
            )
        )
        db.commit()
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
        section = context["platform_insights"]
    assert section["status"]["status"] == "complete"
    assert section["anchor_run_id"] == run.id
    assert len(section["insight_items"]) == 1
    item = section["insight_items"][0]
    assert item["platform_code"] == "qwen"
    assert item["risk"] == "medium"
    assert "平台场景覆盖不足" in item["summary"]
    assert item["suggestions"][0]["title"] == "补齐场景内容"
    assert item["generated_at"] is not None
    # 洞察不进入确定性 KPI / 叙述
    overview_summary = " ".join(context["overview"]["summary"])
    assert "平台场景覆盖不足" not in overview_summary
    assert context["overview"]["kpis"][0]["current"] != "99.00%"


def test_platform_insights_not_configured_without_data(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    section = context["platform_insights"]
    assert section["status"]["status"] == "not_configured"
    assert section["insight_items"] == []
    assert context["section_statuses"]["platform_insights"]["status"] == "not_configured"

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


def _svg_points(period: str, values: list[float | None]) -> list[dict[str, Any]]:
    return [
        {"label": f"2026-08-{10 + i:02d}", "value": v, "period": period, "gap": v is None}
        for i, v in enumerate(values)
    ]


def test_p14_svg_breaks_at_gaps():
    points = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, None, 0.7])
    svg = _build_trend_svg({"mention_rate": points})
    assert svg is not None
    assert svg.count("<polyline") == 2  # 两段，不跨缺口连线


def test_svg_renders_three_series_and_split():
    full = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, 0.65])
    svg = _build_trend_svg(
        {"mention_rate": full, "top1_rate": full, "share_of_voice": full}
    )
    assert svg.count("<polyline") == 3
    assert "#14508C" in svg and "#4777E6" in svg and "#B7791F" in svg
    assert 'stroke-dasharray="4 4"' in svg
    # P2-6：上周/本周分隔虚线只输出一条（以 mention_rate 首个 current 点计算）
    assert svg.count("stroke-dasharray") == 1
    assert "上周" in svg and "本周" in svg


def test_svg_flat_series_centered_not_bottom_aligned():
    """P2-3：全部同值点（span==0）时折线画在绘图区垂直中点，不贴底边。

    绘图区垂直中点 y = height - pad - 0.5 * (height - 2*pad) = 220-40-70 = 110.0；
    旧实现把同值线画在 y = height - pad = 180.0（底边）且与四条网格线混淆。
    """
    full = _svg_points("previous", [0.5, 0.5]) + _svg_points("current", [0.5, 0.5])
    svg = _build_trend_svg({"mention_rate": full})
    assert svg is not None
    match = re.search(r'<polyline[^>]*points="([^"]+)"', svg)
    assert match is not None, "同值点也应画出折线"
    y_vals = [float(pair.split(",")[1]) for pair in match.group(1).split()]
    assert y_vals and all(abs(y - 110.0) < 1e-9 for y in y_vals), y_vals
    # 网格线标签按该常数输出（四线同值 50%，不再与底边混淆）
    assert svg.count("50%") == 4


def test_svg_returns_none_when_all_gaps():
    assert _build_trend_svg({"mention_rate": []}) is None


def test_trend_section_series_contract(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    trend = context["trend_series"]
    assert [s["code"] for s in trend["series"]] == [
        "mention_rate", "top1_rate", "share_of_voice"
    ]
    assert "svg" in trend and trend["svg"]  # 富数据夹具下应有图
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
    """本品牌领先竞品：领先量为差距百分点（|target-leader|×100），非竞品提及率百分比。"""
    summary = _competitor_summary(
        {"brand_name": "目标品牌", "mention_rate": "0.9000"},
        [{"brand_name": "竞品A", "mention_rate": "0.8000"}],
    )
    assert "本品牌提及率 90%" in summary
    assert "领先竞品「竞品A」10.0 个百分点" in summary


def test_competitor_summary_tie_outputs_flat_sentence():
    """P1-3：本品牌与最强竞品提及率相同（target==leader）：输出持平句，不再输出「落后 0.0 个百分点」。"""
    summary = _competitor_summary(
        {"brand_name": "目标品牌", "mention_rate": "0.8000"},
        [{"brand_name": "竞品A", "mention_rate": "0.8000"}],
    )
    assert "本品牌与竞品「竞品A」提及率持平（80%）" in summary
    assert "落后" not in summary
