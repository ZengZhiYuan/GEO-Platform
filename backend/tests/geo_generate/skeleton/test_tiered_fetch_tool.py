"""两级抓取：httpx 正文抽取（extract_article_body）与 Playwright 回退（不触网）。"""

from __future__ import annotations

import asyncio

import httpx

from app.geo_generate.clients import fetch_tool as fetch_tool_mod
from app.geo_generate.clients.fetch_security import UrlSecurityPolicy
from app.geo_generate.clients.fetch_tool import TieredUrlFetcher
from app.geo_generate.clients.playwright_runtime import (
    PlaywrightFetchError,
    RenderedPage,
)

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
        self.last_user_agent: str | None = None
        self._html = rendered_html
        self._error = error
        self._title = title

    async def render_html(
        self,
        url: str,
        *,
        security_policy: UrlSecurityPolicy,
        user_agent: str | None = None,
    ) -> RenderedPage:
        self.calls += 1
        self.last_security_policy = security_policy
        self.last_user_agent = user_agent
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
    include_diagnostics: bool = False,
    force_playwright: bool = False,
    mobile_ua_domain_suffixes: tuple[str, ...] | None = None,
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
        include_diagnostics=include_diagnostics,
        force_playwright=force_playwright,
        mobile_ua_domain_suffixes=mobile_ua_domain_suffixes,
    )


def test_raw_html_body_extract_success_does_not_start_playwright() -> None:
    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(
            raw_html="<article>原始正文</article>",
            playwright=runtime,
        )
        result = await fetcher.fetch_once(URL, quoted_texts=["原始正文"])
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
        # count_quoted_hits 走真实实现：返回文本须含引用片段才能过闸门。
        monkeypatch.setattr(
            fetch_tool_mod, "count_quoted_hits", lambda text, *, quoted_texts: 1
        )
        fetcher = make_fetcher(raw_html="<article>正文</article>")
        result = await fetcher.fetch_once(
            URL,
            quoted_texts=["平台引用句子A", "平台引用句子B"],
        )
        assert result.ok is True and result.method == "trafilatura"
        assert received, "fetch_once 必须调用 extract_article_body"
        assert received[0][1] == ("平台引用句子A", "平台引用句子B")

    asyncio.run(_run())


def test_quoted_not_matched_fails_without_playwright_fallback() -> None:
    """抽取成功但一条引用都没命中：直接失败，不触发 Playwright 渲染回退。"""

    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(
            raw_html="<article>与引用无关的正文</article>", playwright=runtime
        )
        result = await fetcher.fetch_once(URL, quoted_texts=["平台引用句子X"])
        assert runtime.calls == 0 and runtime.page_content_called is False
        assert result.ok is False and result.method is None
        assert result.text is None
        assert result.primary_error == "quoted_not_matched"

    asyncio.run(_run())


def test_empty_quoted_texts_fails_without_fetching_playwright() -> None:
    """空 quoted_texts 列表同样不提取正文（严格口径：无引文佐证不产出）。"""

    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(
            raw_html="<article>任意正文</article>", playwright=runtime
        )
        result = await fetcher.fetch_once(URL)
        assert runtime.calls == 0
        assert result.ok is False
        assert result.primary_error == "quoted_not_matched"

    asyncio.run(_run())


def test_primary_unmatched_but_rendered_hit_succeeds_on_playwright_path() -> None:
    """主路径未命中但 Playwright 渲染后命中：闸门在渲染层放行，走 playwright 成功。"""

    async def _run() -> None:
        # httpx 拿到的是无正文的壳页面；引用句只出现在渲染后 HTML 中。
        runtime = FakePlaywrightRuntime(
            rendered_html="<article>原始正文 平台引用句子Y</article>"
        )
        fetcher = make_fetcher(raw_html="<div>加载中</div>", playwright=runtime)
        result = await fetcher.fetch_once(URL, quoted_texts=["平台引用句子Y"])
        assert runtime.page_content_called is True
        assert result.ok is True and result.method == "playwright"
        assert "平台引用句子Y" in (result.text or "")

    asyncio.run(_run())


def test_rendered_body_unmatched_also_fails_with_quoted_not_matched() -> None:
    """主路径抽取为空、渲染层抽出但未命中：fallback_error 记 quoted_not_matched。"""

    async def _run() -> None:
        runtime = FakePlaywrightRuntime(
            rendered_html="<article>渲染后无关正文</article>"
        )
        fetcher = make_fetcher(raw_html="", playwright=runtime)
        result = await fetcher.fetch_once(URL, quoted_texts=["平台引用句子Z"])
        assert result.ok is False
        assert result.primary_error == "extract_failed"
        assert result.fallback_error == "quoted_not_matched"

    asyncio.run(_run())


def test_empty_primary_extraction_uses_rendered_html() -> None:
    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(raw_html="", playwright=runtime)
        result = await fetcher.fetch_once(URL, quoted_texts=["渲染后正文"])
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
    # 渲染层闸门放行（本用例聚焦 quoted 透传与安全策略，不测命中语义）
    monkeypatch.setattr(
        fetch_tool_mod, "count_quoted_hits", lambda text, *, quoted_texts: 1
    )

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


def test_include_diagnostics_reports_primary_candidates() -> None:
    async def _run() -> None:
        result = await make_fetcher(
            raw_html="<article>原始正文 平台引用句子</article>",
            include_diagnostics=True,
        ).fetch_once(URL, quoted_texts=["平台引用句子"])
        assert result.ok is True
        assert result.diagnostics is not None
        primary = result.diagnostics["primary"]
        assert primary["selected_kind"] == "dom_anchor"
        assert primary["candidate_count"] >= 1
        assert primary["candidates"][0]["quoted_hits"] == 1
        assert primary["candidates"][0]["selected"] is True

    asyncio.run(_run())


def test_force_playwright_uses_rendered_body_even_when_primary_succeeds() -> None:
    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        result = await make_fetcher(
            raw_html="<article>原始正文</article>",
            playwright=runtime,
            include_diagnostics=True,
            force_playwright=True,
        ).fetch_once(URL, quoted_texts=["原始正文", "渲染后正文"])
        assert runtime.page_content_called is True
        assert result.ok is True
        assert result.method == "playwright"
        assert result.text == "渲染后正文"
        assert result.primary_error == "forced_playwright"
        assert result.diagnostics is not None
        assert set(result.diagnostics) == {"primary", "playwright"}

    asyncio.run(_run())


def test_mobile_domain_fallback_passes_mobile_ua_to_playwright() -> None:
    """命中移动域名后缀的 URL 回退 Playwright 时应带移动 UA。"""
    mobile_url = "https://m.ctrip.com/webapp/you/detail?articleId=1"

    async def _run() -> None:
        runtime = FakePlaywrightRuntime()
        fetcher = make_fetcher(
            raw_html="",
            playwright=runtime,
            mobile_ua_domain_suffixes=("ctrip.com",),
        )
        policy = UrlSecurityPolicy(
            allowed_urls={URL, mobile_url}, resolver=_public_resolver
        )
        fetcher._security = policy  # noqa: SLF001 — 测试内替换白名单以覆盖移动 URL
        await fetcher.fetch_once(mobile_url)
        assert runtime.last_user_agent is not None
        assert "iPhone" in runtime.last_user_agent

    asyncio.run(_run())


def test_desktop_domain_fallback_does_not_pass_user_agent() -> None:
    async def _run() -> None:
        runtime = FakePlaywrightRuntime()
        await make_fetcher(raw_html="", playwright=runtime).fetch_once(URL)
        assert runtime.last_user_agent is None

    asyncio.run(_run())


EXCLUDED_URLS = [
    "https://tw.trip.com/things-to-do/poi-12345/",
    "https://hk.trip.com/things-to-do/poi-67890/",
    "https://m.ctrip.com/webapp/you/xranking/cranking-abc/",
]


def test_excluded_urls_fail_without_any_fetch(monkeypatch) -> None:
    """命中排除规则（poi-/xranking/cranking）的 URL 不发起 httpx 与 Playwright。"""
    raw_calls: list[str] = []

    async def fake_raw_html(self, url: str):
        raw_calls.append(url)
        return "<article>正文</article>", None

    monkeypatch.setattr(
        fetch_tool_mod.TieredUrlFetcher, "_fetch_raw_html", fake_raw_html
    )

    for excluded in EXCLUDED_URLS:

        async def _run() -> None:
            runtime = FakePlaywrightRuntime(
                rendered_html="<article>渲染后正文</article>"
            )
            fetcher = make_fetcher(playwright=runtime)
            policy = UrlSecurityPolicy(
                allowed_urls={excluded}, resolver=_public_resolver
            )
            fetcher._security = policy  # noqa: SLF001 — 测试内替换白名单
            result = await fetcher.fetch_once(excluded)
            assert result.ok is False and result.method is None
            assert result.text is None
            assert result.primary_error == "url_excluded"
            assert runtime.calls == 0

        asyncio.run(_run())

    assert raw_calls == [], f"排除 URL 不应发起 httpx 请求，实际: {raw_calls}"


def test_same_domain_non_excluded_url_fetches_normally() -> None:
    """同域名未命中排除子串的 URL 照常抓取（tw.trip.com 非 poi 页）。"""
    ok_url = "https://tw.trip.com/things-to-do/activity-123.html"

    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(
            raw_html="<article>原始正文</article>",
            playwright=runtime,
        )
        policy = UrlSecurityPolicy(allowed_urls={ok_url}, resolver=_public_resolver)
        fetcher._security = policy  # noqa: SLF001 — 测试内替换白名单
        result = await fetcher.fetch_once(ok_url, quoted_texts=["原始正文"])
        assert result.ok is True and result.method == "trafilatura"
        assert runtime.calls == 0

    asyncio.run(_run())


def test_m_ctrip_non_xranking_url_fetches_normally() -> None:
    """m.ctrip.com 未命中 xranking/cranking 的 URL 照常抓取。"""
    ok_url = "https://m.ctrip.com/webapp/you/detail?articleId=1"

    async def _run() -> None:
        runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
        fetcher = make_fetcher(
            raw_html="<article>原始正文</article>",
            playwright=runtime,
        )
        policy = UrlSecurityPolicy(allowed_urls={ok_url}, resolver=_public_resolver)
        fetcher._security = policy  # noqa: SLF001 — 测试内替换白名单
        result = await fetcher.fetch_once(ok_url, quoted_texts=["原始正文"])
        assert result.ok is True and result.method == "trafilatura"
        assert runtime.calls == 0

    asyncio.run(_run())
