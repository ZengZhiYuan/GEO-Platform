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


def _set_projection_read(monkeypatch, enabled: bool) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_READ_ENABLED", str(enabled).lower()
    )
    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_ENABLED", str(enabled).lower()
    )
    get_settings.cache_clear()


def _seed_cited_works(
    session_factory, project_id: int, prompt_id: int, run_id: int
) -> None:
    """7 篇作品：1 篇上周发布本周被引 6 次 + 6 篇本周发布（引用 5..0 次）。

    ``run_id`` 必须是报告选中 Run 的真实 ID（作品引用按报告 Run 并集过滤）。"""
    from app.geo_monitoring.models import TrackedWork, WorkCitationEvent
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    with session_factory() as db:
        obs_seq = [0]

        def work(title: str, published_at, url: str) -> TrackedWork:
            w = TrackedWork(
                project_id=project_id,
                title=title,
                source_url=url,
                normalized_url=url,
                url_match_version=1,
                url_match_hash=f"hash-{title}",
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=published_at,
                published_at_source="article_record",
                link_status="normal",
            )
            db.add(w)
            return w

        def event(w: TrackedWork, when) -> None:
            obs_seq[0] += 1
            db.add(
                WorkCitationEvent(
                    project_id=project_id,
                    work_id=w.id,
                    observation_id=w.id * 1000 + obs_seq[0],
                    run_id=run_id,
                    prompt_id=prompt_id,
                    platform_code="qwen",
                    business_at=when,
                    stat_date=when.date(),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )

        old = work(
            "上周发布作品",
            datetime(2026, 8, 3, 10, 0, 0, tzinfo=sh),
            "https://example.com/old",
        )
        db.flush()
        for _ in range(6):
            event(old, datetime(2026, 8, 13, 9, 0, 0, tzinfo=sh))
        for i in range(5, -1, -1):  # 作品i 引用 (5-i) 次
            w = work(
                f"作品{i}",
                datetime(2026, 8, 12, 10, 0, 0, tzinfo=sh),
                f"https://example.com/w{i}",
            )
            db.flush()
            for _ in range(5 - i):
                event(w, datetime(2026, 8, 13, 9, 0, 0, tzinfo=sh))
        db.commit()


def test_html_work_details_limited_and_sample_cards(session_factory, monkeypatch):
    """2.3 仅渲染 5 行 + 节选说明；2.4 卡片含非上周新发标记、发布平台、URL、问题清单。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_cited_works(
        session_factory,
        seed["project_id"],
        seed["prompt_ids"][0],
        seed["current_run_ids"][0],
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    html = render_competitive_html(context)
    # 2.3：6 篇本周发布作品只展示 5 行 + 说明（标题同时出现在 2.4 卡片 <strong>，
    # 因此按 <td> 表格单元格精确计数）
    assert "按引用次数展示前 5 篇作品" in html
    assert html.count("<td>作品0</td>") == 1
    assert html.count("<td>作品4</td>") == 1
    assert "<td>作品5</td>" not in html
    # 2.4：上周发布作品进入样本并标注非上周新发，字段齐全
    assert "上周发布作品" in html
    assert "非上周新发" in html
    assert "https://example.com/old" in html
    assert "发布平台：示例站点" in html
    assert "哪个文旅品牌更值得推荐？" in html   # seed 的 Prompt 问题文本
    assert "本周期引用 6 次" in html
    # 范围相关文本不再出现
    assert "query_scope" not in html
    assert "引用范围" not in html


def _context_with_v2_source_optimization(session_factory) -> dict:
    """注入 v2 issues 形式的第 3 章 section（与 Worker 持久化结果同构）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    context["source_optimization"] = {
        "status": {
            "status": "complete",
            "reason_code": "complete",
            "reason": "信源优化分析完整",
        },
        "overall_analysis": "本期整体优化方向以补齐引用短板为主",
        "issues": [
            {
                "source_key": "travel.example",
                "source_name": "旅行站",
                "source_type": "ota_travel",
                "source_type_name": "OTA/旅行平台",
                "citation_count": 3,
                "priority": "P0",
                "problem": "travel.example 当前引用主要来自单一平台，覆盖不足",
                "how_to_optimize": "建议在 travel.example 补充目的地专题与实用问答内容",
                "article_plan": ["发布目的地选择方法文章", "发布高频问题实用问答"],
                "expected_platforms": ["qwen"],
                "expected_platforms_text": "通义千问",
                "recommendation": "建议优先补齐高频问题对应内容以提升引用覆盖",
            }
        ],
        "note": (
            "信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于"
            "第 1、2 章事实生成；建议仅供后续优化执行参考。"
        ),
    }
    return context


def test_html_uses_business_advice_labels_and_hides_template_metadata(session_factory):
    """第 3 章统一业务标签：问题 / 怎么优化 / 发什么文章 / 预期上升平台 / 建议。"""
    html = render_competitive_html(
        _context_with_v2_source_optimization(session_factory)
    )
    for expected in ("问题", "怎么优化", "发什么文章", "预期上升平台", "建议"):
        assert expected in html
    for forbidden in (
        "核心问题",
        "信源问题",
        "预期拉动平台",
        "预期上升的平台",
        "建议目标",
        "模板：competitive_periodic_v2",
        "partial",
        "completed",
        "query_scope",
        "查询范围为",
    ):
        assert forbidden not in html, f"业务报告不得出现: {forbidden}"
    # 3.1 与 3.2 复用同一问题对象（同文案只出现两次：表格行 + 方案卡）
    problem_text = "travel.example 当前引用主要来自单一平台，覆盖不足"
    assert html.count(problem_text) == 2
    recommendation = "建议优先补齐高频问题对应内容以提升引用覆盖"
    assert html.count(recommendation) == 2
    # 页脚保留来源列表且不含模板代码
    assert "来源：监测数据大盘、作品引用追踪、报告 LLM 信源优化分析" in html
    assert "模板：" not in html


def test_html_render_rejects_forbidden_visible_terms(session_factory):
    """渲染出口最终防线：LLM 内容命中禁用词时拒绝交付（预览与 PDF 共用）。"""
    from app.geo_monitoring.reports.competitive_periodic_renderer import (
        CompetitivePeriodicRenderError,
    )

    context = _context_with_v2_source_optimization(session_factory)
    context["source_optimization"]["issues"][0]["recommendation"] = "建议目标：提升引用覆盖"
    with pytest.raises(CompetitivePeriodicRenderError):
        render_competitive_html(context)


def test_html_render_uses_shared_forbidden_terms_constant():
    """Prompt 输出校验与渲染防线复用同一禁用词常量，不维护两套词表。"""
    import app.geo_monitoring.reports.competitive_periodic_renderer as renderer_mod
    from app.geo_monitoring.reports.report_source_optimization import (
        REPORT_FORBIDDEN_VISIBLE_TERMS,
    )

    assert renderer_mod.REPORT_FORBIDDEN_VISIBLE_TERMS is REPORT_FORBIDDEN_VISIBLE_TERMS
