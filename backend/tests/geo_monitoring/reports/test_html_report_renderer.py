"""结构化 HTML 报告渲染测试。

覆盖：
- HTML 渲染包含示例风格核心模块与样式类。
- 无数据的可选模块自动省略，不输出空壳。
- 原始回答等动态文本必须 HTML 转义，禁止 XSS。
- HTML 模板不引用外部 CDN / 远程字体 / 远程 JS。
"""

from __future__ import annotations

import app.geo_monitoring.reports.storage  # noqa: F401 — register GeoReport ORM
from app.geo_monitoring.reports.html_renderer import (
    render_html_from_context,
    render_structured_html,
)
from app.geo_monitoring.reports.renderer import build_report_context
from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


def test_structured_html_contains_songcheng_style_sections(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    document = build_structured_report(context)
    html = render_structured_html(document)

    assert isinstance(html, str)
    # 示例风格核心模块标题
    for phrase in ["报告简介", "整体表现", "平台品牌得分", "优化建议"]:
        assert phrase in html, f"HTML 缺少模块标题 {phrase}"
    # 关键样式类，供预览与 PDF 共用
    assert ".report-page" in html or 'class="report-page"' in html
    assert "kpi-grid" in html
    assert "heatmap" in html
    assert "提及情况" in html
    assert "经常提到" in html


def test_render_html_from_context_matches_document_path(session_factory, analyzed_run):
    """context 直渲与先 build document 再渲染结果一致，三者共用同一份 ReportDocument。"""
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    direct = render_html_from_context(context)
    via_document = render_structured_html(build_structured_report(context))

    assert direct == via_document
    assert "报告简介" in direct


def test_structured_html_omits_empty_sections():
    context = _minimal_context(with_sources=False, with_prompts=False)

    html = render_html_from_context(context)

    # 无来源 / 无情感率 -> 对应模块不渲染
    assert "引用源分析" not in html
    assert "AI 舆情分析" not in html
    assert "高权重来源内容追踪" not in html


def test_structured_html_sanitizes_raw_answer(session_factory, xss_analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, xss_analyzed_run["run_id"])

    html = render_html_from_context(context)

    # 原始回答 Markdown 经 nh3 白名单净化：script 标签被剥离，禁止出现裸 <script>
    lowered = html.lower()
    assert "<script" not in lowered
    # 安全文本仍保留
    assert "推荐目标品牌" in html


def test_structured_html_has_no_external_resources(session_factory, analyzed_run):
    """模板不得引用外部 CDN / 远程字体 / 远程 JS / 远程图片。"""
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    html = render_html_from_context(context)

    lowered = html.lower()
    for forbidden in (
        "https://cdn",
        "http://cdn",
        "//cdn",
        "src=\"http",
        "src='http",
        "href=\"http",
        "<script",
        "googleapis.com",
        "unpkg.com",
        "cdn.jsdelivr.net",
    ):
        assert forbidden not in lowered, f"HTML 引用了外部资源: {forbidden}"
    # 不依赖远程字体链接（@font-face 引用远程 url 也禁止）
    assert "url(http" not in lowered
    assert "url(//" not in lowered
