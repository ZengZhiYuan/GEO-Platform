"""二期竞争周期报告 HTML 渲染测试。

断言：章节标题 / 表头 / 状态提示 / 动态周期标签齐全；空章节不消失；普通文本转义；
无外网资源引用。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)


def _render_weekly(session_factory, **kwargs) -> str:
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly", **kwargs)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    return render_competitive_html(context)


def test_html_contains_core_section_headers(session_factory):
    html = _render_weekly(session_factory)
    for expected in (
        "01 数据概览",
        "1.1 核心指标环比",
        "1.2 趋势图",
        "1.3 平台快照",
        "1.4 品牌与竞品对比",
        "1.5 监测数据概览说明",
        "02 指标分析与优化信源",
        "03 作品引用追踪",
        "3.2 作品引用明细",
        "3.3 有效引用样例",
        "3.4 作品引用总结与行动建议",
    ):
        assert expected in html, f"缺少章节标题: {expected}"


def test_html_contains_dynamic_labels_and_values(session_factory):
    html = _render_weekly(session_factory)
    assert "GEO 品牌竞争分析周报" in html
    assert "2026 年第 33 周" in html
    assert "目标品牌" in html
    assert "竞品A" in html
    assert "通义千问" in html
    assert "DeepSeek" in html
    assert "提及率" in html
    assert "Top10 提及率" in html


def test_html_contains_status_pills(session_factory):
    html = _render_weekly(session_factory)
    # 未接入/无数据章节必须显示状态提示，不能消失
    assert 'class="status-pill status-not_configured"' in html
    assert "未生成优化分析" in html
    assert "尚未登记作品" in html
    # 完整章节状态
    assert 'class="status-pill status-complete"' in html
    # 3.4 自动总结标注（非人工录入）
    assert "作品引用追踪计算数据" in html


def test_html_not_comparable_renders_reason(session_factory):
    html = _render_weekly(session_factory, previous_runs=[])
    assert "不可比" in html
    assert "上期无有效观测数据" in html


def test_html_escapes_user_content(session_factory):
    # 恶意内容注入：品牌名/理由等必须转义
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    context["overview"]["kpis"][0]["current"] = '<script>alert(1)</script>'
    html = render_competitive_html(context)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_html_has_no_external_resources(session_factory):
    html = _render_weekly(session_factory)
    # 仅内联 SVG 命名空间允许 http://www.w3.org；其余外链一律禁止
    normalized = html.replace("http://www.w3.org/2000/svg", "SVG-NS")
    for forbidden in ("http://", "https://", "src=", "@import", "url(", "<script"):
        assert forbidden not in normalized, f"模板不得引用外部资源: {forbidden}"


def test_html_trend_svg_inline(session_factory):
    html = _render_weekly(session_factory)
    assert "<svg" in html
    assert "xmlns" in html


def test_html_handles_monthly_and_quarterly_titles(session_factory):
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    for report_type, start, end, expected in (
        ("monthly", datetime(2026, 8, 1, 0, 0, 0, tzinfo=sh), datetime(2026, 9, 1, 0, 0, 0, tzinfo=sh), "GEO 品牌竞争分析月报"),
        ("quarterly", datetime(2026, 7, 1, 0, 0, 0, tzinfo=sh), datetime(2026, 10, 1, 0, 0, 0, tzinfo=sh), "GEO 品牌竞争分析季报"),
    ):
        seed = seed_competitive_periodic_project(
            session_factory, report_type=report_type, current_start=start
        )
        with session_factory() as db:
            context = build_competitive_periodic_context(
                db, seed["project_id"], report_type, start, end
            )
        html = render_competitive_html(context)
        assert expected in html
