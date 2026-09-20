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
    HISTORY_PROMPT_SPECS,
    seed_competitive_periodic_project,
    seed_history_cited_works,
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
    assert 'class="legend"' in html              # 1.2 本期/上期图例容器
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
    # 报告完全自包含：无 CDN / 外链 / 远程字体 / 运行时请求（内联脚本与内联 SVG 允许）
    for forbidden in (
        "http://",
        "https://",
        "src=",
        "@import",
        "url(",
        "<link",
        "<img",
        "<iframe",
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "importScripts",
        "echarts",
        "Chart.js",
    ):
        assert forbidden not in html, f"模板不得引用外部资源: {forbidden}"


def test_html_trend_chart_is_inline_svg_and_script(session_factory):
    html = _render_weekly(session_factory)
    assert "<svg" in html and 'id="trend-chart"' in html
    assert "createElementNS" in html          # 内联 SVG 由原生脚本绘制
    assert 'type="application/json" id="trend-data"' in html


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


# ---------- 2.6 全部追踪文章历史引用数据 ----------

_2_6_TITLE = "2.6 全部追踪文章历史引用数据"
_CH3_TITLE = "3. 指标分析（优化哪个信源）"


def _render_weekly_with_history(session_factory, *, count: int = 6) -> tuple[str, list[int]]:
    """周报 context + 富数据历史被引作品（6 篇，含长 URL / 无发布时间 / 长问题）。"""
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        prompt_specs=HISTORY_PROMPT_SPECS,
    )
    work_ids = seed_history_cited_works(session_factory, seed, count=count)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    return render_competitive_html(context), work_ids


def test_html_history_section_position_and_all_cards(session_factory):
    """2.6 位于 2.5 与第 3 章之间；6 篇全部渲染，字段完整且不截断。"""
    html, work_ids = _render_weekly_with_history(session_factory)

    assert html.index("2.5 作品引用总结与行动建议") < html.index(_2_6_TITLE)
    assert html.index(_2_6_TITLE) < html.index(_CH3_TITLE)
    section_2_6 = html[html.index(_2_6_TITLE) : html.index(_CH3_TITLE)]

    # 6 篇全部渲染（不截断为前 5）
    assert section_2_6.count('class="card history-citation-card"') == 6
    for index in range(6):
        assert f"历史被引文章{index + 1}" in section_2_6
    # 2.6 不展示「非上周新发」标签
    assert "非上周新发" not in section_2_6
    # 说明文案给出全量篇数
    assert "仅展示至少被引用 1 次的文章，共 6 篇" in section_2_6

    # 字段完整：标题 / 发布平台 / 发布时间 / 引用平台 / URL / 引用次数 / 最近引用 / 问题
    assert "历史引用 7 次" in section_2_6
    assert "发布平台：示例站点" in section_2_6
    assert "引用平台：DeepSeek、通义千问" in section_2_6
    assert "https://example.com/h1" in section_2_6
    # 第 2 篇 source_name 为空：回退域名
    assert "发布平台：example.com" in section_2_6
    # 第 6 篇无发布时间：展示 ——
    assert "发布时间：—" in section_2_6
    # 长问题完整输出（不截断、不省略）
    assert "涉及问题（2 个）：" in section_2_6
    assert "请比较各文旅品牌在夏季亲子游场景下的服务体验" in section_2_6
    # 长 URL 完整输出
    assert "https://example.com/very/long/path/segment-abcdefghij/" in section_2_6


def test_html_history_cards_are_self_describing_and_print_safe(session_factory):
    """卡片样式：独立 class、长文本换行、打印不跨页拆断。"""
    html, _work_ids = _render_weekly_with_history(session_factory)
    assert ".history-citation-card p { margin: 6px 0; overflow-wrap: anywhere; }" in html
    assert ".history-citation-card .src { word-break: break-all; }" in html
    assert "break-inside: avoid" in html


def test_html_history_escapes_user_content(session_factory):
    """恶意标题 / URL / 问题文本一律转义（Jinja autoescape，不使用 safe）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    context["work_citation_history"] = {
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
                "work_id": 1,
                "work_title": '<script>alert("t")</script>',
                "tracking_started_at": "2026-06-01T00:00:00Z",
                "publish_platform": '<img src=x onerror="p">',
                "published_at": "2026-07-01 10:00:00",
                "url": 'https://example.com/"><script>alert("u")</script>',
                "citing_platforms": ['<b>平台</b>'],
                "question_count": 1,
                "questions": ['<script>alert("q")</script>'],
                "citation_count": 3,
                "last_cited_at": "2026-08-13 09:00:00",
            }
        ],
    }
    html = render_competitive_html(context)
    section_2_6 = html[html.index(_2_6_TITLE) : html.index(_CH3_TITLE)]
    assert "<script>alert" not in section_2_6
    assert "<img" not in section_2_6
    assert "&lt;script&gt;" in section_2_6
    assert "&lt;b&gt;平台&lt;/b&gt;" in section_2_6
    assert "历史引用 3 次" in section_2_6


def test_html_history_empty_state_without_tracked_works(session_factory):
    """空态一：项目没有任何未删除追踪作品。"""
    html = _render_weekly(session_factory)
    section_2_6 = html[html.index(_2_6_TITLE) : html.index(_CH3_TITLE)]
    assert "当前尚未登记可追踪文章。" in section_2_6
    assert 'class="card history-citation-card"' not in section_2_6


def test_html_history_empty_state_without_citations(session_factory):
    """空态二：有未删除追踪作品，但截至 period_end 无入库后引用。"""
    from datetime import timezone

    from app.geo_monitoring.models import TrackedWork

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        db.add(
            TrackedWork(
                project_id=seed["project_id"],
                title="零引用历史作品",
                source_url="https://example.com/zero",
                normalized_url="https://example.com/zero",
                url_match_version=1,
                url_match_hash="zero".ljust(64, "0"),
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=None,
                link_status="normal",
                created_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
            )
        )
        db.commit()
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    html = render_competitive_html(context)
    section_2_6 = html[html.index(_2_6_TITLE) : html.index(_CH3_TITLE)]
    assert "当前尚未登记可追踪文章。" not in section_2_6
    assert "截至本报告周期结束，当前未删除追踪文章暂无入库后的引用记录。" in section_2_6
    assert 'class="card history-citation-card"' not in section_2_6


def test_html_history_section_absent_for_monthly_reports(session_factory):
    """月报不渲染 2.6：只调整 competitive_periodic_v2 的 weekly 报告。"""
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    start = datetime(2026, 8, 1, 0, 0, 0, tzinfo=sh)
    end = datetime(2026, 9, 1, 0, 0, 0, tzinfo=sh)
    seed = seed_competitive_periodic_project(
        session_factory, report_type="monthly", current_start=start
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "monthly", start, end
        )
    html = render_competitive_html(context)
    assert _2_6_TITLE not in html
    assert context["work_citation_history"]["status"]["status"] == "not_applicable"


# ---------- Task 4：第 1.2 节交互式趋势图 ----------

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


def _trend_context(session_factory, **kwargs) -> dict:
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", **kwargs
    )
    with session_factory() as db:
        return build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )


def _trend_node(html: str) -> str:
    """取出交互数据 JSON 节点原文。"""
    return html.split('id="trend-data">', 1)[1].split("</script>", 1)[0]


def test_html_trend_section_drops_static_svg(session_factory):
    """第 1.2 节不再依赖 trend_series.svg | safe（其余章节不变）。"""
    context = _trend_context(session_factory)
    context["trend_series"]["svg"] = '<svg id="static-trend-sentinel"></svg>'
    html = render_competitive_html(context)
    assert "static-trend-sentinel" not in html
    assert "1.3 分平台快照" in html  # 相邻章节保持原样


def test_html_contains_interactive_trend_controls_and_safe_json(session_factory):
    html = render_competitive_html(_trend_context(session_factory))
    for marker in (
        'id="trend-metric"',
        'id="trend-core-keyword"',
        'id="trend-platform"',
        'id="trend-chart"',
        'id="trend-tooltip"',
        'id="trend-data"',
        'type="application/json"',
    ):
        assert marker in html, f"缺少交互趋势元素: {marker}"
    # 数据节点承载全部八项指标（前端只切换、不重算）
    node = _trend_node(html)
    for code in _TREND_METRIC_CODES:
        assert f'"code": "{code}"' in node
    assert '"series_by_filter"' in node
    assert '"default_selection"' in node
    # tooltip 使用 textContent 组装文案，不用 innerHTML 注入业务文本
    assert "textContent" in html
    assert "innerHTML" not in html


def test_html_trend_json_escapes_business_text(session_factory):
    """核心词/平台/品牌名含特殊字符时无法闭合 script 标签或注入 HTML。"""
    context = _trend_context(session_factory)
    hostile = "</script><script>alert(1)</script>"
    context["trend_interactive"]["core_keywords"] = [
        {"value": "99", "label": hostile}
    ]
    context["trend_interactive"]["platforms"] = [
        {"value": "qwen", "label": '"><img src=x onerror=alert(1)>'}
    ]
    context["competitor_board"]["target"]["brand_name"] = hostile
    html = render_competitive_html(context)
    assert hostile not in html
    assert "</script><script>" not in html
    assert "<img src=x" not in html
    # tojson 将 < > & ' 转义为 \\uXXXX，JSON.parse 仍可还原为纯文本
    assert "\\u003c/script\\u003e" in html
    assert "\\u003cimg src=x" in html


def test_html_trend_static_table_for_no_javascript(session_factory):
    """无脚本环境仍展示默认指标的数据表：第 1.2 节不得为空白。"""
    context = _trend_context(session_factory)
    html = render_competitive_html(context)
    points = context["trend_interactive"]["series_by_filter"]["mention_rate|*|*"]
    assert 'class="trend-static"' in html
    assert "默认筛选组合" in html
    # 打印/无脚本区以总体对比表开头，明细表从标题之后切片定位
    start = html.index('class="trend-static-title"')
    table = html[start : html.index("</table>", start)]
    assert "日期" in table and "自然样本" in table and "排除品牌导向" in table
    for point in points:
        assert point["date"] in table
    # 默认指标（提及率）按百分比两位小数展示，与前端 JS 格式一致
    non_null = [point for point in points if point["value"] is not None]
    assert non_null
    expected = f"{float(non_null[0]['value']) * 100:.2f}%"
    assert expected in table


def test_html_trend_print_css_pins_default_combination(session_factory):
    html = render_competitive_html(_trend_context(session_factory))
    assert "@media print" in html
    assert ".trend-controls { display: none; }" in html
    assert "#trend-static { display: block; }" in html
    # 活动筛选说明随交互变化，打印时与固定默认组合口径冲突 → 打印隐藏
    assert "#trend-active-filters { display: none; }" in html
    note = html.split('class="trend-print-note"', 1)[1].split("</p>", 1)[0]
    assert "打印版固定为默认筛选组合" in note
    assert "提及率" in note and "全部核心词" in note and "全部平台" in note


def test_trend_value_filter_matches_frontend_rounding_rules():
    """服务端 trend 格式化：单位决定精度，末位进位与前端一致（HALF_UP）。"""
    from app.geo_monitoring.reports.competitive_periodic_renderer import (
        _trend_value_filter,
    )

    # 百分比：两位小数；0.03125 → 3.125 的 tie 必须进位到 3.13（前端 toFixed(2) 同值）
    assert _trend_value_filter("0.03125", "percent") == "3.13%"
    assert _trend_value_filter("0.375", "percent") == "37.50%"
    assert _trend_value_filter("1", "percent") == "100.00%"
    assert _trend_value_filter("0", "percent") == "0.00%"
    assert _trend_value_filter("0.28495", "percent") == "28.50%"
    # 名次 / 分值：两位小数，同样按 HALF_UP 进位
    assert _trend_value_filter("2.005", "rank") == "2.01"
    assert _trend_value_filter("3.0000000000000000000000000000", "rank") == "3.00"
    assert _trend_value_filter("0.5", "score") == "0.50"
    # 综合排名：整数，与前端 Math.round 一致
    assert _trend_value_filter("2.5", "rank_int") == "3"
    assert _trend_value_filter("1.5", "rank_int") == "2"
    assert _trend_value_filter("2.0000000000000000000000000000", "rank_int") == "2"
    # 缺日 / 空分母：显示 —，绝不补 0
    assert _trend_value_filter(None, "percent") == "—"
    assert _trend_value_filter("", "rank") == "—"


def test_html_trend_no_metrics_hides_controls_and_shows_one_message(session_factory):
    """无指标数据集：不渲染筛选控件，空态文案只出现一条。"""
    context = _trend_context(session_factory)
    context["trend_interactive"] = {
        "metrics": [],
        "core_keywords": [],
        "platforms": [],
        "series_by_filter": {},
        "default_selection": {
            "metric_code": None,
            "core_keyword_id": None,
            "platform_code": None,
        },
    }
    html = render_competitive_html(context)
    assert 'id="trend-metric"' not in html
    assert 'id="trend-core-keyword"' not in html
    assert 'id="trend-platform"' not in html
    assert 'id="trend-data"' in html
    # 静态数据表退化为一条空态说明，模板不再输出「暂无足够趋势数据绘制曲线」以外的第二处提示
    assert html.count("当前周期暂无趋势数据。") == 1


def test_html_trend_data_node_covers_comparison_period(session_factory):
    """对比期点真实存在于数据节点：整份 HTML 里的日期串可能来自第 1 章窗口说明。"""
    import json

    html = render_competitive_html(_trend_context(session_factory))
    node = json.loads(_trend_node(html))
    points = node["series_by_filter"]["mention_rate|*|*"]
    comparison = [point for point in points if point["period"] == "comparison"]
    assert comparison, "数据节点必须包含对比期点（current_period_start 未传入时会全部丢失）"
    dated = [point for point in comparison if point["date"] == "2026-08-04"]
    assert dated, [point["date"] for point in comparison]
    assert dated[0]["value"] is not None
    assert dated[0]["numerator"] is not None and dated[0]["denominator"] is not None


def _overall_block(html: str, marker: str) -> str:
    """取总体对比表所在片段：从片段标记到该表结束（marker 必须是 HTML 标记，
    不能是 ``<style>`` 里的同名选择器）。"""
    start = html.index(marker)
    return html[start : html.index("</table>", start)]


def test_html_trend_overall_sits_below_chart_with_default_row(session_factory):
    """总体对比表位于趋势图之后，默认筛选组合的两期值与变化取自后端预计算结果。"""
    context = _trend_context(session_factory)
    html = render_competitive_html(context)
    overall = context["trend_overall"]
    row = overall["rows_by_filter"]["mention_rate|*|*"]

    block = _overall_block(html, 'id="trend-overall"')
    assert "总体对比" in block
    assert "筛选条件" in block
    assert "提及率 · 全部核心词 · 全部平台" in block
    for header in ("指标", "变化"):
        assert header in block
    assert overall["periods"]["comparison"]["header"] in block
    assert overall["periods"]["current"]["header"] in block
    assert row["metric_label"] in block
    assert row["current"] in block
    assert row["comparison"] in block
    assert row["change"] in block
    # 位置：趋势画布 → 总体对比 → 打印固定数据表/1.3 分平台快照
    assert (
        html.index('id="trend-chart"')
        < html.index('id="trend-overall"')
        < html.index('id="trend-static"')
        < html.index("1.3 分平台快照")
    )


def test_html_trend_overall_json_node_matches_context(session_factory):
    """总体对比数据节点可被 JSON.parse 还原，与上下文行一一对应。"""
    import json

    context = _trend_context(session_factory)
    html = render_competitive_html(context)
    node = json.loads(
        html.split('id="trend-overall-data">', 1)[1].split("</script>", 1)[0]
    )
    assert node == context["trend_overall"]
    assert node["rows_by_filter"]["mention_rate|*|*"] == (
        context["trend_overall"]["rows_by_filter"]["mention_rate|*|*"]
    )


def test_html_trend_overall_pins_default_combination_in_print(session_factory):
    """打印固定默认组合：活动副本仅屏幕可见，固定副本位于打印区，且 id 不重复。"""
    context = _trend_context(session_factory)
    html = render_competitive_html(context)
    row = context["trend_overall"]["rows_by_filter"]["mention_rate|*|*"]

    assert ".trend-overall-print { display: none; }" in html
    assert ".trend-overall-screen { display: none; }" in html
    # 两个互斥副本各出现一次；只有活动副本带 id，避免重复 id 破坏脚本定位
    screen_marker = 'class="trend-overall trend-overall-screen"'
    print_marker = 'class="trend-overall trend-overall-print"'
    assert html.count(screen_marker) == 1
    assert html.count(print_marker) == 1
    assert html.count('id="trend-overall"') == 1
    # 固定副本紧跟活动副本，且在默认组合明细表之前：打印时两者位置一致
    assert html.index(screen_marker) < html.index(print_marker)
    assert html.index(print_marker) < html.index('id="trend-static"')
    assert html.index(print_marker) < html.index('class="trend-static-title"')
    print_block = _overall_block(html, print_marker)
    assert row["current"] in print_block and row["change"] in print_block


def test_html_trend_overall_absent_without_dataset_block(session_factory):
    """数据集没有周期切分（无对比期）时不渲染总体对比表，章节回到原状。"""
    context = _trend_context(session_factory)
    context["trend_overall"] = {
        "available": False,
        "periods": {},
        "rows_by_filter": {},
    }
    html = render_competitive_html(context)
    assert 'id="trend-overall"' not in html
    assert 'class="trend-overall' not in html
    assert '"rows_by_filter": {}' in html
    assert 'id="trend-static"' in html
    assert "1.3 分平台快照" in html


def test_html_trend_data_excludes_debug_and_sensitive_fields(session_factory):
    """产物不含模板调试对象、密钥、内部存储路径等敏感字段。"""
    html = render_competitive_html(_trend_context(session_factory))
    for forbidden in (
        "{{",
        "{%",
        "Undefined",
        "api_key",
        "API_KEY",
        "secret",
        "password",
        "sk-",
        "oss://",
        "C:\\",
        "/var/",
        "/home/",
        "DEBUG",
    ):
        assert forbidden not in html, f"产物不得包含: {forbidden}"
