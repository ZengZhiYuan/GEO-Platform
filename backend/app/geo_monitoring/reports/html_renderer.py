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

import markdown as _markdown
import nh3
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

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


# 原始回答 Markdown -> HTML 的白名单净化配置：剥离 script / 内联事件 / javascript: 等。
_MD_EXTENSIONS = ["fenced_code", "tables", "nl2br", "sane_lists"]
_MD_ALLOWED_TAGS = {
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "br", "hr",
    "strong", "em", "b", "i", "del", "sup", "sub", "span",
    "ul", "ol", "li",
    "a", "code", "pre",
    "blockquote",
    "table", "thead", "tbody", "tr", "th", "td",
}
_MD_ALLOWED_ATTRS = {"a": {"href", "title"}}


def render_markdown(text: Any) -> Markup:
    """把原始回答的 Markdown 渲染成 HTML 并经 nh3 白名单净化，返回安全 Markup。

    Jinja 自动转义开启时，普通字符串会被二次转义；这里返回 Markup 表示已安全，
    模板直接 ``{{ raw_text|render_markdown }}`` 即可，无需再 ``|safe``。
    """
    if not text:
        return Markup("")
    html = _markdown.markdown(str(text), extensions=_MD_EXTENSIONS)
    cleaned = nh3.clean(
        html,
        tags=_MD_ALLOWED_TAGS,
        attributes=_MD_ALLOWED_ATTRS,
        url_schemes={"https", "http", "mailto"},
    )
    return Markup(cleaned)


_structured_jinja_env.globals["heatmap_cell"] = heatmap_cell
_structured_jinja_env.filters["render_markdown"] = render_markdown


# 渲染结构化 ReportDocument 为 HTML 字符串。
def render_structured_html(document: ReportDocument) -> str:
    template = _structured_jinja_env.get_template("structured_report.html.j2")
    return template.render(document=document)


# 从 build_report_context() 的 dict 直接渲染结构化 HTML（内部仍走 ReportDocument）。
def render_html_from_context(context: dict[str, Any]) -> str:
    document = build_structured_report(context)
    return render_structured_html(document)
