"""结构化 PDF 报告的样式 tokens：字体注册、颜色、段落样式、页面边距。

视觉语言对齐示例 PDF：浅灰背景、白色圆角内容卡、紫色主色、绿色优势、
红色风险、橙色提示、表格内嵌紫色进度条、页眉标题线、页脚页码。
"""

from __future__ import annotations

import logging
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont, TTFError

logger = logging.getLogger(__name__)

_FALLBACK_FONT_NAME = "STSong-Light"
_TTF_FONT_NAME = "GEOReportFont"
_ACTIVE_FONT_NAME: str | None = None

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
)


# 注册中文字体，优先 Microsoft YaHei / SimSun / WenQuanYi / Noto CJK，兜底 STSong-Light。
def register_fonts() -> str:
    global _ACTIVE_FONT_NAME
    if _ACTIVE_FONT_NAME:
        return _ACTIVE_FONT_NAME

    for candidate in _FONT_CANDIDATES:
        path = Path(candidate)
        if not path.exists():
            continue
        try:
            if _TTF_FONT_NAME not in pdfmetrics.getRegisteredFontNames():
                # NotoSansCJK-Regular.ttc 等 TTC 字体在 Debian 上使用 PostScript(CFF) 轮廓，
                # ReportLab 的 TTFont 仅支持 TrueType 轮廓，会抛 TTFError；OSError 覆盖文件
                # 存在但无法解析/读取的情况。这里跳过不兼容候选继续尝试下一个，避免拖垮
                # Chromium 失败后的 ReportLab fallback（详见 docs/change-notes/ PDF 字体修复片段）。
                pdfmetrics.registerFont(TTFont(_TTF_FONT_NAME, str(path), subfontIndex=0))
        except (TTFError, OSError) as exc:
            logger.warning("字体注册失败，跳过候选 %s：%s", candidate, exc)
            continue
        _ACTIVE_FONT_NAME = _TTF_FONT_NAME
        return _ACTIVE_FONT_NAME

    if _FALLBACK_FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(_FALLBACK_FONT_NAME))
    _ACTIVE_FONT_NAME = _FALLBACK_FONT_NAME
    return _ACTIVE_FONT_NAME


# 当前生效字体名（确保已注册）。
def active_font_name() -> str:
    return register_fonts()


# ---- 颜色 tokens -----------------------------------------------------------


class Palette:
    PRIMARY = colors.HexColor("#7C3AED")
    PRIMARY_DARK = colors.HexColor("#6D28D9")
    ACCENT = colors.HexColor("#8B5CF6")
    PRIMARY_LIGHT = colors.HexColor("#EDE9FE")
    PRIMARY_LIGHTER = colors.HexColor("#F5F3FF")

    GOOD = colors.HexColor("#16A34A")
    GOOD_LIGHT = colors.HexColor("#DCFCE7")
    WARN = colors.HexColor("#EF4444")
    WARN_LIGHT = colors.HexColor("#FEE2E2")
    ORANGE = colors.HexColor("#F59E0B")
    ORANGE_LIGHT = colors.HexColor("#FEF3C7")
    NEUTRAL = colors.HexColor("#6B7280")

    TEXT = colors.HexColor("#1F2937")
    SUBTEXT = colors.HexColor("#374151")
    MUTED = colors.HexColor("#6B7280")
    BORDER = colors.HexColor("#E5E7EB")
    DIVIDER = colors.HexColor("#EEF0F4")

    TABLE_HEADER = colors.HexColor("#F3F4F6")
    TABLE_HEADER_TEXT = colors.HexColor("#374151")
    ZEBRA = colors.HexColor("#FAFAFB")
    CARD_BG = colors.white
    PAGE_BG = colors.white

    HEATMAP_HIGH = colors.HexColor("#7C3AED")
    HEATMAP_MID = colors.HexColor("#C4B5FD")
    HEATMAP_LOW = colors.HexColor("#EDE9FE")
    HEATMAP_NONE = colors.HexColor("#F3F4F6")


# 按语气获取前景/背景色对。
def tone_colors(tone: str) -> tuple[colors.Color, colors.Color]:
    if tone == "good":
        return Palette.GOOD, Palette.GOOD_LIGHT
    if tone == "warn":
        return Palette.WARN, Palette.WARN_LIGHT
    if tone == "accent":
        return Palette.PRIMARY, Palette.PRIMARY_LIGHT
    if tone == "orange":
        return Palette.ORANGE, Palette.ORANGE_LIGHT
    if tone == "neutral":
        return Palette.NEUTRAL, Palette.TABLE_HEADER
    return Palette.SUBTEXT, Palette.DIVIDER


# 热力图按分数分级颜色。
def heatmap_color(score: float | int | None) -> colors.Color:
    if score is None:
        return Palette.HEATMAP_NONE
    if score >= 70:
        return Palette.HEATMAP_HIGH
    if score >= 40:
        return Palette.HEATMAP_MID
    if score > 0:
        return Palette.HEATMAP_LOW
    return Palette.HEATMAP_NONE


# ---- 页面尺寸 / 边距 -------------------------------------------------------

PAGE_SIZE = A4
PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN_LEFT = 12 * mm
MARGIN_RIGHT = 12 * mm
MARGIN_TOP = 24 * mm
MARGIN_BOTTOM = 18 * mm

# 内容区宽度，供表格/卡片计算列宽。
CONTENT_WIDTH = PAGE_WIDTH - MARGIN_LEFT - MARGIN_RIGHT


# ---- 段落样式 --------------------------------------------------------------


# 构建并缓存段落样式表；每次调用复用同一份 style name -> ParagraphStyle。
def build_styles() -> dict[str, ParagraphStyle]:
    font_name = active_font_name()
    base = getSampleStyleSheet()
    return {
        "report_title": ParagraphStyle(
            "ReportTitle", parent=base["Title"], fontName=font_name, fontSize=20,
            leading=26, textColor=Palette.TEXT, alignment=TA_LEFT, spaceAfter=4,
        ),
        "report_subtitle": ParagraphStyle(
            "ReportSubtitle", parent=base["BodyText"], fontName=font_name, fontSize=10,
            leading=15, textColor=Palette.MUTED, spaceAfter=6,
        ),
        "section_title": ParagraphStyle(
            "SectionTitle", parent=base["Heading2"], fontName=font_name, fontSize=13,
            leading=18, textColor=Palette.TEXT, spaceBefore=4, spaceAfter=2,
        ),
        "section_subtitle": ParagraphStyle(
            "SectionSubtitle", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=12, textColor=Palette.MUTED, spaceAfter=4,
        ),
        "h2": ParagraphStyle(
            "ReportHeading2", parent=base["Heading2"], fontName=font_name, fontSize=12,
            leading=17, textColor=Palette.TEXT, spaceBefore=6, spaceAfter=4,
        ),
        "h3": ParagraphStyle(
            "ReportHeading3", parent=base["Heading3"], fontName=font_name, fontSize=10,
            leading=14, textColor=Palette.SUBTEXT, spaceBefore=3, spaceAfter=2,
        ),
        "body": ParagraphStyle(
            "ReportBody", parent=base["BodyText"], fontName=font_name, fontSize=9,
            leading=14, textColor=Palette.TEXT,
        ),
        "body_muted": ParagraphStyle(
            "ReportBodyMuted", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=13, textColor=Palette.MUTED,
        ),
        "muted": ParagraphStyle(
            "ReportMuted", parent=base["BodyText"], fontName=font_name, fontSize=8,
            leading=12, textColor=Palette.MUTED,
        ),
        "small": ParagraphStyle(
            "ReportSmall", parent=base["BodyText"], fontName=font_name, fontSize=7.5,
            leading=10, textColor=Palette.MUTED,
        ),
        "center": ParagraphStyle(
            "ReportCenter", parent=base["BodyText"], fontName=font_name, fontSize=9,
            leading=13, alignment=TA_CENTER, textColor=Palette.TEXT,
        ),
        "kpi_value": ParagraphStyle(
            "KpiValue", parent=base["BodyText"], fontName=font_name, fontSize=15,
            leading=18, textColor=Palette.PRIMARY_DARK, alignment=TA_LEFT,
        ),
        "kpi_value_good": ParagraphStyle(
            "KpiValueGood", parent=base["BodyText"], fontName=font_name, fontSize=15,
            leading=18, textColor=Palette.GOOD, alignment=TA_LEFT,
        ),
        "kpi_value_warn": ParagraphStyle(
            "KpiValueWarn", parent=base["BodyText"], fontName=font_name, fontSize=15,
            leading=18, textColor=Palette.WARN, alignment=TA_LEFT,
        ),
        "kpi_label": ParagraphStyle(
            "KpiLabel", parent=base["BodyText"], fontName=font_name, fontSize=8,
            leading=11, textColor=Palette.MUTED, alignment=TA_LEFT,
        ),
        "table_header": ParagraphStyle(
            "TableHeader", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=11, textColor=Palette.TABLE_HEADER_TEXT,
        ),
        "table_cell": ParagraphStyle(
            "TableCell", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=11, textColor=Palette.TEXT,
        ),
        "table_cell_muted": ParagraphStyle(
            "TableCellMuted", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=11, textColor=Palette.MUTED,
        ),
        "table_cell_right": ParagraphStyle(
            "TableCellRight", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=11, textColor=Palette.TEXT, alignment=TA_RIGHT,
        ),
        "tag": ParagraphStyle(
            "Tag", parent=base["BodyText"], fontName=font_name, fontSize=7.5,
            leading=10, textColor=Palette.PRIMARY_DARK, alignment=TA_CENTER,
        ),
        "right_muted": ParagraphStyle(
            "RightMuted", parent=base["BodyText"], fontName=font_name, fontSize=8.5,
            leading=11, textColor=Palette.MUTED, alignment=TA_RIGHT,
        ),
    }
