"""HTML -> PDF 转换，Chromium/Playwright 主路径。

只在真正需要打印 PDF 时才 ``import playwright``，保证未安装 Playwright 的环境
（本地开发、CI）仍可导入本模块；调用 ``render_pdf_from_html`` 时若 Playwright 缺失
或 Chromium 启动失败，会抛出清晰异常，由上层决定是否回退 ReportLab。

约束：
- 不访问外部网络资源（HTML 模板本身已无外链）；
- 转换失败时抛出异常，不静默吞错；
- 调用方负责超时与可执行文件路径（来自 ``REPORT_*`` 配置）。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class HtmlToPdfError(RuntimeError):
    """Chromium/Playwright 转 PDF 失败的统一异常。"""


# 使用 Chromium 将 HTML 字符串打印为 A4 PDF 二进制。
def render_pdf_from_html(
    html: str,
    *,
    timeout_ms: int,
    executable_path: str | None = None,
    display_header_footer: bool = False,
    header_template: str | None = None,
    footer_template: str | None = None,
    margin: dict[str, str] | None = None,
) -> bytes:
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 依赖未安装时由测试触发
        raise HtmlToPdfError(
            "playwright 未安装，无法使用 Chromium 渲染 PDF；请安装 playwright 或启用 ReportLab fallback"
        ) from exc

    launch_kwargs: dict = {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            # 容器内无 GPU，禁用 GPU 加速避免启动期崩溃
            "--disable-gpu",
            # 关闭 crash reporter，避免 chrome_crashpad_handler 因缺少 --database/可写目录
            # 触发 SIGTRAP 拖垮 Chromium 启动
            "--disable-crash-reporter",
            "--font-render-hinting=medium",
        ],
    }
    if executable_path:
        launch_kwargs["executable_path"] = executable_path

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            try:
                page = browser.new_page(viewport={"width": 1240, "height": 1754})
                page.set_content(html, wait_until="networkidle", timeout=timeout_ms)
                pdf_kwargs: dict = {
                    "format": "A4",
                    "print_background": True,
                    "prefer_css_page_size": True,
                    "margin": margin
                    or {"top": "0", "right": "0", "bottom": "0", "left": "0"},
                }
                if display_header_footer:
                    pdf_kwargs["display_header_footer"] = True
                    pdf_kwargs["header_template"] = header_template or "<span></span>"
                    pdf_kwargs["footer_template"] = footer_template or "<span></span>"
                return page.pdf(**pdf_kwargs)
            finally:
                browser.close()
    except PlaywrightTimeoutError as exc:
        raise HtmlToPdfError(f"Chromium 渲染 PDF 超时（{timeout_ms}ms）") from exc
    except PlaywrightError as exc:
        raise HtmlToPdfError(f"Chromium 渲染 PDF 失败：{exc}") from exc
