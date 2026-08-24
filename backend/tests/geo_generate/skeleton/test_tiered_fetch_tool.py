"""两级抓取：httpx 正文抽取（extract_article_body）与 Playwright 回退（不触网）。"""

from __future__ import annotations

import asyncio

import httpx

from app.geo_generate.clients import fetch_tool as fetch_tool_mod
from app.geo_generate.clients.fetch_security import UrlSecurityPolicy
from app.geo_generate.clients.fetch_tool import TieredUrlFetcher
from app.geo_generate.clients.playwright_runtime import PlaywrightFetchError, RenderedPage

URL = "https://example.com/a"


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
    playwright: FakePlaywrightRuntime | None = None,
    playwright_error: str | None = None,
) -> TieredUrlFetcher:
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
    policy = UrlSecurityPolicy(allowed_urls={URL}, resolver=_public_resolver)
    return TieredUrlFetcher(
        http_client=client,
        playwright_runtime=playwright,
        security_policy=policy,
    )


def test_raw_html_body_extract_success_does_not_start_playwright() -> None:
    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(
            raw_html="<article>原始正文</article>",
            playwright=runtime,
        )
        result = await fetcher.fetch_once(URL)
        assert result.ok is True and result.method == "trafilatura"
        assert result.text == "原始正文"
        assert runtime.calls == 0

    asyncio.run(_run())


def test_quoted_texts_are_forwarded_to_body_extract(monkeypatch) -> None:
    received: list[tuple[str, tuple[str, ...]]] = []

    def fake_extract(html: str, *, quoted_texts=()):
        received.append((html, tuple(quoted_texts)))
        return "正文"

    monkeypatch.setattr(fetch_tool_mod, "extract_article_body", fake_extract)

    async def _run() -> None:
        fetcher = make_fetcher(raw_html="<article>正文</article>")
        result = await fetcher.fetch_once(
            URL,
            quoted_texts=["平台引用句子A", "平台引用句子B"],
        )
        assert result.ok is True and result.method == "trafilatura"
        assert received, "fetch_once 必须调用 extract_article_body"
        assert received[0][1] == ("平台引用句子A", "平台引用句子B")

    asyncio.run(_run())


def test_empty_primary_extraction_uses_rendered_html() -> None:
    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(raw_html="", playwright=runtime)
        result = await fetcher.fetch_once(URL)
        assert runtime.page_content_called is True
        assert result.ok is True and result.method == "playwright"
        assert result.text == "渲染后正文"

    asyncio.run(_run())


def test_quoted_texts_forwarded_on_playwright_fallback(monkeypatch) -> None:
    received: list[tuple[str, tuple[str, ...]]] = []

    def fake_extract(html: str, *, quoted_texts=()):
        received.append((html, tuple(quoted_texts)))
        # 第一次（httpx 主路径）返回 None 强制走 Playwright 回退
        return None if len(received) == 1 else "渲染后正文"

    monkeypatch.setattr(fetch_tool_mod, "extract_article_body", fake_extract)

    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(raw_html="<article>正文</article>", playwright=runtime)
        result = await fetcher.fetch_once(URL, quoted_texts=["平台引用句子A"])
        assert runtime.page_content_called is True
        assert result.ok is True and result.method == "playwright"
        assert len(received) == 2
        assert received[1][1] == ("平台引用句子A",)
        # Playwright 渲染携带同一 SSRF 安全策略（网络目标校验不因回退而绕过）
        assert runtime.last_security_policy is fetcher._security

    asyncio.run(_run())


def test_both_levels_fail_skips_url() -> None:
    async def _run() -> None:
        result = await make_fetcher(
            raw_error="timeout",
            playwright_error="playwright_timeout",
        ).fetch_once(URL)
        assert result.ok is False and result.method is None
        assert result.primary_error == "timeout"
        assert result.fallback_error == "playwright_timeout"

    asyncio.run(_run())
