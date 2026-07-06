"""结构化 PDF 报告的图表组件。

使用 ``reportlab.graphics`` / ``Table`` 绘制热力图、堆叠条与环图，
避免引入额外图片依赖。所有图表仅接收 builder 产出的数据，数据不足时由
``template_builder`` 删除整块 section，这里再做一次防御性空值检查。
"""

from __future__ import annotations

from decimal import Decimal

from reportlab.graphics.charts.piecharts import Pie
from reportlab.graphics.shapes import Circle, Drawing
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Spacer, Table, TableStyle

from app.geo_monitoring.reports.pdf_components import paragraph
from app.geo_monitoring.reports.pdf_style import CONTENT_WIDTH, Palette, heatmap_color
from app.geo_monitoring.reports.report_model import Heatmap

_CHART_PALETTE = (
    Palette.PRIMARY,
    Palette.ACCENT,
    Palette.GOOD,
    Palette.ORANGE,
    Palette.WARN,
    Palette.NEUTRAL,
    Palette.PRIMARY_DARK,
)


# 问题场景 × 平台 热力图：单元格按竞争力分数分级着色。
def heatmap_table(heatmap: Heatmap, styles) -> Table:
    col_labels = list(heatmap.col_labels)
    row_labels = list(heatmap.row_labels)
    first_col_width = CONTENT_WIDTH * 0.40
    cell_width = (CONTENT_WIDTH - first_col_width) / max(1, len(col_labels))

    center_on_dark = ParagraphStyle(
        "HeatmapCenterWhite", parent=styles["center"], textColor=colors.white
    )

    header = [paragraph("问题场景 / 平台", styles["table_header"])] + [
        paragraph(col_label, styles["table_header"]) for col_label in col_labels
    ]
    table_data: list[list] = [header]
    background_commands: list[tuple] = []

    for row_index, row_label in enumerate(row_labels):
        line: list = [paragraph(row_label, styles["table_cell"])]
        for col_index, col_label in enumerate(col_labels):
            cell = heatmap.values.get((row_label, col_label))
            data_row = row_index + 1
            data_col = col_index + 1
            if cell is None:
                line.append(paragraph("—", styles["center"]))
                background_commands.append(
                    ("BACKGROUND", (data_col, data_row), (data_col, data_row), Palette.HEATMAP_NONE)
                )
                continue
            score = int(cell.get("score") or 0)
            background_commands.append(
                ("BACKGROUND", (data_col, data_row), (data_col, data_row), heatmap_color(score))
            )
            style = center_on_dark if score >= 70 else styles["center"]
            line.append(paragraph(cell.get("label", str(score)), style))
        table_data.append(line)

    table = Table(
        table_data, colWidths=[first_col_width] + [cell_width] * len(col_labels)
    )
    commands = [
        ("BACKGROUND", (0, 0), (-1, 0), Palette.TABLE_HEADER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("BOX", (0, 0), (-1, -1), 0.5, Palette.BORDER),
        ("INNERGRID", (0, 0), (-1, -1), 1.5, colors.white),
        ("LINEBEFORE", (0, 0), (0, -1), 0.5, Palette.BORDER),
    ]
    commands.extend(background_commands)
    table.setStyle(TableStyle(commands))
    return table


# 舆情结构水平堆叠条：正/中/负按占比切分。
def sentiment_stack_bar(rates: list[dict], styles) -> list:
    segments = [rate for rate in rates if rate.get("value") is not None]
    if not segments:
        return []
    total = sum((rate["value"] for rate in segments), Decimal("0")) or Decimal("1")
    widths = [
        max(1.0, float(CONTENT_WIDTH) * float(rate["value"] / total)) for rate in segments
    ]
    scale = CONTENT_WIDTH / sum(widths)
    widths = [w * scale for w in widths]

    tone_fg = {"good": Palette.GOOD, "warn": Palette.WARN, "neutral": Palette.NEUTRAL}
    bar = Table([[""] * len(segments)], colWidths=widths, rowHeights=[12])
    bar_commands = [
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]
    for index, rate in enumerate(segments):
        bar_commands.append(
            ("BACKGROUND", (index, 0), (index, 0), tone_fg.get(rate["tone"], Palette.NEUTRAL))
        )
    bar.setStyle(TableStyle(bar_commands))

    legend = Table(
        [[paragraph(f"{rate['label']} {rate['percent']}", styles["muted"]) for rate in segments]],
        colWidths=[CONTENT_WIDTH / len(segments)] * len(segments),
    )
    legend.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return [bar, Spacer(1, 2), legend]


# 信源类型分布环图 + 图例；distribution 为空时返回 None。
def source_type_chart(distribution: list[dict], styles) -> Table | None:
    items = [
        item
        for item in distribution
        if (item.get("citation_count") or 0) > 0
    ]
    if not items:
        return None

    drawing = Drawing(120, 120)
    pie = Pie()
    pie.x = 10
    pie.y = 10
    pie.width = 100
    pie.height = 100
    pie.data = [item["citation_count"] for item in items]
    pie.startAngle = 90
    pie.simpleLabels = 1
    pie.slices.strokeWidth = 1.2
    pie.slices.strokeColor = colors.white
    for index in range(len(items)):
        pie.slices[index].fillColor = _CHART_PALETTE[index % len(_CHART_PALETTE)]
    drawing.add(pie)
    # 中心白色圆遮出环图效果
    drawing.add(Circle(60, 60, 26, fillColor=colors.white, strokeColor=None))

    legend_width = CONTENT_WIDTH - 130
    legend_rows = [
        [
            "",
            paragraph(
                f"{item.get('label', '未分类')}  {item.get('share_percent', '0%')}"
                f"（{item.get('citation_count', 0)}）",
                styles["body_muted"],
            ),
        ]
        for item in items
    ]
    legend = Table(legend_rows, colWidths=[12, legend_width - 12])
    legend_commands = [
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    for index in range(len(items)):
        legend_commands.append(
            ("BACKGROUND", (0, index), (0, index), _CHART_PALETTE[index % len(_CHART_PALETTE)])
        )
    legend.setStyle(TableStyle(legend_commands))

    outer = Table([[drawing, legend]], colWidths=[130, legend_width])
    outer.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return outer
