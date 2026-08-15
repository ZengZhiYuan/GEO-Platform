"""两级抓取：httpx 正文抽取（extract_article_body）与 Playwright 回退（不触网）。"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.geo_generate.agents import fetch_tool as fetch_tool_mod
from app.geo_generate.agents.fetch_security import UrlSecurityPolicy
from app.geo_generate.agents.fetch_tool import TieredUrlFetcher
from app.geo_generate.agents.playwright_runtime import PlaywrightFetchError, RenderedPage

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
        self._html = rendered_html
        self._error = error
        self._title = title

    async def render_html(self, url: str) -> RenderedPage:
        self.calls += 1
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


def test_playwright_extract_error_propagates_not_unavailable(monkeypatch) -> None:
    """审查 P1-6：渲染成功但正文抽取器抛异常，不得误报 playwright_unavailable。

    抽取异常是单 URL 抓取业务失败，应向外传播；经 fetch_url_safely 统一映射
    为 fetch_failed，与 httpx 主路径抽取异常分类一致。
    """
    calls: list[str] = []

    def fake_extract(html: str, *, quoted_texts=()):
        calls.append("called")
        # 第一次（httpx 主路径）返回 None 强制走 Playwright 回退
        if len(calls) == 1:
            return None
        raise RuntimeError("body extractor crashed")

    monkeypatch.setattr(fetch_tool_mod, "extract_article_body", fake_extract)

    async def _run() -> None:
        fetcher = make_fetcher(
            raw_html="<article>正文</article>",
            playwright=FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>"),
        )
        # 直接调用：抽取异常向外传播，不降级为 playwright_unavailable
        with pytest.raises(RuntimeError, match="body extractor crashed"):
            await fetcher.fetch_once(URL)
        # 经统一安全包装：映射为 fetch_failed，而非 playwright_unavailable
        outcome = await fetch_tool_mod.fetch_url_safely(
            fetcher, url=URL, quoted_texts=()
        )
        assert outcome.ok is False
        assert outcome.primary_error == "fetch_failed"
        assert outcome.fallback_error is None

    asyncio.run(_run())


def test_playwright_extract_empty_still_maps_extract_failed(monkeypatch) -> None:
    """渲染成功且抽取返回 None：仍映射为 fallback 抽取失败语义（无回归）。"""
    monkeypatch.setattr(
        fetch_tool_mod,
        "extract_article_body",
        lambda html, quoted_texts=(): None,
    )

    async def _run() -> None:
        fetcher = make_fetcher(
            raw_html="",
            playwright=FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>"),
        )
        outcome = await fetch_tool_mod.fetch_url_safely(
            fetcher, url=URL, quoted_texts=()
        )
        assert outcome.ok is False
        assert outcome.primary_error == "extract_failed"
        assert outcome.fallback_error == "playwright_extract_failed"

    asyncio.run(_run())
