"""DoH DNS 解析器：缓存、in-flight 去重与系统 DNS 回退（不触网）。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx

from app.geo_generate.skeleton.agents.doh_resolver import DohDnsResolver
from app.geo_generate.skeleton.agents.fetch_security import UrlSecurityPolicy

Resolver = Callable[[str], list[str]]


def _answer(*, a: list[str] | None = None, aaaa: list[str] | None = None) -> dict:
    answers: list[dict] = []
    for ip in a or []:
        answers.append({"name": "host", "type": 1, "TTL": 60, "data": ip})
    for ip in aaaa or []:
        answers.append({"name": "host", "type": 28, "TTL": 60, "data": ip})
    return {"Status": 0, "Answer": answers}


def _build_resolver(
    *,
    handler: Callable[[httpx.Request], httpx.Response],
    fallback: Resolver | None = None,
    **kwargs,
) -> DohDnsResolver:
    transport = httpx.MockTransport(handler)
    return DohDnsResolver(
        transport=transport,
        fallback=fallback,
        ttl_seconds=60,
        **kwargs,
    )


def test_resolve_returns_a_and_aaaa_records() -> None:
    resolver = _build_resolver(
        handler=lambda _req: httpx.Response(
            200,
            json=_answer(a=["93.184.216.34"], aaaa=["2606:2800:220:1::1"]),
        )
    )

    async def _run() -> None:
        ips = await resolver.resolve("example.com")
        assert set(ips) == {"93.184.216.34", "2606:2800:220:1::1"}

    asyncio.run(_run())


def test_cache_hits_second_call_without_network() -> None:
    calls = {"n": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_answer(a=["93.184.216.34"]))

    resolver = _build_resolver(handler=handler)

    async def _run() -> None:
        await resolver.resolve("example.com")
        first = calls["n"]
        assert first == 2  # A + AAAA 各一次
        await resolver.resolve("example.com")
        assert calls["n"] == first  # 命中缓存，无新增请求

    asyncio.run(_run())


def test_doh_error_falls_back_to_system_resolver() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.RequestError("boom", request=_req)

    fallback_calls = {"n": 0}

    async def fallback(host: str) -> list[str]:
        fallback_calls["n"] += 1
        return ["93.184.216.34"]

    resolver = _build_resolver(handler=handler, fallback=fallback)

    async def _run() -> None:
        ips = await resolver.resolve("example.com")
        assert ips == ["93.184.216.34"]
        assert fallback_calls["n"] == 1

    asyncio.run(_run())


def test_doh_timeout_falls_back_to_system_resolver() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timeout")

    async def fallback(host: str) -> list[str]:
        return ["93.184.216.34"]

    resolver = _build_resolver(handler=handler, fallback=fallback)

    async def _run() -> None:
        assert await resolver.resolve("example.com") == ["93.184.216.34"]

    asyncio.run(_run())


def test_doh_status_error_falls_back() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="err")

    async def fallback(host: str) -> list[str]:
        return ["93.184.216.34"]

    resolver = _build_resolver(handler=handler, fallback=fallback)

    async def _run() -> None:
        assert await resolver.resolve("example.com") == ["93.184.216.34"]

    asyncio.run(_run())


def test_empty_answer_returns_empty_list() -> None:
    resolver = _build_resolver(
        handler=lambda _req: httpx.Response(200, json={"Status": 0, "Answer": []})
    )

    async def _run() -> None:
        assert await resolver.resolve("example.com") == []

    asyncio.run(_run())


def test_concurrent_same_host_single_doh_request() -> None:
    calls = {"n": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_answer(a=["93.184.216.34"]))

    resolver = _build_resolver(handler=handler)

    async def _run() -> None:
        results = await asyncio.gather(
            *(resolver.resolve("example.com") for _ in range(5))
        )
        assert calls["n"] == 2  # 并发共享一次解析：A + AAAA
        assert all(set(r) == {"93.184.216.34"} for r in results)

    asyncio.run(_run())


def test_resolver_plugs_into_ssrf_policy() -> None:
    resolver = _build_resolver(
        handler=lambda _req: httpx.Response(
            200, json=_answer(a=["93.184.216.34"])
        )
    )
    policy = UrlSecurityPolicy(
        allowed_urls={"https://example.com/a"},
        resolver=resolver.resolve,
    )

    async def _run() -> None:
        await policy.validate_network_target("https://example.com/a")

    asyncio.run(_run())


def test_cancelled_inflight_does_not_hang_waiters() -> None:
    """发起者被取消后，共享同一 in-flight 的等待者仍能拿到结果而非永久挂起。"""
    started = asyncio.Event()

    async def handler(_req: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()  # 模拟慢查询，永不返回

    resolver = _build_resolver(handler=handler)

    async def _run() -> None:
        leader = asyncio.create_task(resolver.resolve("example.com"))
        await started.wait()  # leader 已进入挂起查询
        waiter = asyncio.create_task(resolver.resolve("example.com"))
        await asyncio.sleep(0.05)  # waiter 进入 await shield(inflight)
        leader.cancel()
        try:
            await leader
        except asyncio.CancelledError:
            pass
        # waiter 不应悬挂；2s 兜底防止测试卡死
        result = await asyncio.wait_for(waiter, timeout=2)
        assert result == []

    asyncio.run(_run())
