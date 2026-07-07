"""``html_to_pdf`` Chromium 启动参数测试。

锁死容器 headless 稳定性所需的启动参数（``--no-sandbox``、``--disable-dev-shm-usage``、
``--disable-gpu``、``--disable-crash-reporter``、``--font-render-hinting=medium``），
避免回归导致容器内 Chromium 启动崩溃（``chrome_crashpad_handler: --database is required``、
``signal=SIGTRAP``、``Target page, context or browser has been closed``）。

不启动真实 Chromium，通过替换 ``sync_playwright`` 捕获 ``chromium.launch`` 入参。
"""

from __future__ import annotations

from app.geo_monitoring.reports.html_to_pdf import render_pdf_from_html


class _FakePage:
    def set_content(self, html, *, wait_until=None, timeout=None):
        return None

    def pdf(self, **kwargs):
        return b"%PDF-fake"


class _FakeBrowser:
    def new_page(self, **kwargs):
        return _FakePage()

    def close(self):
        return None


class _FakeChromium:
    def __init__(self, recorder):
        self._recorder = recorder

    def launch(self, **kwargs):
        self._recorder.update(kwargs)
        return _FakeBrowser()


class _FakePlaywright:
    def __init__(self, recorder):
        self.chromium = _FakeChromium(recorder)


class _FakePlaywrightCtx:
    def __init__(self, recorder):
        self._pw = _FakePlaywright(recorder)

    def __enter__(self):
        return self._pw

    def __exit__(self, *exc):
        return False


def test_chromium_launch_args_include_container_stability_flags(monkeypatch):
    recorder: dict = {}

    def fake_sync_playwright():
        return _FakePlaywrightCtx(recorder)

    # render_pdf_from_html 在函数内 ``from playwright.sync_api import sync_playwright``
    monkeypatch.setattr("playwright.sync_api.sync_playwright", fake_sync_playwright)

    pdf = render_pdf_from_html("<html></html>", timeout_ms=1000)

    assert pdf == b"%PDF-fake"
    args = recorder.get("args")
    assert args is not None
    for flag in (
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--disable-crash-reporter",
        "--font-render-hinting=medium",
    ):
        assert flag in args, f"缺少 Chromium 启动参数 {flag}"
    assert recorder.get("headless") is True


def test_smoke_resolves_system_chromium_path_from_settings(monkeypatch):
    """容器镜像 ``PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1``，只有系统 ``/usr/bin/chromium``。

    smoke 必须把 ``REPORT_CHROMIUM_EXECUTABLE_PATH`` 透传给 ``render_pdf_from_html``，
    否则容器内 smoke 验证的不是本次修复目标浏览器（系统 Chromium），P1 的容器 smoke 证据失效。
    本地未配置时回退 None，交由 Playwright 使用自带浏览器，保持既有行为。
    """
    from app.core.config import get_settings
    from tests.geo_monitoring.reports.test_html_to_pdf_smoke import _chromium_executable_path

    monkeypatch.setenv("REPORT_CHROMIUM_EXECUTABLE_PATH", "/usr/bin/chromium")
    get_settings.cache_clear()
    try:
        assert _chromium_executable_path() == "/usr/bin/chromium"
    finally:
        monkeypatch.setenv("REPORT_CHROMIUM_EXECUTABLE_PATH", "")
        get_settings.cache_clear()

    assert _chromium_executable_path() is None

