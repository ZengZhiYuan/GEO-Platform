"""进程级 PlaywrightRuntime 单例：惰性构建、跨调用复用、测试重置。"""

from __future__ import annotations

from types import SimpleNamespace

from app.geo_generate.skeleton.agents.chromium_process_runtime import (
    get_process_playwright_runtime,
    reset_process_playwright_runtime_for_tests,
)
from app.geo_generate.skeleton.agents.playwright_runtime import PlaywrightRuntime


class FakePlaywright:
    """占位 Playwright；本测试不启动浏览器。"""


def _fake_settings() -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS=5,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY=1,
        GEO_GENERATE_SKELETON_FETCH_MAX_BYTES=1_000,
        GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH="",
    )


def test_get_process_playwright_runtime_reuses_instance(monkeypatch):
    reset_process_playwright_runtime_for_tests()
    created: list[int] = []

    def _factory():
        created.append(1)
        return FakePlaywright()

    monkeypatch.setattr(
        "app.geo_generate.skeleton.agents.chromium_process_runtime._build_runtime",
        lambda settings: PlaywrightRuntime(
            timeout_seconds=5, concurrency=1, max_html_bytes=1_000, factory=_factory
        ),
    )
    first = get_process_playwright_runtime(settings=_fake_settings())
    second = get_process_playwright_runtime(settings=_fake_settings())
    assert first is second


def test_reset_process_playwright_runtime_clears_singleton(monkeypatch):
    reset_process_playwright_runtime_for_tests()
    instances: list[PlaywrightRuntime] = []

    def _build(_settings):
        runtime = PlaywrightRuntime(
            timeout_seconds=5, concurrency=1, max_html_bytes=1_000
        )
        instances.append(runtime)
        return runtime

    monkeypatch.setattr(
        "app.geo_generate.skeleton.agents.chromium_process_runtime._build_runtime",
        _build,
    )
    first = get_process_playwright_runtime(settings=_fake_settings())
    reset_process_playwright_runtime_for_tests()
    second = get_process_playwright_runtime(settings=_fake_settings())
    assert first is not second
    assert instances == [first, second]
