"""二期竞争周期报告 PDF 渲染测试。

核心断言：
- 二期 PDF 直接复用 ``render_pdf_from_html``（Chromium 主路径）并透传
  REPORT_PDF_RENDER_TIMEOUT_MS / REPORT_CHROMIUM_EXECUTABLE_PATH；
- 二期绝不调用 ``pdf_renderer.render_pdf``（不触发 ReportLab 兜底）；
- Chromium 失败时异常向上抛（进入既有失败/重试），不交付缺章 PDF；
- 真实 Chromium 可用时（smoke）导出 A4 多页 PDF，关键文本存在。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
import app.geo_monitoring.reports.competitive_periodic_renderer as v2_renderer
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    build_competitive_footer_template,
    render_competitive_html,
    render_competitive_periodic_pdf,
)
from app.geo_monitoring.reports.html_to_pdf import HtmlToPdfError
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)


def _context(session_factory, **kwargs):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly", **kwargs)
    with session_factory() as db:
        return build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )


def test_footer_template_contains_windows_and_page_marks(session_factory):
    context = _context(session_factory)
    footer = build_competitive_footer_template(context)
    assert "监测窗口" in footer
    assert "对比窗口" in footer
    assert "生成时间" in footer
    assert 'class="pageNumber"' in footer
    assert 'class="totalPages"' in footer


def test_pdf_uses_render_pdf_from_html_with_config(session_factory, monkeypatch):
    """二期 PDF 复用一期默认 Chromium 函数，并透传超时与可执行文件配置。"""
    from app.core.config import get_settings

    settings = get_settings()
    captured: dict = {}

    def fake_render(html, *, timeout_ms, executable_path=None, **kwargs):
        captured["timeout_ms"] = timeout_ms
        captured["executable_path"] = executable_path
        captured["footer"] = kwargs.get("footer_template")
        captured["display_header_footer"] = kwargs.get("display_header_footer")
        return b"%PDF-fake-v2"

    monkeypatch.setattr(
        v2_renderer, "render_pdf_from_html", fake_render
    )
    context = _context(session_factory)
    html = render_competitive_html(context)
    content = render_competitive_periodic_pdf(html, context)
    assert content == b"%PDF-fake-v2"
    assert captured["timeout_ms"] == settings.REPORT_PDF_RENDER_TIMEOUT_MS
    assert captured["executable_path"] == (
        settings.REPORT_CHROMIUM_EXECUTABLE_PATH or None
    )
    assert captured["display_header_footer"] is True
    assert captured["footer"] is not None


def test_pdf_never_calls_reportlab_fallback(session_factory, monkeypatch):
    """二期渲染绝不进入 pdf_renderer.render_pdf（不触发 ReportLab 兜底）。"""
    import app.geo_monitoring.reports.pdf_renderer as pdf_renderer_mod

    def _forbid(*_args, **_kwargs):
        raise AssertionError("二期模板不得调用 ReportLab 兜底 render_pdf()")

    monkeypatch.setattr(pdf_renderer_mod, "render_pdf", _forbid)
    monkeypatch.setattr(
        v2_renderer, "render_pdf_from_html", lambda *a, **kw: b"%PDF-v2"
    )
    context = _context(session_factory)
    html = render_competitive_html(context)
    content = render_competitive_periodic_pdf(html, context)
    assert content == b"%PDF-v2"


def test_pdf_chromium_failure_propagates_no_reduced_pdf(session_factory, monkeypatch):
    """Chromium 失败：异常上抛，绝不返回缺章 PDF。"""

    def fake_render(*_args, **_kwargs):
        raise HtmlToPdfError("Chromium 不可用")

    monkeypatch.setattr(
        v2_renderer, "render_pdf_from_html", fake_render
    )
    context = _context(session_factory)
    html = render_competitive_html(context)
    with pytest.raises(HtmlToPdfError, match="Chromium 不可用"):
        render_competitive_periodic_pdf(html, context)


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _chromium_available(), reason="Chromium 不可用，跳过 smoke")
def test_pdf_smoke_a4_multipage_with_real_chromium(session_factory):
    """真实 Chromium：A4 多页 PDF、关键文本与页脚页码存在。"""
    context = _context(session_factory)
    html = render_competitive_html(context)
    pdf_bytes = render_competitive_periodic_pdf(html, context)
    assert pdf_bytes[:4] == b"%PDF"
    import pymupdf

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    assert doc.page_count >= 1
    page = doc[0]
    # A4 = 595 x 842 pt
    assert abs(page.rect.width - 595.28) < 2
    assert abs(page.rect.height - 841.89) < 2
    text = "".join(doc[i].get_text() for i in range(doc.page_count))
    for expected in (
        "GEO 品牌竞争分析周报",
        "1. 数据概览",
        "目标品牌",
        "竞品A",
        "提及率",
    ):
        assert expected in text, f"PDF 文本缺少: {expected}"
    assert "第 " in text and " 页" in text  # 页脚页码


@pytest.mark.skipif(not _chromium_available(), reason="Chromium 不可用，跳过 smoke")
def test_pdf_history_section_rich_data_multipage(session_factory):
    """富数据多页 PDF：2.6 顺序正确、6 篇全部出现、长 URL/长问题不越出页面。"""
    import pymupdf

    from tests.geo_monitoring.reports._competitive_periodic_seeds import (
        HISTORY_PROMPT_SPECS,
        seed_history_cited_works,
    )

    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", prompt_specs=HISTORY_PROMPT_SPECS
    )
    seed_history_cited_works(session_factory, seed, count=6)
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    html = render_competitive_html(context)
    pdf_bytes = render_competitive_periodic_pdf(html, context)
    assert pdf_bytes[:4] == b"%PDF"

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    assert doc.page_count >= 2, "富数据历史引用卡片应产生多页输出"
    page_texts = [doc[i].get_text() for i in range(doc.page_count)]
    full = "".join(page_texts)

    # 2.6 位于 2.5 与第 3 章之间（目录的 <ol> 自动编号也会被抽取为 "3. …"，故从 2.5 之后搜索）
    index_2_5 = full.index("2.5 作品引用总结与行动建议")
    index_2_6 = full.index("2.6 全部追踪文章历史引用数据", index_2_5)
    index_3 = full.index("3. 指标分析（优化哪个信源）", index_2_6)
    assert index_2_5 < index_2_6 < index_3
    # 6 篇历史被引作品全部出现（不截断）
    for index in range(6):
        assert f"历史被引文章{index + 1}" in full
    assert "历史引用 7 次" in full
    # 长 URL 完整输出且未越界
    assert "segment-abcdefghij" in full
    # 无发布时间展示为 ——
    assert "发布时间：—" in full
    # 2.1～2.5 与页脚页码保持正常
    for expected in ("2.1 上周作品效果概览", "2.5 作品引用总结与行动建议"):
        assert expected in full
    assert "第 " in full and " 页" in full

    # 卡片不被跨页拆断：2.6 卡片以「历史引用」标识（2.4 用「本周期引用」），
    # 含 2.6 卡片的页面上「文章链接」「历史引用」「涉及问题」三者数量必须一致
    history_cards = 0
    for index in range(doc.page_count):
        page_text = page_texts[index]
        cards = page_text.count("历史引用 ")
        if not cards:
            continue
        history_cards += cards
        assert page_text.count("文章链接：") == cards, f"第 {index + 1} 页出现 2.6 卡片跨页拆断"
        assert page_text.count("涉及问题（") == cards, (
            f"第 {index + 1} 页出现 2.6 卡片跨页拆断"
        )
    assert history_cards == 6  # 6 篇全部渲染，无遗漏

    # 版面越界检查：所有文本块都必须落在页面矩形内（1pt 容差）
    for index in range(doc.page_count):
        page = doc[index]
        width, height = page.rect.width, page.rect.height
        for block in page.get_text("blocks"):
            if block[6] != 0:  # 仅文本块
                continue
            x0, y0, x1, y1 = block[:4]
            assert x0 >= -1 and y0 >= -1, f"第 {index + 1} 页文本越出左上边界: {block[:4]}"
            assert x1 <= width + 1, f"第 {index + 1} 页文本越出右边界: {block[:4]}"
            assert y1 <= height + 1, f"第 {index + 1} 页文本越出下边界: {block[:4]}"


def _context_with_v2_source_optimization(session_factory) -> dict:
    from tests.geo_monitoring.reports.test_competitive_periodic_html import (
        _context_with_v2_source_optimization as _build,
    )

    return _build(session_factory)


def test_pdf_html_source_uses_business_advice_copy(session_factory, monkeypatch):
    """PDF 渲染源为业务文案校验通过的 HTML：统一标签、无模板元数据。"""
    captured: dict = {}

    def fake_render(html, **kwargs):
        captured["html"] = html
        return b"%PDF-v2"

    monkeypatch.setattr(v2_renderer, "render_pdf_from_html", fake_render)
    context = _context_with_v2_source_optimization(session_factory)
    html = render_competitive_html(context)
    content = render_competitive_periodic_pdf(html, context)
    assert content == b"%PDF-v2"
    assert "预期上升平台" in captured["html"]
    assert "怎么优化" in captured["html"]
    for forbidden in (
        "建议目标",
        "模板：competitive_periodic_v2",
        "核心问题",
        "信源问题",
    ):
        assert forbidden not in captured["html"]
