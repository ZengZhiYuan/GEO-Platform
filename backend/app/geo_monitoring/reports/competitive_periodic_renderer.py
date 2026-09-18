"""二期竞争周期报告渲染：HTML（预览 / 渲染源）与 Chromium-only PDF。

二期 PDF 必须复用一期默认链路 ``Jinja HTML -> html_to_pdf.render_pdf_from_html()``，
共用 REPORT_PDF_ENGINE / REPORT_PDF_RENDER_TIMEOUT_MS / REPORT_CHROMIUM_EXECUTABLE_PATH。
在二期尚无章节等价的 ReportLab 模板前，Chromium 失败时异常向上抛（进入既有失败 /
重试流程），绝不调用 ``pdf_renderer.render_pdf()`` 触发非等价的 ReportLab 兜底。
``render_competitive_html`` 返回前执行业务可见禁用词最终防线（预览与正式 PDF
共用同一出口），禁用词常量与 Prompt 输出校验共用
``report_source_optimization.REPORT_FORBIDDEN_VISIBLE_TERMS``。
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.core.config import get_settings
from app.geo_monitoring.reports.competitive_periodic_context import (
    _fmt_percent,
    _parse_decimal,
)
from app.geo_monitoring.reports.html_to_pdf import render_pdf_from_html
from app.geo_monitoring.reports.report_source_optimization import (
    REPORT_FORBIDDEN_VISIBLE_TERMS,
)

_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "report"
_COMPETITIVE_JINJA_ENV = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(enabled_extensions=("html", "j2")),
)


def _pct_filter(value: Any) -> str | None:
    """模板率指标 filter：比率小数 -> '12.34%'；None/空保持 None（由模板以「—」兜底）。

    与 context 的 ``_fmt_percent`` 同格式（整百为 100% 而非 1E+2%），复用其解析与
    归一逻辑，避免两处展示口径漂移。
    """
    return _fmt_percent(_parse_decimal(value))


_TREND_PERCENT_QUANT = Decimal("0.01")
_TREND_RANK_QUANT = Decimal("0.01")


def _trend_value_filter(value: Any, unit: str) -> str:
    """趋势点展示格式：由后端 unit 元数据决定精度，口径与前端 JS 一致。

    percent 两位小数百分比、rank / score 两位小数、rank_int 整数；``null``
    （空分母或缺日）显示「—」，绝不补 0。固定两位小数（不做 ``normalize``），
    并且统一按 **ROUND_HALF_UP** 处理末位进位，与前端 ``toFixed(2)`` /
    ``Math.round`` 的「远离零进位」一致（等价：0.03125 → 3.13%）。

    已知边界：前端把 JSON 里的十进制字符串转成 IEEE-754 双精度再格式化，
    因此当末位进位发生在**非二进制精确**的十进制 tie 上时仍可能相差 1 个末位
    （例：``0.28495`` → 服务端 28.50%、前端 28.49%）。带 4 位小数量化
    （``_RATE_QUANT``）的常规比率取值不会命中这一类 tie。
    """
    if value is None or value == "":
        return "—"
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    if unit == "percent":
        percent = (decimal * 100).quantize(
            _TREND_PERCENT_QUANT, rounding=ROUND_HALF_UP
        )
        return f"{format(percent, 'f')}%"
    if unit == "rank_int":
        return str(int(decimal.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
    return format(decimal.quantize(_TREND_RANK_QUANT, rounding=ROUND_HALF_UP), "f")


_COMPETITIVE_JINJA_ENV.filters["pct"] = _pct_filter
_COMPETITIVE_JINJA_ENV.filters["trend_value"] = _trend_value_filter

TEMPLATE_NAME = "competitive_periodic_v2.html.j2"

# Chromium 页边距：顶部/底部保留页眉/页脚空间；正文内边距由模板 .paper
# 承担（屏幕 48px/56px，打印 4mm/6mm），与页边距解耦。
_PDF_MARGIN = {
    "top": "16mm",
    "right": "13mm",
    "bottom": "16mm",
    "left": "13mm",
}


class CompetitivePeriodicRenderError(RuntimeError):
    """二期报告包含禁止展示的技术状态或模板元数据。"""


def validate_competitive_report_business_copy(html: str) -> None:
    """渲染出口最终防线：业务报告不得包含禁用技术状态词或模板元数据。

    复用 Prompt 输出校验的同一个 ``REPORT_FORBIDDEN_VISIBLE_TERMS`` 词表；
    异常不记录命中的原始上下文，避免把 LLM 原文写入日志。
    """
    for term in REPORT_FORBIDDEN_VISIBLE_TERMS:
        if re.search(term, html, flags=re.IGNORECASE):
            raise CompetitivePeriodicRenderError(
                "报告包含不允许展示的技术状态或模板元数据"
            )


def render_competitive_html(context: dict[str, Any]) -> str:
    """渲染二期 HTML（预览与 PDF 共用同一渲染源），返回前执行禁用词防线。"""
    template = _COMPETITIVE_JINJA_ENV.get_template(TEMPLATE_NAME)
    html = template.render(**context)
    validate_competitive_report_business_copy(html)
    return html


def build_competitive_footer_template(context: dict[str, Any]) -> str:
    """Chromium 打印页脚：数据窗口、生成时间与页码（Playwright footer template）。"""
    data_scope = context.get("data_scope") or {}
    report_meta = context.get("report_meta") or {}
    windows = [
        f"监测窗口 {data_scope.get('period_start', '—')} ~ {data_scope.get('period_end', '—')}",
        f"对比窗口 {data_scope.get('previous_period_start', '—')} ~ {data_scope.get('previous_period_end', '—')}",
    ]
    generated = report_meta.get("generated_at", "—")
    escaped = " · ".join(windows) + f" · 生成时间 {generated}"
    return (
        '<div style="font-size:7.5px; color:#5a6478; width:100%; '
        'padding:0 13mm; text-align:center; font-family: sans-serif;">'
        f"{escaped}"
        '&nbsp;&nbsp;第 <span class="pageNumber"></span> 页 / 共 <span class="totalPages"></span> 页'
        "</div>"
    )


def render_competitive_periodic_pdf(html: str, context: dict[str, Any]) -> bytes:
    """二期 PDF：直接调用一期默认 Chromium 渲染函数（带页脚页码）。

    Chromium 失败（HtmlToPdfError / 超时 / 启动失败）时异常向上抛，由
    ``process_report_generation`` 标记 failed 并进入既有失败/重试流程；
    本函数绝不回退 ReportLab。
    """
    settings = get_settings()
    return render_pdf_from_html(
        html,
        timeout_ms=settings.REPORT_PDF_RENDER_TIMEOUT_MS,
        executable_path=settings.REPORT_CHROMIUM_EXECUTABLE_PATH or None,
        display_header_footer=True,
        header_template="<span></span>",
        footer_template=build_competitive_footer_template(context),
        margin=_PDF_MARGIN,
    )
