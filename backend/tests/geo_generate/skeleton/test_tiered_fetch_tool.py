"""两级抓取：Trafilatura 主路径与 Playwright 回退（不触网）。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx

from app.geo_generate.skeleton.agents.fetch_security import UrlSecurityPolicy
from app.geo_generate.skeleton.agents.fetch_tool import TieredUrlFetcher
from app.geo_generate.skeleton.agents.playwright_runtime import PlaywrightFetchError, RenderedPage


class ScriptedExtractor:
    def __init__(self, results: list[str | None]) -> None:
        self._results = list(results)

    def __call__(self, html: str) -> str | None:
        if not self._results:
            return None
        return self._results.pop(0)


class FakePlaywrightRuntime:
    def __init__(
        self,
        *,
        rendered_html: str | None = None,
        error: str | None = None,
        title: str = "",
    ) -> None:
        self.calls = 0
        self.page_content_called = False
        self.last_security_policy = None
        self._html = rendered_html
        self._error = error
        self._title = title

    async def render_html(self, url: str, *, security_policy: UrlSecurityPolicy) -> RenderedPage:
        self.calls += 1
        self.last_security_policy = security_policy
        if self._error is not None:
            raise PlaywrightFetchError(self._error)
        self.page_content_called = True
        return RenderedPage(
            final_url=url,
            title=self._title,
            html=self._html or "",
        )


async def _public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


def make_fetcher(
    *,
    raw_html: str | None = "<article>原始正文</article>",
    raw_error: str | None = None,
    extractor: Callable[[str], str | None] | None = None,
    playwright: FakePlaywrightRuntime | None = None,
    playwright_error: str | None = None,
) -> TieredUrlFetcher:
    url = "https://example.com/a"

    if playwright is None:
        playwright = FakePlaywrightRuntime(
            rendered_html="<article>渲染后正文</article>",
            error=playwright_error,
            title="Rendered",
        )
    elif playwright_error is not None:
        playwright = FakePlaywrightRuntime(error=playwright_error)

    def handler(request: httpx.Request) -> httpx.Response:
        if raw_error == "timeout":
            raise httpx.TimeoutException("timeout")
        if raw_error is not None:
            raise httpx.RequestError(raw_error, request=request)
        return httpx.Response(
            200,
            text=raw_html or "",
            headers={"content-type": "text/html; charset=utf-8"},
        )

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    )
    policy = UrlSecurityPolicy(allowed_urls={url}, resolver=_public_resolver)
    if extractor is None:
        extractor = lambda _html: "原始正文"

    return TieredUrlFetcher(
        http_client=client,
        extractor=extractor,
        playwright_runtime=playwright,
        security_policy=policy,
    )


def test_raw_html_trafilatura_success_does_not_start_playwright() -> None:
    async def _run() -> None:
        fetcher = make_fetcher(
            raw_html="<article>原始正文</article>",
            extractor=lambda _: "原始正文",
        )
        result = await fetcher.fetch_once("https://example.com/a")
        assert result.ok is True and result.method == "trafilatura"
        assert fetcher.playwright.calls == 0

    asyncio.run(_run())


def test_empty_primary_extraction_uses_rendered_html_then_trafilatura() -> None:
    async def _run() -> None:
        extractor = ScriptedExtractor([None, "渲染后正文"])
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(extractor=extractor, playwright=runtime)
        result = await fetcher.fetch_once("https://example.com/a")
        assert runtime.page_content_called is True
        assert result.ok is True and result.method == "playwright"
        assert runtime.last_security_policy is fetcher._security

    asyncio.run(_run())


def test_both_levels_fail_skips_url() -> None:
    async def _run() -> None:
        result = await make_fetcher(
            raw_error="timeout",
            playwright_error="playwright_timeout",
        ).fetch_once("https://example.com/a")
        assert result.ok is False and result.method is None
        assert result.primary_error == "timeout"
        assert result.fallback_error == "playwright_timeout"

    asyncio.run(_run())
