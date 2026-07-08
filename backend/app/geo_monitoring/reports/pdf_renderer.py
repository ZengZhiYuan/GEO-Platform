"""结构化 PDF 报告渲染入口。

``render_pdf(context)`` 仍是唯一对外入口：先经 ``template_builder`` 把
``build_report_context()`` 返回的 dict 转成 ``ReportDocument``，再按配置选择渲染引擎：

- ``REPORT_PDF_ENGINE=chromium``（默认）：先 ``render_structured_html`` 得到与预览一致的
  HTML，再用 Chromium/Playwright 打印为 PDF；失败且 ``REPORT_PDF_ENABLE_FALLBACK=true``
  时回退到 ReportLab。
- ``REPORT_PDF_ENGINE=reportlab``：直接走 ReportLab。

无论走哪条路径，PDF 与 HTML 预览、HTML 导出都共用同一份 ``ReportDocument``。
``render_structured_pdf(document)`` 作为 ReportLab fallback 保留，不破坏旧调用契约。
"""

from __future__ import annotations

import logging
from io import BytesIO
from typing import Any

from reportlab.platypus import PageBreak, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.config import get_settings
from app.geo_monitoring.reports.html_renderer import render_structured_html
from app.geo_monitoring.reports.html_to_pdf import render_pdf_from_html
from app.geo_monitoring.reports.pdf_charts import (
    heatmap_table,
    sentiment_stack_bar,
    source_type_chart,
)
from app.geo_monitoring.reports.pdf_components import (
    data_table,
    info_card,
    kpi_strip,
    labeled_progress,
    paragraph,
    recommendation_card_view,
    section_header,
    source_card_view,
)
from app.geo_monitoring.reports.pdf_style import (
    CONTENT_WIDTH,
    MARGIN_BOTTOM,
    MARGIN_LEFT,
    MARGIN_RIGHT,
    MARGIN_TOP,
    PAGE_HEIGHT,
    PAGE_SIZE,
    PAGE_WIDTH,
    Palette,
    active_font_name,
    build_styles,
)
from app.geo_monitoring.reports.report_model import ReportDocument, ReportSection
from app.geo_monitoring.reports.template_builder import build_structured_report

logger = logging.getLogger(__name__)

# 这些 section 从新页开始，保证每页内容不过密。
_NEW_PAGE_CODES = {
    "overall_diagnosis",
    "platform_source_top10",
    "recommendations",
    "appendix_answers",
}


# ---- 对外入口 --------------------------------------------------------------


# 渲染 PDF：接受 build_report_context() 的 dict，按配置选择引擎并输出 PDF 二进制。
def render_pdf(context: dict[str, Any]) -> bytes:
    document = build_structured_report(context)
    return render_pdf_for_document(document)


# 按 REPORT_PDF_ENGINE 选择 Chromium 或 ReportLab，并在允许时执行 fallback。
def render_pdf_for_document(document: ReportDocument) -> bytes:
    settings = get_settings()
    if (settings.REPORT_PDF_ENGINE or "chromium").lower() != "chromium":
        return render_structured_pdf(document)

    # HTML 渲染错误属于模板回归，应当直接暴露，不被 fallback 掩盖；
    # 只有真正属于 Chromium 不可用/超时的转换异常才触发 ReportLab fallback。
    html = render_structured_html(document)
    try:
        return render_pdf_from_html(
            html,
            timeout_ms=settings.REPORT_PDF_RENDER_TIMEOUT_MS,
            executable_path=(settings.REPORT_CHROMIUM_EXECUTABLE_PATH or None),
        )
    except Exception as exc:  # noqa: BLE001 - fallback 决策需捕获所有引擎异常
        if not settings.REPORT_PDF_ENABLE_FALLBACK:
            raise
        # 日志只记录降级原因，不打印报告全文，避免泄漏/噪音
        logger.warning(
            "Chromium PDF 渲染失败，回退 ReportLab；run_no=%s reason=%s",
            (document.run or {}).get("run_no"),
            exc,
        )
        return render_structured_pdf(document)


# 按 ReportDocument 绘制结构化 PDF。
def render_structured_pdf(document: ReportDocument) -> bytes:
    styles = build_styles()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=PAGE_SIZE,
        leftMargin=MARGIN_LEFT,
        rightMargin=MARGIN_RIGHT,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title="GEO 品牌诊断报告",
        author="GEO-Platform",
    )
    story = _build_story(document, styles)
    decorator = _make_page_decorator(document)
    doc.build(story, onFirstPage=decorator, onLaterPages=decorator)
    return buffer.getvalue()


# ---- 页眉页脚 --------------------------------------------------------------


def _make_page_decorator(document: ReportDocument):
    project_name = (document.project.get("name") or "GEO").strip()
    intro = document.get_section("intro")
    generated_at = (intro.data.get("report_generated_at") if intro else "") or ""
    header_text = f"{project_name}_GEO品牌诊断报告_{generated_at}".strip("_")

    def decorate(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(active_font_name(), 8)
        canvas.setFillColor(Palette.MUTED)
        canvas.drawString(MARGIN_LEFT, PAGE_HEIGHT - 12, header_text)
        canvas.setStrokeColor(Palette.BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(
            MARGIN_LEFT,
            PAGE_HEIGHT - 14,
            PAGE_WIDTH - MARGIN_RIGHT,
            PAGE_HEIGHT - 14,
        )
        canvas.drawRightString(PAGE_WIDTH - MARGIN_RIGHT, 9, f"第 {doc.page} 页")
        canvas.line(MARGIN_LEFT, 16, PAGE_WIDTH - MARGIN_RIGHT, 16)
        canvas.restoreState()

    return decorate


# ---- 故事拼装 --------------------------------------------------------------


def _build_story(document: ReportDocument, styles) -> list:
    story: list = []

    intro = document.get_section("intro")
    if intro:
        story.extend(_intro_block(intro, styles))

    kpis = document.get_section("overall_kpis")
    if kpis:
        story.append(Spacer(1, 4))
        story.append(section_header("整体表现", "核心 GEO 指标一览", styles))
        story.append(kpi_strip(kpis.data["items"], styles))

    for section in document.sections:
        if section.code in ("intro", "overall_kpis"):
            continue
        if section.code in _NEW_PAGE_CODES:
            story.append(PageBreak())
        story.extend(_render_section(section, styles))

    return story


def _intro_block(intro_section: ReportSection, styles) -> list:
    data = intro_section.data
    subtitle_bits = []
    if data.get("official_domain"):
        subtitle_bits.append(data["official_domain"])
    if data.get("industry"):
        subtitle_bits.append(data["industry"])
    subtitle = " · ".join(subtitle_bits) if subtitle_bits else None

    flow: list = [section_header("报告简介", subtitle, styles)]
    flow.append(paragraph(data.get("report_title") or "GEO 品牌诊断报告", styles["report_title"]))
    if data.get("report_subtitle"):
        flow.append(paragraph(data["report_subtitle"], styles["report_subtitle"]))
    flow.append(
        paragraph(
            f"运行编号 {data.get('run_no', '—')}　|　Prompt 集版本 {data.get('prompt_set_version', '—')}"
            f"　|　目标品牌 {data.get('target_brand_name', '—')}",
            styles["muted"],
        )
    )
    flow.append(
        paragraph(
            f"覆盖 {data.get('platform_count', 0)} 个 AI 平台 · "
            f"{data.get('prompt_count', 0)} 个问题场景 · "
            f"{data.get('conversation_count', 0)} 条有效对话",
            styles["muted"],
        )
    )
    return flow


def _col_widths(weights: list[float]) -> list[float]:
    total = sum(weights) or 1.0
    return [CONTENT_WIDTH * weight / total for weight in weights]


def _side_by_side(left, right, *, gap: float = 6.0) -> Table:
    half = (CONTENT_WIDTH - gap) / 2.0
    table = Table([[left, right]], colWidths=[half, half])
    table.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), gap),
                ("RIGHTPADDING", (1, 0), (1, 0), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return table


# ---- 各 section 渲染 -------------------------------------------------------


def _render_section(section: ReportSection, styles) -> list:
    handler = _SECTION_HANDLERS.get(section.code)
    if handler is None:
        return []
    return handler(section, styles)


def _render_overall_diagnosis(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, data.get("level"), styles)]
    if data.get("summary"):
        flow.append(paragraph(data["summary"], styles["body"]))
        flow.append(Spacer(1, 4))

    strengths = info_card(
        "核心优势点",
        data.get("strengths") or ["暂无明显优势。"],
        tone="good",
        styles=styles,
    )
    risks = info_card(
        "核心问题点",
        data.get("risks") or ["暂无明确风险。"],
        tone="warn",
        styles=styles,
    )
    flow.append(_side_by_side(strengths, risks))
    return flow


def _render_platform_scoreboard(section: ReportSection, styles) -> list:
    data = section.data
    widths = _col_widths([1.4, 1.0, 2.4, 1.05, 1.05, 1.3, 1.5])
    mention_width = widths[2]
    headers = ["AI 平台", "综合得分", "品牌提及率", "Top1", "Top3", "平均排名", "提及情况"]
    rows = []
    for item in data["rows"]:
        rows.append(
            [
                item.get("platform_name") or item["platform_code"],
                f"{item['score']}/100",
                labeled_progress(
                    item["brand_mention_percent"],
                    item["brand_mention_width"],
                    "accent",
                    styles,
                    total_width=mention_width,
                ),
                item["brand_top1_percent"],
                item["brand_top3_percent"],
                item["avg_rank_label"],
                item.get("mention_status_label") or item.get("sentiment_label") or "",
            ]
        )
    return [
        section_header(section.title, "综合得分 = 提及率·45 + Top1·30 + Top3·15 + 完整率·10", styles),
        data_table(headers, rows, widths, styles),
    ]


def _render_brand_ranking(section: ReportSection, styles) -> list:
    data = section.data
    widths = _col_widths([2.6, 2.6, 1.4, 1.8, 1.4])
    mention_width = widths[1]
    headers = ["品牌", "品牌提及率", "平均排名", "声量份额", "品牌得分"]
    rows = []
    for item in data["rows"]:
        name = item["brand_name"] + ("（目标品牌）" if item["is_target"] else "")
        tone = "good" if item["is_target"] else "accent"
        score = item.get("brand_score")
        rows.append(
            [
                name,
                labeled_progress(
                    item["mention_percent"],
                    item["mention_width"],
                    tone,
                    styles,
                    total_width=mention_width,
                ),
                item["avg_rank_label"],
                item["share_of_voice_percent"],
                str(score) if score is not None else "—",
            ]
        )
    return [
        section_header(section.title, "基于各平台 brand_metrics 聚合，目标品牌高亮显示", styles),
        data_table(headers, rows, widths, styles),
    ]


def _render_prompt_heatmap(section: ReportSection, styles) -> list:
    data = section.data
    return [
        section_header(section.title, "深紫=高竞争力，浅灰=无数据，单元格标注梯队或分数", styles),
        heatmap_table(data["heatmap"], styles),
    ]


def _render_prompt_extremes(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, None, styles)]
    high_items = [
        f"{item.get('platform_name') or item.get('platform_code')}｜{item['prompt_text']}（{item['rank_label']}，得分 {item['score']}）"
        for item in data.get("high") or []
    ]
    low_items = [
        f"{item.get('platform_name') or item.get('platform_code')}｜{item['prompt_text']}（{item['rank_label']}，得分 {item['score']}）"
        for item in data.get("low") or []
    ]
    high_card = info_card(
        "高表现问题场景", high_items or ["暂无高竞争力场景。"], tone="good", styles=styles
    )
    low_card = info_card(
        "低表现问题场景", low_items or ["暂无低表现场景。"], tone="warn", styles=styles
    )
    flow.append(_side_by_side(high_card, low_card))
    tier_note = data.get("tier_note")
    if tier_note:
        lines = [
            f"含义：{tier_note.get('meaning', '')}",
            f"枚举值：{tier_note.get('enum', '')}",
            f"计算方法：{tier_note.get('calc', '')}",
        ]
        flow.append(Spacer(1, 4))
        flow.append(info_card("梯队说明", lines, tone="accent", styles=styles))
    return flow


def _render_platform_gap_cards(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, "来自各平台 Agent 洞察与改进建议", styles)]
    for card in data["cards"]:
        lines = []
        if card.get("summary"):
            lines.append(card["summary"])
        for gap in card.get("key_gaps") or []:
            lines.append(f"差距：{gap}")
        for suggestion in card.get("suggestions") or []:
            lines.append(f"建议：{suggestion.get('title')} — {suggestion.get('detail')}")
        flow.append(
            info_card(
                f"{card.get('platform_name') or card['platform_code']} 平台洞察",
                lines or ["暂无平台专属洞察。"],
                tone="accent",
                styles=styles,
            )
        )
        flow.append(Spacer(1, 4))
    return flow


def _render_sentiment(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, "基于各平台正/中/负情感率聚合", styles)]
    flow.extend(sentiment_stack_bar(data["rates"], styles))
    return flow


def _render_source_overview(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, None, styles)]
    chart = source_type_chart(data.get("type_distribution") or [], styles)
    if chart is not None:
        flow.append(chart)
        flow.append(Spacer(1, 4))
    flow.append(
        paragraph(
            f"本轮共采集 {data.get('total_citation_count', 0)} 次引用，"
            f"覆盖 {data.get('unique_domain_count', 0)} 个独立域名。",
            styles["body_muted"],
        )
    )
    return flow


def _render_platform_source_top10(section: ReportSection, styles) -> list:
    data = section.data
    tables = data.get("tables") or []
    per_page = data.get("per_page", 2) or 2
    widths = _col_widths([2.4, 2.4, 1.1, 1.1, 1.3])

    flow = [section_header(section.title, "每页最多展示 2 个平台", styles)]
    for index, platform_table in enumerate(tables):
        rows = []
        for row in platform_table["rows"]:
            rows.append(
                [
                    row["domain"],
                    row.get("site_name") or row.get("source_name") or row["domain"],
                    str(row["citation_count"]),
                    str(row["brand_related_count"]),
                    row["share_percent"],
                ]
            )
        platform_label = platform_table.get("platform_name") or platform_table.get(
            "platform_code"
        )
        flow.append(paragraph(f"{platform_label} 平台引用 Top10", styles["h3"]))
        if rows:
            flow.append(
                data_table(
                    ["域名", "站点名称", "引用次数", "品牌相关", "引用占比"],
                    rows,
                    widths,
                    styles,
                    right_cols={2, 3},
                )
            )
        flow.append(Spacer(1, 6))
        if (index + 1) % per_page == 0 and index != len(tables) - 1:
            flow.append(PageBreak())
    return flow


def _render_source_tracking(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, "高权重基石内容及其关联问题与平台", styles)]
    for card in data["cards"][:5]:
        flow.append(source_card_view(card, styles))
    return flow


def _render_source_opportunities(section: ReportSection, styles) -> list:
    data = section.data
    widths = _col_widths([2.3, 2.1, 1.0, 1.0, 1.0, 1.9])
    rows = []
    for row in data["rows"]:
        rows.append(
            [
                row["domain"],
                row.get("site_name") or row.get("source_name") or row["domain"],
                str(row["citation_count"]),
                str(row["brand_related_count"]),
                str(row["gap"]),
                "、".join(row["platforms"]) or "—",
            ]
        )
    return [
        section_header(section.title, "引用量高但品牌信号覆盖不足的可争夺来源", styles),
        data_table(
            ["域名", "站点名称", "引用次数", "品牌相关", "机会缺口", "覆盖平台"],
            rows,
            widths,
            styles,
            right_cols={2, 3, 4},
        ),
    ]


def _render_recommendations(section: ReportSection, styles) -> list:
    data = section.data
    flow = [section_header(section.title, "左列建议依据，右列建议动作", styles)]
    for card in data["cards"][:6]:
        flow.append(recommendation_card_view(card, styles))
    return flow


def _render_appendix_answers(section: ReportSection, styles) -> list:
    data = section.data
    rows = data.get("rows") or []
    flow = [section_header(section.title, f"按问题场景摘录 {len(rows)} 条原始回答", styles)]
    for row in rows:
        platform_label = row.get("platform_name") or row.get("platform_code")
        keyword_prefix = f"核心词：{row['core_keyword']} · " if row.get("core_keyword") else ""
        flow.append(
            paragraph(
                f"{keyword_prefix}{platform_label} / Prompt {row['prompt_id']}",
                styles["h3"],
            )
        )
        flow.append(paragraph("问题", styles["muted"]))
        flow.append(paragraph(row.get("prompt_text") or "—", styles["body"]))
        flow.append(Spacer(1, 2))
        flow.append(paragraph("回答内容", styles["muted"]))
        # 不截断：完整保留 raw_text，由 ReportLab 自然分页
        flow.append(paragraph(row.get("raw_text") or "", styles["body"]))
        flow.append(Spacer(1, 6))
    return flow


_SECTION_HANDLERS = {
    "overall_diagnosis": _render_overall_diagnosis,
    "platform_scoreboard": _render_platform_scoreboard,
    "brand_ranking": _render_brand_ranking,
    "prompt_platform_heatmap": _render_prompt_heatmap,
    "prompt_scene_extremes": _render_prompt_extremes,
    "platform_gap_cards": _render_platform_gap_cards,
    "sentiment_analysis": _render_sentiment,
    "source_overview": _render_source_overview,
    "platform_source_top10": _render_platform_source_top10,
    "source_tracking": _render_source_tracking,
    "source_opportunities": _render_source_opportunities,
    "recommendations": _render_recommendations,
    "appendix_answers": _render_appendix_answers,
}
