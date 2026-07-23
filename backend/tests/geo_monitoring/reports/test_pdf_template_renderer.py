"""结构化 PDF 模板渲染测试。

覆盖：
- render_pdf 仍以 context dict 为唯一入参，输出合法 PDF。
- PDF 文本包含示例风格的核心模块标题。
- 无数据的模块在 PDF 中不输出空壳。
- 接口契约不变：formats=["pdf"] 下载得到 application/pdf 且内容为新模板。
"""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader

import app.geo_monitoring.reports.storage  # noqa: F401 — register GeoReport ORM
from app.geo_monitoring.reports.pdf_renderer import render_pdf
from app.geo_monitoring.reports.renderer import build_report_context
from app.worker.actors import report as report_actor
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


@pytest.fixture(autouse=True)
def configure_report_actor(session_factory):
    """与 test_api.py 保持一致：报告 actor 使用测试会话工厂，结束后还原。"""
    report_actor.configure_session_factory(session_factory)
    yield
    report_actor.reset_session_factory()


def _extract_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages)


def test_pdf_renderer_outputs_songcheng_style_pdf(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    pdf_bytes = render_pdf(context)

    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF")
    # 结构化模板明显大于旧 smoke 阈值（>1 页 + 卡片/表格/页眉页脚）
    assert len(pdf_bytes) > 5000

    text = _extract_text(pdf_bytes)
    for phrase in ["报告简介", "整体表现", "平台品牌得分", "优化建议"]:
        assert phrase in text, f"PDF 文本缺少 {phrase}"


def test_pdf_renderer_has_multiple_pages(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    pdf_bytes = render_pdf(context)
    reader = PdfReader(io.BytesIO(pdf_bytes))

    assert len(reader.pages) >= 2


def test_pdf_renderer_omits_empty_source_module():
    context = _minimal_context(with_sources=False, with_prompts=False)

    pdf_bytes = render_pdf(context)
    text = _extract_text(pdf_bytes)

    # 无来源数据 -> 不输出引用源/信源类型空壳
    assert "引用源分析" not in text
    assert "信源类型" not in text
    assert "高权重来源内容追踪" not in text


def test_pdf_renderer_omits_empty_sentiment_module():
    context = _minimal_context(with_sources=False, with_prompts=False)

    pdf_bytes = render_pdf(context)
    text = _extract_text(pdf_bytes)

    assert "AI 舆情分析" not in text
    assert "舆情修复建议" not in text


def test_create_and_download_pdf_report_keeps_api_contract(
    client, analyzed_run, tmp_path, monkeypatch
):
    """接口契约：formats=["pdf"] 不变，worker 完成后下载仍为 application/pdf。"""
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("REPORT_PDF_ENGINE", "reportlab")
    from app.core.config import get_settings

    get_settings.cache_clear()

    create_resp = client.post(
        f"/api/geo-monitoring/runs/{analyzed_run['run_id']}/reports",
        json={"formats": ["pdf"]},
    )
    body = create_resp.json()
    assert body["code"] == 0
    [report] = body["data"]["reports"]
    assert report["status"] == "pending"
    assert report["format"] == "pdf"
    assert report["file_name"].endswith(".pdf")

    report_actor.generate_report_task(report["id"])

    download_resp = client.get(f"/api/geo-monitoring/reports/{report['id']}/download")
    assert download_resp.status_code == 200
    assert download_resp.headers["content-type"] == "application/pdf"
    assert download_resp.content.startswith(b"%PDF")

    # 端到端确认新结构化模板被使用
    text = _extract_text(download_resp.content)
    assert "报告简介" in text
    assert "优化建议" in text
