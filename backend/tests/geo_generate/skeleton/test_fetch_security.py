"""URL 白名单与 SSRF 安全策略。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

import pytest

from app.geo_generate.skeleton.agents.fetch_security import FetchSecurityError, UrlSecurityPolicy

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
