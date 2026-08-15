"""URL 白名单与 SSRF 安全策略。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx
import pytest

from app.geo_generate.agents.fetch_security import FetchSecurityError, UrlSecurityPolicy
from app.geo_generate.agents.fetch_tool import TieredUrlFetcher

Resolver = Callable[[str], Awaitable[Sequence[str]]]


async def public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


def fake_resolver_for(url: str) -> Resolver:
    """按 URL host 返回对应解析结果；字面量 IP 原样返回。"""

    async def _resolve(host: str) -> list[str]:
        if host.startswith("[") and host.endswith("]"):
            return [host[1:-1]]
        try:
            import ipaddress

            ipaddress.ip_address(host)
            return [host]
        except ValueError:
            return ["93.184.216.34"]

    return _resolve


async def resolver_public_then_private(host: str) -> list[str]:
    if host == "internal.example":
        return ["10.0.0.9"]
    return ["93.184.216.34"]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/a",
        "http://[::1]/a",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.8/a",
        "file:///etc/passwd",
    ],
)
def test_rejects_non_public_targets(url: str) -> None:
    async def _run() -> None:
        policy = UrlSecurityPolicy(allowed_urls={url}, resolver=fake_resolver_for(url))
        with pytest.raises(FetchSecurityError):
            await policy.validate_network_target(url)

    asyncio.run(_run())


@pytest.mark.parametrize(
    "url",
    [
        "http://224.0.0.1/a",
        "http://239.255.255.250/ssdp",
        "http://[ff02::1]/mcast",
    ],
)
def test_rejects_multicast_targets(url: str) -> None:
    """SPEC D15：禁止组播等非公网单播目标（Python is_global 对组播可返回 True）。"""

    async def _run() -> None:
        policy = UrlSecurityPolicy(allowed_urls={url}, resolver=fake_resolver_for(url))
        with pytest.raises(FetchSecurityError) as exc:
            await policy.validate_network_target(url)
        assert exc.value.code == "ssrf_blocked"

    asyncio.run(_run())


def test_rejects_url_outside_combo_allowlist() -> None:
    async def _run() -> None:
        policy = UrlSecurityPolicy(
            allowed_urls={"https://example.com/a"},
            resolver=public_resolver,
        )
        with pytest.raises(FetchSecurityError) as exc:
            await policy.validate_allowed_url("https://example.com/b")
        assert exc.value.code == "not_allowed"

    asyncio.run(_run())


def test_redirect_target_is_revalidated() -> None:
    async def _run() -> None:
        policy = UrlSecurityPolicy(
            allowed_urls={"https://example.com/a"},
            resolver=resolver_public_then_private,
        )
        with pytest.raises(FetchSecurityError):
            await policy.validate_network_target("http://internal.example/next")

    asyncio.run(_run())


def test_rejects_userinfo_in_url() -> None:
    async def _run() -> None:
        policy = UrlSecurityPolicy(
            allowed_urls={"https://user:pass@example.com/a"},
            resolver=public_resolver,
        )
        with pytest.raises(FetchSecurityError):
            await policy.validate_network_target("https://user:pass@example.com/a")

    asyncio.run(_run())


def test_allows_public_https_target() -> None:
    async def _run() -> None:
        url = "https://example.com/a"
        policy = UrlSecurityPolicy(allowed_urls={url}, resolver=public_resolver)
        await policy.validate_allowed_url(url)
        await policy.validate_network_target(url)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 两级抓取的 Playwright 不可用映射（Task 7）
# ---------------------------------------------------------------------------


class _BrokenPlaywrightRuntime:
    """模拟 run 级 Playwright 初始化/渲染不可用：抛普通异常。"""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.rendered_urls: list[str] = []

    async def render_html(self, url: str) -> Any:
        self.rendered_urls.append(url)
        raise self._error


def _make_tiered_fetcher(
    runtime: Any,
    http_client: httpx.AsyncClient,
) -> TieredUrlFetcher:
    """组装两级抓取器：共享测试提供的 MockTransport client 与安全策略。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(
                200,
                text="<article>正文A</article>",
                headers={"content-type": "text/html; charset=utf-8"},
            )
        return httpx.Response(
            200,
            text="",
            headers={"content-type": "text/html; charset=utf-8"},
        )

    policy = UrlSecurityPolicy(
        allowed_urls={"https://example.com/a", "https://example.com/b"},
        resolver=public_resolver,
    )
    return TieredUrlFetcher(
        http_client=http_client,
        playwright_runtime=runtime,
        security_policy=policy,
    )


URL_HTTPX_OK = "https://example.com/a"
URL_NEEDS_FALLBACK = "https://example.com/b"


def test_playwright_unavailable_maps_to_fallback_outcome() -> None:
    """Playwright runtime 初始化/渲染不可用 → fallback_error=playwright_unavailable。

    httpx 已成功的 URL 不受影响（不进入 Playwright 路径、不触碰 runtime）；
    需要 fallback 的 URL 明确映射为 fallback outcome，不伪造成 httpx 失败。
    """

    async def _run() -> None:
        runtime = _BrokenPlaywrightRuntime(RuntimeError("chromium launch failed"))
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: (
                    httpx.Response(
                        200,
                        text="<article>正文A</article>",
                        headers={"content-type": "text/html; charset=utf-8"},
                    )
                    if request.url.path == "/a"
                    else httpx.Response(
                        200,
                        text="",
                        headers={"content-type": "text/html; charset=utf-8"},
                    )
                )
            ),
            follow_redirects=False,
        ) as client:
            fetcher = _make_tiered_fetcher(runtime, client)
            ok = await fetcher.fetch_once(URL_HTTPX_OK)
            fallback = await fetcher.fetch_once(URL_NEEDS_FALLBACK)

        assert ok.ok is True and ok.method == "trafilatura"
        # httpx 成功 URL 不触碰 Playwright；只有需要 fallback 的 URL 走渲染
        assert URL_HTTPX_OK not in runtime.rendered_urls
        assert runtime.rendered_urls == [URL_NEEDS_FALLBACK]
        assert fallback.ok is False
        assert fallback.primary_error == "extract_failed"
        assert fallback.fallback_error == "playwright_unavailable"

    asyncio.run(_run())


def test_cancelled_error_propagates_through_playwright_fallback() -> None:
    """Playwright 回退路径不得把 asyncio.CancelledError 转成 playwright_unavailable。"""

    async def _run() -> None:
        runtime = _BrokenPlaywrightRuntime(asyncio.CancelledError())
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    text="",
                    headers={"content-type": "text/html; charset=utf-8"},
                )
            ),
            follow_redirects=False,
        ) as client:
            fetcher = _make_tiered_fetcher(runtime, client)
            with pytest.raises(asyncio.CancelledError):
                await fetcher.fetch_once(URL_NEEDS_FALLBACK)

    asyncio.run(_run())
