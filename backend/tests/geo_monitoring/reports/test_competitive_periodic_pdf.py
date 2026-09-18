"""二期竞争周期报告 PDF 渲染测试。

核心断言：
- 二期 PDF 直接复用 ``render_pdf_from_html``（Chromium 主路径）并透传
  REPORT_PDF_RENDER_TIMEOUT_MS / REPORT_CHROMIUM_EXECUTABLE_PATH；
- 二期绝不调用 ``pdf_renderer.render_pdf``（不触发 ReportLab 兜底）；
- Chromium 失败时异常向上抛（进入既有失败/重试），不交付缺章 PDF；
- 真实浏览器可用时（smoke）导出 A4 多页 PDF，关键文本存在。

smoke 的浏览器解析：优先 Playwright 自带 Chromium；本机未安装该浏览器二进制时回退到
系统安装的 Edge（同一 chromium 驱动 + 同一 launch 参数，生产链路本就通过
``REPORT_CHROMIUM_EXECUTABLE_PATH`` 支持指定浏览器），**不下载任何浏览器**。
两者都不可用时保持跳过。
"""

from __future__ import annotations

import os
from datetime import datetime
from functools import lru_cache
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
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

# 系统安装的 Chromium 系浏览器回退路径（仅使用本机既有安装，不下载）
_FALLBACK_BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
)


@lru_cache(maxsize=1)
def _pdf_browser_probe() -> tuple[bool, str | None]:
    """探测可用于 PDF 渲染的浏览器，返回 ``(是否可用, 需注入的可执行文件路径)``。

    ``(True, None)`` 表示 Playwright 自带 Chromium 可用；``(True, path)`` 表示需回退到
    ``path``；``(False, None)`` 表示都没有。
    """
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
        return True, None
    except Exception:  # noqa: BLE001 - 浏览器缺失/启动失败统一回退
        pass
    for candidate in _FALLBACK_BROWSER_CANDIDATES:
        if not os.path.exists(candidate):
            continue
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=candidate, headless=True)
                browser.close()
            return True, candidate
        except Exception:  # noqa: BLE001 - 逐个候选回退
            continue
    return False, None


def _chromium_available() -> bool:
    try:
        available, _executable = _pdf_browser_probe()
        return available
    except Exception:  # noqa: BLE001 - Playwright 未安装时跳过 smoke
        return False


def _use_available_pdf_browser(monkeypatch) -> None:
    """把 PDF 渲染器指向实际可用的浏览器（自带 Chromium 可用时不改动配置）。"""
    _available, executable = _pdf_browser_probe()
    if executable is None:
        return
    real = get_settings()
    monkeypatch.setattr(
        v2_renderer,
        "get_settings",
        lambda: SimpleNamespace(
            REPORT_PDF_RENDER_TIMEOUT_MS=real.REPORT_PDF_RENDER_TIMEOUT_MS,
            REPORT_CHROMIUM_EXECUTABLE_PATH=executable,
        ),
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


@pytest.mark.skipif(
    not _chromium_available(), reason="无可用 Chromium/Edge，跳过 PDF smoke"
)
def test_pdf_smoke_a4_multipage_with_real_chromium(session_factory, monkeypatch):
    """真实浏览器：A4 多页 PDF、关键文本与页脚页码存在。"""
    _use_available_pdf_browser(monkeypatch)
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


@pytest.mark.skipif(
    not _chromium_available(), reason="无可用 Chromium/Edge，跳过 PDF smoke"
)
def test_pdf_history_section_rich_data_multipage(session_factory, monkeypatch):
    """富数据多页 PDF：2.6 顺序正确、6 篇全部出现、长 URL/长问题不越出页面。"""
    import pymupdf

    from tests.geo_monitoring.reports._competitive_periodic_seeds import (
        HISTORY_PROMPT_SPECS,
        seed_history_cited_works,
    )

    _use_available_pdf_browser(monkeypatch)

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


class _RecordingOSS:
    """极简 OSS 假客户端：记录上传内容与媒体类型，可注入首次上传失败。"""

    def __init__(self, *, fail_uploads: int = 0):
        self.uploads = []
        self.confirms = []
        self._fail_left = fail_uploads

    def upload(self, *, file_name, content, content_type):
        if self._fail_left > 0:
            self._fail_left -= 1
            raise RuntimeError("oss upload failed")
        self.uploads.append((file_name, content, content_type))
        return f"OSS-{len(self.uploads)}"

    def confirm(self, *, biz_id, oss_id):
        self.confirms.append((biz_id, oss_id))


def test_historical_pdf_row_still_renders_and_re_renders(
    session_factory, monkeypatch, report_storage
):
    """历史 ``format=pdf`` 报告在 Worker 中仍可生成与重试：同一 HTML 交给 Chromium 渲染器。

    迁移后新建二期周报为 html，但历史 PDF 行（含失败重试）必须继续走 PDF 渲染，
    不产出 HTML 字节、不改变文件名与媒体类型。
    """
    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        trigger_periodic_report_for_project,
    )
    from app.geo_monitoring.reports.storage import GeoReport, process_report_generation
    from app.geo_monitoring.reports.template_registry import COMPETITIVE_PERIODIC_V2

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            PeriodicReportTriggerRequest(
                report_type="weekly",
                period_start=seed["current_start"],
                period_end=seed["period_end"],
                template_code=COMPETITIVE_PERIODIC_V2,
            ),
            dispatch_report=lambda report_id: None,
        )
        assert result.report is not None
        # 历史行：迁移前创建的 PDF 产物（文件名与格式均保持历史值）
        result.report.format = "pdf"
        result.report.file_name = "历史周报.pdf"
        db.commit()
        report_id = result.report.id

    rendered_html: list[str] = []

    def fake_render_pdf_from_html(html, **_kwargs):
        rendered_html.append(html)
        return b"%PDF-v2-historical"

    monkeypatch.setattr(v2_renderer, "render_pdf_from_html", fake_render_pdf_from_html)

    # 第一次：上传失败（无 oss_id，无产物）→ failed，可重试
    failing = _RecordingOSS(fail_uploads=1)
    with session_factory() as db:
        out = process_report_generation(
            db, report_id, oss_client=failing, storage=report_storage
        )
    assert out.status == "failed"
    assert out.oss_id is None

    # 第二次：重试重新渲染并上传历史 PDF
    retry = _RecordingOSS()
    with session_factory() as db:
        out2 = process_report_generation(
            db, report_id, oss_client=retry, storage=report_storage
        )
    assert out2.status == "completed"
    assert out2.format == "pdf"
    assert out2.file_name == "历史周报.pdf"
    assert len(rendered_html) == 2  # 两次都经 Chromium PDF 渲染器
    assert rendered_html[0].lstrip().startswith("<!DOCTYPE html>")
    file_name, content, content_type = retry.uploads[0]
    assert file_name == "历史周报.pdf"
    assert content_type == "application/pdf"
    assert content == b"%PDF-v2-historical"
    assert out2.checksum and out2.file_size == len(content)
    with session_factory() as db:
        row = db.get(GeoReport, report_id)
        assert row.status == "completed"
        assert row.file_name == "历史周报.pdf"  # 历史文件名不被改写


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
