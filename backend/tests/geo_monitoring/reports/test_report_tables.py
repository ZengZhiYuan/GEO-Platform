"""HTML/PDF 报告渲染层测试：表格完整、platform_name、梯队、site_name、详细建议、Markdown 净化。"""

from __future__ import annotations

from app.geo_monitoring.reports.html_renderer import (
    render_html_from_context,
    render_markdown,
)
from app.geo_monitoring.reports.renderer import build_report_context


def test_html_renders_platform_name_and_modules(session_factory):
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(session_factory)
    try:
        with session_factory() as db:
            html = render_html_from_context(
                build_report_context(db, seeded["run_id"])
            )
        # platform_name 替换：通义千问出现
        assert "通义千问" in html
        # 新增 KPI
        assert "情感正中占比" in html
        assert "品牌提及率" in html
        # 站点名称表头
        assert "站点名称" in html
        # Observation 路径无 PromptCompetitiveness 时可不渲染梯队模块；有洞察/信源即可
        assert "example.com" in html or "news.example.com" in html
    finally:
        shutdown_id_generator()


def test_html_recommendation_rich_fields_present():
    from app.geo_monitoring.reports.html_renderer import render_structured_html
    from app.geo_monitoring.reports.template_builder import build_structured_report
    from tests.geo_monitoring.reports.test_template_builder import _minimal_context

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["action_recommendations"] = [{
        "title": "补齐 GEO 问答内容",
        "basis": "可见度低",
        "action": "建设 FAQ",
        "target_platforms": "通义千问",
        "target_sources": "example.com",
        "content_form": "结构化问答页",
        "channel": "官网栏目",
        "expected_metric": "品牌提及率 +10%",
    }]
    html = render_structured_html(build_structured_report(ctx))
    for kw in ("目标平台", "目标信源", "内容形态", "执行渠道", "预期改善"):
        assert kw in html, f"建议缺少字段 {kw}"


def test_html_platform_source_uses_top5_and_all_platforms():
    """问题 3：HTML 渲染各平台引用 Top5（标题与子标题），并展示所有平台。"""
    from app.geo_monitoring.reports.html_renderer import render_structured_html
    from app.geo_monitoring.reports.template_builder import build_structured_report
    from tests.geo_monitoring.reports.test_template_builder import _minimal_context

    ctx = _minimal_context(with_sources=False)
    sources = []
    for code, name in (("qwen", "通义千问"), ("deepseek", "DeepSeek")):
        for index in range(7):
            sources.append(
                {
                    "platform_code": code,
                    "platform_name": name,
                    "domain": f"{code}{index}.com",
                    "source_name": f"{code}{index}",
                    "site_name": f"站点{index}",
                    "citation_count": 10 - index,
                    "brand_related_count": 1,
                    "share_rate": "0.5",
                }
            )
    ctx["sources"] = sources

    html = render_structured_html(build_structured_report(ctx))
    # 用户可见标题与子标题改为 Top5
    assert "各平台引用 Top5" in html
    assert "通义千问 平台引用 Top5" in html
    assert "DeepSeek 平台引用 Top5" in html
    # 不再出现 Top10 文案
    assert "Top10" not in html


def test_html_table_css_prevents_clipping():
    # 直接读取模板源码，断言关键 CSS 规则存在，保证表格不裁切
    from pathlib import Path

    tpl_path = (
        Path(__file__).resolve().parents[3]
        / "app"
        / "geo_monitoring"
        / "templates"
        / "report"
        / "structured_report.html.j2"
    )
    css = tpl_path.read_text(encoding="utf-8")
    assert "table-layout: fixed" in css
    assert "word-break: break-word" in css
    assert "overflow-wrap: anywhere" in css
    # table-wrap 不再 overflow:hidden 裁切
    assert ".table-wrap { overflow-x: auto;" in css


def test_render_markdown_sanitizes_script_and_links():
    text = "# 标题\n\n<script>alert(1)</script>\n\n**加粗** [x](javascript:alert(1)) [ok](https://e.com)"
    out = str(render_markdown(text))
    assert "<script" not in out.lower()
    assert "<b>加粗</b>" in out or "<strong>加粗</strong>" in out
    # javascript: 链接被剥离 href，安全 https 链接保留
    assert "javascript:alert" not in out
    assert 'href="https://e.com"' in out


def test_render_markdown_empty_safe():
    assert str(render_markdown("")) == ""
    assert str(render_markdown(None)) == ""


def test_markdown_renders_platform_source_top5():
    """问题 2：Markdown 导出包含「各平台引用 Top5」模块，按平台分组，每平台最多 5 条。"""
    from app.geo_monitoring.reports.renderer import render_markdown
    from app.geo_monitoring.reports.template_builder import (
        build_appendix_rows,
        build_platform_source_top_tables,
        compute_overall_kpis,
        tier_explanation,
    )
    from tests.geo_monitoring.reports.test_template_builder import _minimal_context

    ctx = _minimal_context(with_sources=False)
    sources = []
    for code, name in (("qwen", "通义千问"), ("deepseek", "DeepSeek")):
        for index in range(7):  # 每个平台 >5 条来源
            sources.append(
                {
                    "platform_code": code,
                    "platform_name": name,
                    "domain": f"{code}{index}.com",
                    "source_name": f"{code}{index}",
                    "site_name": f"站点{index}",
                    "citation_count": 10 - index,
                    "brand_related_count": 1,
                    "share_rate": "0.5",
                }
            )
    ctx["sources"] = sources
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    ctx["platform_source_top5_tables"] = build_platform_source_top_tables(ctx["sources"])

    markdown = render_markdown(ctx)

    # 模块标题 + 每个平台的子标题
    assert "各平台引用 Top5" in markdown
    assert "通义千问 平台引用 Top5" in markdown
    assert "DeepSeek 平台引用 Top5" in markdown
    assert "Top10" not in markdown

    # 每个平台只展示 Top5（citation 10..6，即 qwen0..qwen4），不展示 qwen5/qwen6
    qwen_block = markdown.split("通义千问 平台引用 Top5", 1)[1].split(
        "DeepSeek 平台引用 Top5", 1
    )[0]
    for index in range(5):
        assert f"qwen{index}.com" in qwen_block
    assert "qwen5.com" not in qwen_block
    assert "qwen6.com" not in qwen_block


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    import io
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def test_structured_pdf_renders_and_carries_key_text(session_factory):
    from app.geo_monitoring.reports.pdf_renderer import render_structured_pdf
    from app.geo_monitoring.reports.template_builder import build_structured_report
    from tests.geo_monitoring.reports._task17_observation_seeds import (
        seed_observation_report_project,
        shutdown_id_generator,
    )

    seeded = seed_observation_report_project(session_factory)
    try:
        with session_factory() as db:
            ctx = build_report_context(db, seeded["run_id"])
        pdf = render_structured_pdf(build_structured_report(ctx))
        assert pdf[:4] == b"%PDF"
        text = _extract_pdf_text(pdf)
        # platform_name 出现在 PDF（ReportLab 路径）
        assert "通义千问" in text
        # 站点名称表头
        assert "站点名称" in text
        assert "example.com" in text or "news.example.com" in text
    finally:
        shutdown_id_generator()


def test_kpi_strip_wraps_three_per_row_for_nine_items():
    from reportlab.platypus import Table

    from app.geo_monitoring.reports.pdf_components import kpi_strip
    from app.geo_monitoring.reports.pdf_style import build_styles
    from app.geo_monitoring.reports.report_model import KpiItem

    items = [KpiItem(f"K{i}", str(i)) for i in range(9)]
    strip = kpi_strip(items, build_styles())
    assert isinstance(strip, Table)
    # ReportLab Table 记录行数；9 个 KPI + 1 个末行占位补齐 = 3 行 × 3 列
    assert strip._nrows == 3
    assert strip._ncols == 3


def test_markdown_report_contains_rank_competitiveness_and_pooled_values():
    """Markdown 报告与 HTML/PDF 同源：品牌排名表用固定 5 列契约。

    Fix 5：Markdown 不再展示旧的 ``排名竞争力`` ``排名覆盖率`` ``排名观测数``
    ``被提及时平均排名`` 表头；改为与 HTML/PDF 一致的 ``品牌 / 品牌提及率 /
    综合排名 / 声量份额 / 品牌得分`` 5 列。池化口径仍由 ``_extract_brand_metrics``
    在行级字段上计算（由 ``test_brand_ranking_pools_rank_competitiveness_by_numerator_denominator``
    在结构化报告路径独立断言），此处只验证 Markdown 表头契约。
    """
    from app.geo_monitoring.reports.renderer import render_markdown
    from app.geo_monitoring.reports.template_builder import (
        _extract_brand_metrics,
        build_appendix_rows,
        compute_overall_kpis,
        tier_explanation,
    )
    from tests.geo_monitoring.reports.test_template_builder import _minimal_context

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"] = [
        {
            "platform_code": "qwen",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_count": 1,
                            "mention_conversation_count": 1,
                            "mention_rate": {"numerator": 1, "denominator": 10},
                            "average_mention_rank": "1.0",
                            "rank_competitiveness": {
                                "rank_value_sum": "1.000000",
                                "observation_count": 1,
                                "denominator": 10,
                                "coverage_rate": "0.1000",
                                "score": "0.100000",
                                "decay_factor": "0.65",
                            },
                        }
                    ]
                }
            },
        },
        {
            "platform_code": "deepseek",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_count": 9,
                            "mention_conversation_count": 9,
                            "mention_rate": {"numerator": 9, "denominator": 10},
                            "average_mention_rank": "2.0",
                            "rank_competitiveness": {
                                "rank_value_sum": "5.850000",
                                "observation_count": 9,
                                "denominator": 10,
                                "coverage_rate": "0.9000",
                                "score": "0.585000",
                                "decay_factor": "0.65",
                            },
                        }
                    ]
                }
            },
        },
    ]
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    # Fix 5：注入 brand_id/comprehensive_rank 与 HTML/PDF 同源，Markdown 表格走 5 列契约
    ctx["brand_id_by_brand_name"] = {"目标品牌": 1}
    ctx["comprehensive_rank_by_brand_id"] = {1: 2}
    ctx["brand_ranking_rows"] = _extract_brand_metrics(
        ctx["platforms"],
        ctx["target_brand_name"],
        comprehensive_rank_by_brand_id=ctx["comprehensive_rank_by_brand_id"],
        brand_id_by_brand_name=ctx["brand_id_by_brand_name"],
    )

    markdown = render_markdown(ctx)
    # 新 5 列表头全部出现
    for header in ("品牌", "品牌提及率", "综合排名", "声量份额", "品牌得分"):
        assert header in markdown, f"Markdown 缺少表头 {header}"
    # 旧 7 列专属表头不再渲染到 Markdown 的 brand_ranking 表（``被提及时平均排名``
    # 仍由 platform_scoreboard 行保留，与 HTML/PDF 一致，不在断言范围内）。
    for stale in ("排名竞争力", "排名覆盖率", "排名观测数"):
        assert stale not in markdown, f"Markdown 仍含旧表头 {stale}"

