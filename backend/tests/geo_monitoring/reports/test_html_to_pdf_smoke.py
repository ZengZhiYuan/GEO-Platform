"""真实 Chromium HTML->PDF 渲染 smoke 测试。

monkeypatch 类用例（``test_html_to_pdf_engine``）只能证明引擎选择与 fallback 逻辑正确，
无法证明容器内 ``/usr/bin/chromium`` 能稳定把结构化 HTML 打成目标视觉 PDF。本 smoke 在
Chromium/Playwright 可用时做一次端到端真实渲染，不可用时自动 skip，不阻塞 CI。

建议在具备 Chromium 的环境（本地或镜像 CI job）显式运行：

```bash
backend/.venv/Scripts/python.exe -m pytest -v backend/tests/geo_monitoring/reports/test_html_to_pdf_smoke.py
```
"""

from __future__ import annotations

import functools
import io

import pytest
from pypdf import PdfReader

from app.geo_monitoring.reports.html_renderer import render_structured_html
from app.geo_monitoring.reports.html_to_pdf import render_pdf_from_html
from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


@functools.lru_cache(maxsize=1)
def _chromium_available() -> bool:
    """探测 Playwright + Chromium 是否可用，结果在会话内缓存。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"]
            )
            browser.close()
    except Exception:
        return False
    return True


@pytest.mark.skipif(not _chromium_available(), reason="Chromium/Playwright 不可用，跳过真实渲染 smoke")
def test_render_pdf_from_html_real_chromium_produces_valid_chinese_pdf():
    """真实 Chromium 把结构化 HTML 打成多页 PDF，中文模块标题可抽出（字体/编码无乱码）。"""
    context = _minimal_context(with_sources=True, with_prompts=True)
    html = render_structured_html(build_structured_report(context))

    pdf = render_pdf_from_html(html, timeout_ms=30000)

    assert pdf.startswith(b"%PDF")
    # 真实矢量 PDF 显著大于 monkeypatch 占位；多模块结构化报告至少数万字节
    assert len(pdf) > 10000

    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    for phrase in ["报告简介", "整体表现", "平台品牌得分", "优化建议"]:
        assert phrase in text, f"真实 PDF 文本缺少 {phrase}（疑似字体/编码问题）"
