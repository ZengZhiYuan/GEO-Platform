"""报告 PDF 引擎选择与 fallback 测试。

覆盖：
- REPORT_PDF_ENGINE=chromium 时优先调用 HTML->PDF 转换器；
- REPORT_PDF_ENGINE=reportlab 时直接走 ReportLab，不触发 Chromium；
- REPORT_CHROMIUM_EXECUTABLE_PATH 透传到转换器；
- Chromium 转换失败且启用 fallback 时回退 ReportLab，仍输出合法 %PDF；
- HTML 模板回归（render_structured_html 抛错）必须直接传播，不被 fallback 掩盖；
- 禁用 fallback 时异常向上传递，并通过 storage 将报告标记为 failed。

CI/单测通过 monkeypatch 替换 render_pdf_from_html，不依赖真实 Chromium。
"""

from __future__ import annotations

import pytest

import app.geo_monitoring.reports.pdf_renderer as pdf_renderer_module
import app.geo_monitoring.reports.storage  # noqa: F401 — register GeoReport ORM
from app.geo_monitoring.reports.pdf_renderer import render_pdf
from app.geo_monitoring.reports.storage import GeoReport, ReportStorage, generate_report_content
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


@pytest.fixture(autouse=True)
def _reset_settings_cache():
    """每个用例独立读取配置，避免 lru_cache 跨用例污染。"""
    from app.core.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _enable_chromium_engine(monkeypatch, *, enable_fallback: bool) -> None:
    monkeypatch.setenv("REPORT_PDF_ENGINE", "chromium")
    monkeypatch.setenv("REPORT_PDF_ENABLE_FALLBACK", "true" if enable_fallback else "false")
    from app.core.config import get_settings

    get_settings.cache_clear()


def _select_engine(monkeypatch, *, engine: str, enable_fallback: bool = True) -> None:
    monkeypatch.setenv("REPORT_PDF_ENGINE", engine)
    monkeypatch.setenv("REPORT_PDF_ENABLE_FALLBACK", "true" if enable_fallback else "false")
    from app.core.config import get_settings

    get_settings.cache_clear()


def _fail_if_chromium_called(*args, **kwargs):
    raise AssertionError("render_pdf_from_html should not be called under this engine config")


def test_pdf_uses_chromium_engine_when_configured(monkeypatch):
    _enable_chromium_engine(monkeypatch, enable_fallback=True)

    captured = {}

    def fake_render_pdf_from_html(html, *, timeout_ms, executable_path=None):
        captured["html"] = html
        captured["timeout_ms"] = timeout_ms
        captured["executable_path"] = executable_path
        return b"%PDF-html"

    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", fake_render_pdf_from_html)

    pdf_bytes = render_pdf(_minimal_context())

    assert pdf_bytes == b"%PDF-html"
    # 确认确实走了 HTML->PDF 路径，且传入的是结构化 HTML
    assert "<html" in captured["html"]
    assert "report-page" in captured["html"]
    assert captured["timeout_ms"] > 0


def test_pdf_uses_reportlab_engine_when_configured(monkeypatch):
    """REPORT_PDF_ENGINE=reportlab 时直接走 ReportLab，不触碰 Chromium 路径。"""
    _select_engine(monkeypatch, engine="reportlab")
    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", _fail_if_chromium_called)

    pdf_bytes = render_pdf(_minimal_context())

    assert pdf_bytes.startswith(b"%PDF")


def test_chromium_executable_path_is_passed_through(monkeypatch):
    """REPORT_CHROMIUM_EXECUTABLE_PATH 必须透传到 render_pdf_from_html。"""
    _enable_chromium_engine(monkeypatch, enable_fallback=True)
    monkeypatch.setenv("REPORT_CHROMIUM_EXECUTABLE_PATH", "/usr/bin/chromium")
    from app.core.config import get_settings

    get_settings.cache_clear()

    captured = {}

    def fake_render_pdf_from_html(html, *, timeout_ms, executable_path=None):
        captured["executable_path"] = executable_path
        return b"%PDF-html"

    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", fake_render_pdf_from_html)

    render_pdf(_minimal_context())

    assert captured["executable_path"] == "/usr/bin/chromium"


def test_pdf_propagates_template_error_even_with_fallback(monkeypatch):
    """HTML 模板回归（render_structured_html 抛错）必须直接传播，不被 fallback 掩盖。"""
    _enable_chromium_engine(monkeypatch, enable_fallback=True)

    def boom_template(document):
        raise RuntimeError("template regression")

    monkeypatch.setattr(pdf_renderer_module, "render_structured_html", boom_template)
    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", _fail_if_chromium_called)

    with pytest.raises(RuntimeError, match="template regression"):
        render_pdf(_minimal_context())


def test_pdf_falls_back_to_reportlab_when_chromium_fails(monkeypatch):
    _enable_chromium_engine(monkeypatch, enable_fallback=True)

    def boom(html, *, timeout_ms, executable_path=None):
        raise RuntimeError("chromium unavailable")

    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", boom)

    pdf_bytes = render_pdf(_minimal_context())

    # 回退到 ReportLab，仍是合法 PDF
    assert pdf_bytes.startswith(b"%PDF")


def test_pdf_fails_when_chromium_fails_and_fallback_disabled(monkeypatch):
    _enable_chromium_engine(monkeypatch, enable_fallback=False)

    def boom(html, *, timeout_ms, executable_path=None):
        raise RuntimeError("chromium unavailable")

    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", boom)

    # 禁用 fallback 时异常必须向上传递
    with pytest.raises(RuntimeError):
        render_pdf(_minimal_context())


def test_report_marked_failed_when_chromium_fails_without_fallback(
    session_factory, analyzed_run, tmp_path, monkeypatch
):
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    _enable_chromium_engine(monkeypatch, enable_fallback=False)

    def boom(html, *, timeout_ms, executable_path=None):
        raise RuntimeError("chromium unavailable")

    monkeypatch.setattr(pdf_renderer_module, "render_pdf_from_html", boom)

    storage = ReportStorage(str(tmp_path))
    with session_factory() as db:
        report = GeoReport(
            project_id=analyzed_run["project_id"],
            run_id=analyzed_run["run_id"],
            status="pending",
            format="pdf",
            file_name="report.pdf",
            relative_storage_path=(
                f"{analyzed_run['project_id']}/{analyzed_run['run_id']}/77.pdf"
            ),
        )
        db.add(report)
        db.commit()
        report_id = report.id

    with session_factory() as db:
        with pytest.raises(Exception):
            generate_report_content(db, report_id, storage=storage)
        row = db.get(GeoReport, report_id)
        assert row.status == "failed"
        assert row.error_message
