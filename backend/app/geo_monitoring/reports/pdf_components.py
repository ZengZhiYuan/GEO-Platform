"""结构化 PDF 报告的可复用绘制组件。

组件只接收纯数据/``ReportSection``/模型对象与样式表，返回 ReportLab flowable，
不访问数据库、不读取 ``context`` dict，便于在 ``pdf_renderer`` 中按 section 拼装。
"""

from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib import colors
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from app.geo_monitoring.reports.pdf_style import (
    CONTENT_WIDTH,
    Palette,
    tone_colors,
)
from app.geo_monitoring.reports.report_model import (
    KpiItem,
    RecommendationCard,
    SourceCard,
)


# 将任意文本转为安全的 ReportLab Paragraph：先 XML 转义，再把换行转成 <br/>。
def paragraph(text: Any, style) -> Paragraph:
    safe = _xml_escape(str(text if text is not None else ""))
    return Paragraph(safe.replace("\n", "<br/>"), style)


# 语气 -> 进度条前景色。
def _progress_foreground(tone: str) -> colors.Color:
    if tone == "good":
        return Palette.GOOD
    if tone == "warn":
        return Palette.WARN
    if tone == "orange":
        return Palette.ORANGE
    if tone == "neutral":
        return Palette.NEUTRAL
    return Palette.PRIMARY


# ---- 标题 / 卡片骨架 --------------------------------------------------------


# section 标题：左侧紫色竖线 + 标题（+ 副标题），底部细分隔线。
def section_header(title: str, subtitle: str | None, styles) -> KeepTogether:
    inner_rows = [[paragraph(title, styles["section_title"])]]
    if subtitle:
        inner_rows.append([paragraph(subtitle, styles["section_subtitle"])])
    inner = Table(inner_rows, colWidths=[CONTENT_WIDTH - 4])
    inner.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    header = Table([["", inner]], colWidths=[3, CONTENT_WIDTH - 3])
    header.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), Palette.PRIMARY),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, Palette.BORDER),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("LEFTPADDING", (1, 0), (1, 0), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return KeepTogether([Spacer(1, 4), header, Spacer(1, 2)])


# 通用信息卡：左上状态点 + 标题 + 正文行。
def info_card(
    title: str,
    body_lines: list[str],
    *,
    tone: str,
    styles,
    width: float | None = None,
) -> Table:
    fg, bg = tone_colors(tone)
    escaped_lines = [_xml_escape(line) for line in body_lines if line]
    body_text = (
        "<br/>".join(f"• {line}" for line in escaped_lines) if escaped_lines else "暂无数据。"
    )
    body_para = Paragraph(body_text, styles["body"])
    card_width = width or CONTENT_WIDTH
    table = Table(
        [[paragraph(title, styles["h3"])], [body_para]],
        colWidths=[card_width],
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), bg),
                ("TEXTCOLOR", (0, 0), (-1, 0), fg),
                ("LINEBEFORE", (0, 0), (0, -1), 2.5, fg),
                ("BACKGROUND", (0, 1), (-1, 1), colors.white),
                ("BOX", (0, 0), (-1, -1), 0.4, Palette.BORDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return table


# ---- KPI ------------------------------------------------------------------


# KPI 卡片：单个卡片，顶部带语气色条。
def _kpi_card(item: KpiItem, styles, card_width: float) -> Table:
    value_style_map = {"good": "kpi_value_good", "warn": "kpi_value_warn"}
    value_style_name = value_style_map.get(item.tone, "kpi_value")
    accent = _progress_foreground(item.tone)
    rows = [
        [paragraph(item.label, styles["kpi_label"])],
        [paragraph(item.value, styles[value_style_name])],
    ]
    if item.hint:
        rows.append([paragraph(item.hint, styles["muted"])])
    card = Table(rows, colWidths=[card_width])
    card.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), Palette.CARD_BG),
                ("LINEABOVE", (0, 0), (-1, 0), 2, accent),
                ("BOX", (0, 0), (-1, -1), 0.4, Palette.BORDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (0, 0), 5),
                ("BOTTOMPADDING", (0, 0), (0, 0), 1),
                ("TOPPADDING", (0, 1), (0, 1), 0),
                ("BOTTOMPADDING", (0, 1), (0, -1), 6),
            ]
        )
    )
    return card


# KPI 卡片条：每行 per_row 个，自动换行成多行（9 个 KPI → 3 行 3 列）。
def kpi_strip(items: list[KpiItem], styles, *, per_row: int = 3) -> Table:
    items = list(items)
    if not items:
        items = [KpiItem("—", "—")]
    gap = 4
    card_width = max(40.0, (CONTENT_WIDTH - gap * (per_row - 1)) / per_row)
    cards = [_kpi_card(item, styles, card_width) for item in items]
    # 末行不足 per_row 时用空占位，保证列宽一致
    while len(cards) % per_row != 0:
        cards.append("")
    rows = [cards[i : i + per_row] for i in range(0, len(cards), per_row)]
    strip = Table(rows, colWidths=[card_width] * per_row)
    strip.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-2, -1), gap),
                ("RIGHTPADDING", (-1, -1), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), gap),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return strip


# ---- 表格 / 进度条 / 标签 --------------------------------------------------


# 斑马纹数据表：表头灰蓝、数值列右对齐、行间细分隔。
def data_table(
    headers: list[str],
    rows: list[list[Any]],
    col_widths: list[float],
    styles,
    *,
    right_cols: set[int] | None = None,
) -> Table:
    right_cols = right_cols or set()
    table_data = [[paragraph(header, styles["table_header"]) for header in headers]]
    for row in rows:
        line = []
        for col_index, cell in enumerate(row):
            if isinstance(cell, (Table, Paragraph)):
                line.append(cell)
            else:
                style_name = "table_cell_right" if col_index in right_cols else "table_cell"
                line.append(paragraph(cell, styles[style_name]))
        table_data.append(line)

    table = Table(table_data, colWidths=col_widths, repeatRows=1)
    commands = [
        ("BACKGROUND", (0, 0), (-1, 0), Palette.TABLE_HEADER),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, Palette.BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, Palette.DIVIDER),
    ]
    for row_index in range(1, len(table_data)):
        if row_index % 2 == 0:
            commands.append(("BACKGROUND", (0, row_index), (-1, row_index), Palette.ZEBRA))
    table.setStyle(TableStyle(commands))
    return table


# 单条进度条：按 width_pct 填充 tone 色，剩余浅灰底。
def progress_bar(width_pct: float, tone: str, *, total_width: float, height: float = 6) -> Table:
    clamped = max(0.0, min(100.0, float(width_pct or 0)))
    fill = max(0.6, total_width * clamped / 100.0)
    remainder = max(0.6, total_width - fill)
    bar = Table([["", ""]], colWidths=[fill, remainder], rowHeights=[height])
    bar.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), _progress_foreground(tone)),
                ("BACKGROUND", (1, 0), (1, 0), Palette.DIVIDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return bar


# 带文字标签的进度条单元格（百分比 + 条），适合嵌入表格数值列。
def labeled_progress(
    percent_label: str,
    width_pct: float,
    tone: str,
    styles,
    *,
    total_width: float,
) -> Table:
    label_width = max(20.0, total_width * 0.34)
    bar_width = max(10.0, total_width - label_width)
    bar = progress_bar(width_pct, tone, total_width=bar_width)
    table = Table(
        [[paragraph(percent_label, styles["table_cell"]), bar]],
        colWidths=[label_width, bar_width],
    )
    table.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    return table


# 圆角描边标签（近似）：单格表格，语气浅底。
def tag(text: str, tone: str, styles, *, width: float | None = None) -> Table:
    fg, bg = tone_colors("accent" if tone in ("", "primary") else tone)
    tag_width = width or _estimate_tag_width(text)
    table = Table([[paragraph(text, styles["tag"])]], colWidths=[tag_width])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), bg),
                ("TEXTCOLOR", (0, 0), (-1, -1), fg),
                ("BOX", (0, 0), (-1, -1), 0.4, Palette.BORDER),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    return table


def _estimate_tag_width(text: str) -> float:
    width = 0.0
    for ch in str(text):
        width += 9.0 if ord(ch) > 0x2E80 else 5.0
    return max(28.0, width + 14)


# 标签行：把多个标签横向排开。
def tag_row(tags: list[str], tone: str, styles) -> Table:
    tags = [item for item in tags if item]
    if not tags:
        return paragraph("—", styles["muted"])
    cells = [tag(item, tone, styles) for item in tags]
    row = Table([cells], colWidths=[_estimate_tag_width(item) for item in tags])
    row.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-2, -1), 4),
                ("RIGHTPADDING", (-1, -1), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    return row


# ---- 来源 / 建议卡片 ------------------------------------------------------


# 高权重来源内容追踪卡片：标题（域名（站点名称））、右侧引用次数、关联问题与平台标签。
def source_card_view(card: SourceCard, styles) -> KeepTogether:
    domain_part = card.domain
    if card.site_name:
        domain_part = f"{card.domain}（{card.site_name}）"
    title = paragraph(
        f"{card.source_name or card.domain}　·　{domain_part}", styles["h3"]
    )
    meta = paragraph(
        f"信源类型 {card.source_type or '未分类'} | 引用占比 {card.share_percent} | 引用 {card.citation_count} 次",
        styles["muted"],
    )
    prompt_tags = tag_row(list(card.prompts), "accent", styles)
    platform_tags = tag_row(list(card.platforms), "neutral", styles)

    body = Table(
        [
            [title, paragraph(f"{card.citation_count}", styles["kpi_value"])],
            [meta, paragraph("引用次数", styles["kpi_label"])],
            [prompt_tags, ""],
            [platform_tags, ""],
        ],
        colWidths=[CONTENT_WIDTH - 60, 60],
    )
    body.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), Palette.CARD_BG),
                ("BOX", (0, 0), (-1, -1), 0.4, Palette.BORDER),
                ("LINEBEFORE", (0, 0), (0, -1), 2.5, Palette.PRIMARY),
                ("SPAN", (0, 2), (1, 2)),
                ("SPAN", (0, 3), (1, 3)),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, 1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, 1), 1),
                ("TOPPADDING", (0, 2), (-1, 3), 2),
                ("BOTTOMPADDING", (0, 2), (-1, 3), 2),
                ("BOTTOMPADDING", (0, 3), (-1, 3), 6),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ALIGN", (1, 0), (1, 1), "RIGHT"),
            ]
        )
    )
    return KeepTogether([body, Spacer(1, 4)])


# 优化建议卡片：标题、依据/动作、可执行结构字段（目标平台/信源/内容形态/渠道/预期）。
def recommendation_card_view(card: RecommendationCard, styles) -> KeepTogether:
    rows = [
        [paragraph(card.title, styles["h3"]), ""],
        [paragraph(card.basis, styles["body_muted"]), paragraph(card.action, styles["body"])],
    ]
    extras = [
        ("目标平台", card.target_platforms),
        ("目标信源", card.target_sources),
        ("内容形态", card.content_form),
        ("执行渠道", card.channel),
        ("预期改善", card.expected_metric),
    ]
    for label, value in extras:
        if value:
            rows.append(
                [
                    paragraph(label, styles["muted"]),
                    paragraph(value, styles["body"]),
                ]
            )
    table = Table(
        rows,
        colWidths=[CONTENT_WIDTH * 0.18, CONTENT_WIDTH * 0.82],
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), Palette.CARD_BG),
                ("BOX", (0, 0), (-1, -1), 0.4, Palette.BORDER),
                ("LINEBEFORE", (0, 0), (0, -1), 2.5, Palette.PRIMARY),
                ("SPAN", (0, 0), (1, 0)),
                ("BACKGROUND", (0, 0), (-1, 0), Palette.PRIMARY_LIGHTER),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return KeepTogether([table, Spacer(1, 4)])
