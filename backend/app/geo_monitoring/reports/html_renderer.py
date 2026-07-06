"""结构化 HTML 报告渲染。

把 ``template_builder.build_structured_report()`` 产出的 ``ReportDocument`` 渲染为
单一 HTML 字符串，供：

- ``GET /runs/{run_id}/reports/preview`` 直接返回（预览）；
- ``formats=["html"]`` 文件导出；
- ``formats=["pdf"]`` 的 Chromium/Playwright 打印路径（HTML -> PDF）。

三种输出共用同一份 ``ReportDocument``，样式集中在 ``structured_report.html.j2``。
模板开启 Jinja 自动转义，所有动态文本（原始回答、Prompt、来源等）均被转义，禁止 XSS；
模板不引用任何外部 CDN、远程字体、远程 JS 或远程图片。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.geo_monitoring.reports.report_model import Heatmap, ReportDocument
from app.geo_monitoring.reports.template_builder import build_structured_report

_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "report"
_structured_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(enabled_extensions=("html", "j2")),
    trim_blocks=True,
    lstrip_blocks=True,
)


# 按 (row_label, col_label) 取热力图单元格，缺省返回 None，供模板安全渲染。
def heatmap_cell(heatmap: Heatmap, row: str, col: str) -> dict[str, Any] | None:
    if not heatmap or not heatmap.values:
        return None
    return heatmap.values.get((row, col))


_structured_jinja_env.globals["heatmap_cell"] = heatmap_cell


# 渲染结构化 ReportDocument 为 HTML 字符串。
def render_structured_html(document: ReportDocument) -> str:
    template = _structured_jinja_env.get_template("structured_report.html.j2")
    return template.render(document=document)


# 从 build_report_context() 的 dict 直接渲染结构化 HTML（内部仍走 ReportDocument）。
def render_html_from_context(context: dict[str, Any]) -> str:
    document = build_structured_report(context)
    return render_structured_html(document)
