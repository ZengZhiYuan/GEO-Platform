"""PlaywrightRuntime：浏览器复用、Context 关闭与子资源 SSRF 拦截（Fake，不启真实 Chromium）。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.geo_generate.clients.fetch_security import FetchSecurityError, UrlSecurityPolicy
from app.geo_generate.clients.playwright_runtime import (
    PlaywrightFetchError,
    PlaywrightRuntime,
)


async def _public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


allow_public_example = UrlSecurityPolicy(
    allowed_urls={"https://example.com/a", "https://example.com/b"},
    resolver=_public_resolver,
)

policy_rejecting_private = UrlSecurityPolicy(
    allowed_urls={"https://example.com/a"},
    resolver=_public_resolver,
)


class _FakeRoute:
    def __init__(self, url: str) -> None:
        self.request = type("Req", (), {"url": url})()
        self.aborted = False
        self.continued = False

    async def abort(self) -> None:
        self.aborted = True

    async def continue_(self) -> None:
        self.continued = True


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakePage:
    def __init__(self, context: "_FakeContext") -> None:
        self._context = context
        self.url = ""

    async def goto(self, url: str, **_kwargs: Any) -> _FakeResponse:
        self.url = url
        # 主文档 + 私有子资源均走 route，以验证安全策略
        for target in (url, "http://127.0.0.1/internal.js"):
            for handler in self._context.route_handlers:
                route = _FakeRoute(target)
                result = handler(route)
                if asyncio.iscoroutine(result):
                    await result
        return _FakeResponse(200)

    async def content(self) -> str:
        if self._context.read_error_on == "content":
            raise RuntimeError("page is navigating")
        return self._context.html

    async def title(self) -> str:
        if self._context.read_error_on == "title":
            raise RuntimeError("page is navigating")
        return self._context.title


class _FakeContext:
    def __init__(self, factory: "FakePlaywrightFactory") -> None:
        self._factory = factory
        self.route_handlers: list[Any] = []
        self.html = factory.html
        self.title = factory.title
        self.read_error_on = factory.read_error_on

    async def route(self, _pattern: str, handler: Any) -> None:
        self.route_handlers.append(handler)

    async def new_page(self) -> _FakePage:
        return _FakePage(self)

    async def close(self) -> None:
        self._factory.contexts_closed += 1


class _FakeBrowser:
    def __init__(self, factory: "FakePlaywrightFactory") -> None:
        self._factory = factory

    async def new_context(self, **_kwargs: Any) -> _FakeContext:
        self._factory.contexts_created += 1
        return _FakeContext(self._factory)

    async def close(self) -> None:
        self._factory.browser_closed = True


class _FakeChromium:
    def __init__(self, factory: "FakePlaywrightFactory") -> None:
        self._factory = factory

    async def launch(self, **_kwargs: Any) -> _FakeBrowser:
        self._factory.browser_launches += 1
        if self._factory.launch_delay > 0:
            await asyncio.sleep(self._factory.launch_delay)
        return _FakeBrowser(self._factory)


class _FakePlaywright:
    def __init__(self, factory: "FakePlaywrightFactory") -> None:
        self.chromium = _FakeChromium(factory)
        self._factory = factory

    async def stop(self) -> None:
        return None


class FakePlaywrightFactory:
    def __init__(
        self,
        *,
        html: str = "<html><body>ok</body></html>",
        title: str = "Example",
        launch_delay: float = 0.0,
        read_error_on: str | None = None,
    ) -> None:
        self.browser_launches = 0
        self.contexts_created = 0
        self.contexts_closed = 0
        self.browser_closed = False
        self.html = html
        self.title = title
        self.launch_delay = launch_delay
        self.read_error_on = read_error_on

    async def __call__(self) -> _FakePlaywright:
        return _FakePlaywright(self)


def test_runtime_reuses_browser_and_closes_context_per_url() -> None:
    async def _run() -> None:
        fake_playwright_factory = FakePlaywrightFactory()
        runtime = PlaywrightRuntime(
            timeout_seconds=30,
            concurrency=2,
            executable_path=None,
            max_html_bytes=2_000_000,
            factory=fake_playwright_factory,
        )
        await runtime.render_html(
            "https://example.com/a", security_policy=allow_public_example
        )
        await runtime.render_html(
            "https://example.com/b", security_policy=allow_public_example
        )
        assert fake_playwright_factory.browser_launches == 1
        assert fake_playwright_factory.contexts_created == 2
        assert fake_playwright_factory.contexts_closed == 2
        await runtime.aclose()
        assert fake_playwright_factory.browser_closed is True

    asyncio.run(_run())


def test_context_route_blocks_private_subresource() -> None:
    async def _run() -> None:
        fake_playwright_factory = FakePlaywrightFactory()
        runtime = PlaywrightRuntime(
            timeout_seconds=30,
            concurrency=2,
            executable_path=None,
            max_html_bytes=2_000_000,
            factory=fake_playwright_factory,
        )
        result = await runtime.render_html(
            "https://example.com/a", security_policy=policy_rejecting_private
        )
        assert "http://127.0.0.1/internal.js" in result.aborted_requests
        await runtime.aclose()

    asyncio.run(_run())


@pytest.mark.parametrize("read_error_on", ["content", "title"])
def test_page_read_failure_is_mapped_to_controlled_fetch_error(
    read_error_on: str,
) -> None:
    async def _run() -> None:
        fake_playwright_factory = FakePlaywrightFactory(read_error_on=read_error_on)
        runtime = PlaywrightRuntime(
            timeout_seconds=30,
            concurrency=1,
            executable_path=None,
            max_html_bytes=2_000_000,
            factory=fake_playwright_factory,
        )

        with pytest.raises(PlaywrightFetchError) as exc_info:
            await runtime.render_html(
                "https://example.com/a", security_policy=allow_public_example
            )

        assert exc_info.value.code == "playwright_http_error"
        assert fake_playwright_factory.contexts_closed == 1
        await runtime.aclose()

    asyncio.run(_run())


def test_concurrent_cold_start_launches_browser_once() -> None:
    async def _run() -> None:
        fake_playwright_factory = FakePlaywrightFactory(launch_delay=0.05)
        runtime = PlaywrightRuntime(
            timeout_seconds=30,
            concurrency=2,
            executable_path=None,
            max_html_bytes=2_000_000,
            factory=fake_playwright_factory,
        )
        await asyncio.gather(
            runtime.render_html(
                "https://example.com/a", security_policy=allow_public_example
            ),
            runtime.render_html(
                "https://example.com/b", security_policy=allow_public_example
            ),
        )
        assert fake_playwright_factory.browser_launches == 1
        assert fake_playwright_factory.contexts_created == 2
        assert fake_playwright_factory.contexts_closed == 2
        await runtime.aclose()
        assert fake_playwright_factory.browser_closed is True

    asyncio.run(_run())


def test_init_rejects_security_policy_argument() -> None:
    with pytest.raises(TypeError):
        PlaywrightRuntime(
            timeout_seconds=5,
            concurrency=1,
            max_html_bytes=10_000,
            security_policy=allow_public_example,
            factory=FakePlaywrightFactory(),
        )


def test_render_html_uses_per_call_security_policy() -> None:
    async def _run() -> None:
        runtime = PlaywrightRuntime(
            timeout_seconds=5,
            concurrency=1,
            max_html_bytes=10_000,
            factory=FakePlaywrightFactory(),
        )
        policy_a = UrlSecurityPolicy({"https://a.example/x"}, _public_resolver)
        policy_b = UrlSecurityPolicy({"https://b.example/y"}, _public_resolver)

        await runtime.render_html("https://a.example/x", security_policy=policy_a)
        # 第二次调用换白名单：校验用的是这次传入的 policy_b，不是构造时留存的策略。
        with pytest.raises(FetchSecurityError):
            await runtime.render_html("https://a.example/x", security_policy=policy_b)
        await runtime.aclose()

    asyncio.run(_run())
