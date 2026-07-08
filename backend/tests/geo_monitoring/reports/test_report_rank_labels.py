"""问题 4：排名展示去掉前导 ``#``。

只去掉排名数字前的 ``#``（如 ``#1.0`` → ``1.0``、``#1`` → ``1``），
不影响 Markdown 标题 ``#``、``##``，也不影响「第 1 梯队」这类中文梯队文案。
覆盖结构化 ReportDocument（HTML/PDF 共用数据源）与 Markdown 路径。
"""

from __future__ import annotations

import re

from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context

# 排名 ``#数字`` 模式（# 紧跟数字），用于断言报告输出中不再出现。
_HASH_RANK = re.compile(r"#\d")


def _ctx_with_ranks() -> dict:
    """构造带排名数据的上下文：brand_metrics 有平均排名，prompt_scene_cards 有梯队排名。"""
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["summary_json"] = {
        "metrics": {
            "brand_metrics": [
                {
                    "brand_name": "目标品牌",
                    "mention_rate": {"numerator": 3, "denominator": 5},
                    "mention_count": 3,
                    "average_mention_rank": 2,
                    "share_of_voice": "0.6",
                    "brand_score": 80,
                }
            ]
        }
    }
    # prompt_scene_cards 已含 target_rank=1 的卡片（来自 _minimal_context）
    return ctx


# ---- 数据源：结构化 ReportDocument（HTML 与 PDF 共用）----------------------


def test_brand_ranking_avg_rank_label_has_no_hash():
    doc = build_structured_report(_ctx_with_ranks())
    section = doc.get_section("brand_ranking")
    assert section is not None
    for row in section.data["rows"]:
        assert "#" not in row["avg_rank_label"]
        assert row["avg_rank_label"] != "—"  # 目标品牌应有排名数据


def test_heatmap_cell_label_has_no_hash():
    doc = build_structured_report(_ctx_with_ranks())
    section = doc.get_section("prompt_platform_heatmap")
    assert section is not None
    heatmap = section.data["heatmap"]
    assert heatmap.values  # 存在单元格
    for cell in heatmap.values.values():
        assert "#" not in cell["label"]


def test_tier_rank_label_keeps_chinese_wording():
    """「第 1 梯队」是中文梯队文案，不属于 ``#`` 排名，应保留不变。"""
    doc = build_structured_report(_ctx_with_ranks())
    section = doc.get_section("prompt_scene_extremes")
    assert section is not None
    for item in section.data.get("high", []) + section.data.get("low", []):
        assert "梯队" in item["rank_label"] or item["rank_label"] == "未提及"
        assert "#" not in item["rank_label"]


# ---- 数据源：Markdown 路径（renderer._avg_rank_label）-----------------------


def test_renderer_avg_rank_label_has_no_hash():
    from app.geo_monitoring.reports.renderer import _avg_rank_label

    platform = {
        "prompt_competitiveness_summary": [
            {"target_rank": 1},
            {"target_rank": 3},
        ]
    }
    label = _avg_rank_label(platform)
    assert label == "2.0"
    assert "#" not in label


# ---- 端到端渲染：HTML / Markdown / PDF---------------------------------------


def test_rendered_html_has_no_hash_rank():
    from app.geo_monitoring.reports.html_renderer import render_structured_html

    html = render_structured_html(build_structured_report(_ctx_with_ranks()))
    # 排名 label 位于 <body>；<style> 里的 CSS 颜色（如 #ffffff）是合法的，剔除后再断言。
    body_only = re.sub(r"<style>.*?</style>", "", html, flags=re.DOTALL)
    assert not _HASH_RANK.search(body_only)


def test_rendered_markdown_has_no_hash_rank():
    from app.geo_monitoring.reports.renderer import _avg_rank_label, render_markdown
    from app.geo_monitoring.reports.template_builder import (
        build_appendix_rows,
        compute_overall_kpis,
        tier_explanation,
    )

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    # build_report_context 通常注入的 Markdown 专用字段（这里手动补齐以独立渲染模板）
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    # 用 renderer 产出的 avg_rank_label 喂给 Markdown 模板，覆盖 platform_scoreboard 列
    ctx["platform_scoreboard"][0]["avg_rank_label"] = _avg_rank_label(
        {"prompt_competitiveness_summary": [{"target_rank": 1}, {"target_rank": 3}]}
    )
    markdown = render_markdown(ctx)
    assert not _HASH_RANK.search(markdown)


def test_rendered_pdf_has_no_hash_rank():
    from app.geo_monitoring.reports.pdf_renderer import render_structured_pdf

    pdf = render_structured_pdf(build_structured_report(_ctx_with_ranks()))
    assert pdf[:4] == b"%PDF"
    text = _extract_pdf_text(pdf)
    assert not _HASH_RANK.search(text)


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    import io
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)
