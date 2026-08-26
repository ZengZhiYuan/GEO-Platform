"""二期竞争周期报告 HTML 渲染测试（改版：文章流 + 蓝色高端风）。

断言：章节标题 / 封面与目标版式元素 / 蓝色设计令牌 / 状态提示 / 空章节不消失 /
普通文本转义 / 无外网资源引用 / 内联 SVG / 动态周期标签。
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
        "GEO 运营周报",
        "1. 数据概览",
        "1.1 核心指标环比",
        "1.2 趋势图",
        "1.3 分平台快照",
        "1.4 竞品对比",
        "1.5 样本规模",
        "2. 文章引用追踪（GEO 作品）",
        "2.1 上周作品效果概览",
        "2.2 发布信源引用表现（上周新发）",
        "2.3 上周作品明细（节选）",
        "2.4 有效引用样本（含上周之前仍在生效的作品）",
        "2.5 作品引用总结与行动建议",
        "3. 指标分析（优化哪个信源）",
        "3.1 本期优化优先级",
        "3.2 逐信源优化方案",
    ):
        assert expected in html, f"缺少章节标题: {expected}"


def test_html_chapter_order_and_footer_source(session_factory):
    """章节顺序固定：1 数据概览 → 2 文章引用追踪 → 3 指标分析；页脚不再出现生成域投影。"""
    html = _render_weekly(session_factory)
    assert html.index("2. 文章引用追踪（GEO 作品）") < html.index(
        "3. 指标分析（优化哪个信源）"
    )
    assert "生成域优化投影" not in html
    assert "报告 LLM 信源优化分析" in html


def test_html_contains_target_layout_elements(session_factory):
    html = _render_weekly(session_factory)
    assert "数据窗口" in html                      # 数据窗口 note
    assert "目录" in html                          # 目录
    assert "class=\"kpi-grid\"" in html and html.count("class=\"kpi-card\"") == 4  # 封面 4 KPI
    assert "最强" in html and "最弱" in html        # 平台结论句
    assert 'fill="#5E6B7A">08-10</text>' in html     # 趋势图 x 轴逐点日期标签（MM-DD）
    assert 'class="legend"' in html              # 图例容器（trend_series.series 存在时渲染）
    assert "GEO 品牌竞争分析周报" in html
    assert "2026 年第 33 周" in html


def test_html_styles_blue_design(session_factory):
    html = _render_weekly(session_factory)
    assert "#14508C" in html or "var(--accent)" in html
    assert "--accent-soft" in html
    assert "#D7E6F6" in html                        # 浅蓝表头
    assert "border-radius" in html                  # 圆角（表格/卡片）
    assert "break-after: avoid" in html             # 打印：小节标题不孤悬（h3 紧随内容）


def test_html_no_status_pills_under_titles(session_factory):
    """模块标题下不再渲染状态胶囊（complete 等）；非完整状态以正文说明行提示。"""
    html = _render_weekly(session_factory)
    assert "status-" not in html, "模块标题下不得再出现状态胶囊"
    # 章节状态信息不再以胶囊/原因行重复出现
    assert "数据完整" not in html
    assert "两期口径一致，环比有效" not in html
    # 未接入/无数据章节仍必须提示（状态理由文本保留在章节内）
    assert "正式报告生成时形成信源优化分析" in html
    assert "尚未登记作品" in html
    assert "自动得出" in html or "非人工录入" in html
    assert "作品引用追踪计算数据" in html


def test_html_not_comparable_renders_reason(session_factory):
    html = _render_weekly(session_factory, previous_runs=[])
    assert "不可比" in html
    assert "上期无有效观测数据" in html


def test_html_dates_are_local_compact(session_factory):
    """时间显示：上海时区 'YYYY-MM-DD HH:MM:SS'，无 T/时区偏移/毫秒。"""
    import re

    html = _render_weekly(session_factory)
    # 封面本期/对比窗口与数据窗口 note 使用上海本地时间
    assert "2026-08-10 00:00:00" in html
    assert "2026-08-03 00:00:00" in html
    # 左闭右开：结束时刻展示为 (end - 1s)
    assert "2026-08-16 23:59:59" in html
    # 不允许出现 ISO 带 T 的日期、时区偏移或微秒
    assert not re.search(r"\d{4}-\d{2}-\d{2}T", html)
    assert "+00:00" not in html and "+08:00" not in html
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", html)


def test_html_escapes_user_content(session_factory):
    # 恶意内容注入：KPI 当前值等必须转义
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
    assert "<svg" in html and "xmlns" in html
    assert "stroke-dasharray" in html


def test_html_handles_monthly_and_quarterly_titles(session_factory):
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    for report_type, start, end, expected, period_word in (
        ("monthly", datetime(2026, 8, 1, 0, 0, 0, tzinfo=sh), datetime(2026, 9, 1, 0, 0, 0, tzinfo=sh), "GEO 品牌竞争分析月报", "本月"),
        ("quarterly", datetime(2026, 7, 1, 0, 0, 0, tzinfo=sh), datetime(2026, 10, 1, 0, 0, 0, tzinfo=sh), "GEO 品牌竞争分析季报", "本季"),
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
        # 封面日期行周期感知：月报「本月」、季报「本季」，不再出现「本周」
        assert period_word in html
        assert "本周" not in html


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


def test_html_cover_removes_debug_scope_line(session_factory):
    """封面不再输出「平台：N 个平台端点 · Prompt 集：M · selection_rule」调试口径行。"""
    html = _render_weekly(session_factory)
    assert "time-window compatible" not in html
    assert "个平台端点" not in html
    assert "Prompt 集：" not in html


def test_html_rate_cells_rendered_percent(session_factory):
    """1.3 分平台快照与 1.4 竞品对比中的率指标以百分比展示（50% 而非 0.5）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    platform = context["platform_snapshots"]["platforms"][0]["analysis"]
    platform["brand_mention_rate"] = "0.4528"
    platform["share_of_voice"] = "0.1234"
    board = context["competitor_board"]
    board["target"]["mention_rate"] = "0.8765"
    board["target"]["top1_rate"] = "0.0500"
    html = render_competitive_html(context)
    assert "45.28%" in html
    assert "12.34%" in html
    assert "87.65%" in html
    assert "5%" in html  # 0.0500 → 5%
    for raw in ("0.4528", "0.1234", "0.8765", "0.0500"):
        assert raw not in html


def test_html_negative_rate_change_direction(session_factory):
    """率指标环比为负（-6.72%）时：变化列降类显示，方向列「下降」，封面 KPI 徽章 delta-down。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    context["periodic_comparison"]["rows"][0]["change"] = "-6.72%"
    context["overview"]["kpis"][0]["change"] = "-2.68%"
    html = render_competitive_html(context)
    assert "-6.72%" in html
    assert "v-down" in html                       # 1.1 变化列：负值降类
    assert "<td>下降</td>" in html                # 1.1 方向列
    assert "delta-down" in html                   # 封面 KPI 徽章


def test_html_template_adjustments(session_factory):
    """模板调整：目录编号不叠加、无有数据日、无 query_scope/引用范围/数据范围、无章节分页。"""
    html = _render_weekly(session_factory)
    # 目录：<ol> 自动编号 + 文本无手写数字 → "1. 数据概览"
    assert '<li><a href="#s1">数据概览</a></li>' in html
    assert '<li><a href="#s2">文章引用追踪（GEO 作品）</a></li>' in html
    assert '<li><a href="#s3">指标分析（优化哪个信源）</a></li>' in html
    # 数据窗口 note 与页脚不再暴露 query_scope 状态
    assert "query_scope" not in html
    assert "引用范围" not in html
    # 样本模块无「有数据日 / 无数据日」
    assert "有数据日" not in html
    # 2.2 无「数据范围」列
    assert "数据范围" not in html
    # 打印不再强制每章分页
    assert "break-before: page" not in html
