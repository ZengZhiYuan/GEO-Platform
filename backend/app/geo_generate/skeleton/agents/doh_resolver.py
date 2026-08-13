"""DoH DNS 解析器：缓存、in-flight 去重与系统 DNS 回退。

通过 AliDNS DoH（HTTPS 直连 223.5.5.5）解析 A + AAAA 记录，解析结果不经
本机系统 DNS，因此不受代理 fake-ip 劫持影响；DoH 失败时回退系统
``getaddrinfo`` 保证可用性，结果最终仍由 ``UrlSecurityPolicy`` 做 SSRF 校验。
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx

DOH_ENDPOINT = "https://223.5.5.5/resolve"
_DEFAULT_TTL_SECONDS = 300
_DEFAULT_TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)

SystemResolver = Callable[[str], Awaitable[Sequence[str]]]


async def _system_resolver(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list({info[4][0] for info in infos})


class DohDnsResolver:
    """AliDNS DoH 解析：A + AAAA、TTL 缓存、并发去重、系统 DNS 回退。"""

    def __init__(
        self,
        *,
        endpoint: str = DOH_ENDPOINT,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        ttl_seconds: int = _DEFAULT_TTL_SECONDS,
        transport: Any | None = None,
        fallback: SystemResolver | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._timeout = timeout_seconds
        self._ttl_seconds = ttl_seconds
        self._transport = transport
        self._fallback = fallback or _system_resolver
        self._cache: dict[str, tuple[float, tuple[str, ...]]] = {}
        self._inflight: dict[str, asyncio.Future[list[str]]] = {}

    async def resolve(self, host: str) -> list[str]:
        """返回 host 的 IP 列表；缓存命中直接返回，并发请求共享同一次查询。"""
        now = time.monotonic()
        cached = self._cache.get(host)
        if cached is not None and cached[0] > now:
            return list(cached[1])

        future = self._inflight.get(host)
        if future is not None:
            return await asyncio.shield(future)
        future = asyncio.get_running_loop().create_future()
        self._inflight[host] = future
        try:
            try:
                ips = await self._lookup(host)
            except BaseException as exc:  # noqa: BLE001 — 含 CancelledError，避免 in-flight 悬挂
                logger.warning("DNS 解析失败 host=%s error=%s", host, exc)
                ips = []
            self._cache[host] = (now + self._ttl_seconds, tuple(ips))
            future.set_result(list(ips))
            return list(ips)
        finally:
            self._inflight.pop(host, None)

    async def _lookup(self, host: str) -> list[str]:
        try:
            # DoH 权威结果（含空：无 A/AAAA 记录）直接采用，不回退系统 DNS——
            # 回退会再次引入代理 fake-ip 等本机 DNS 污染。
            return await self._query_doh(host)
        except httpx.HTTPError:
            return await self._fallback(host)

    async def _query_doh(self, host: str) -> list[str]:
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(self._timeout),
        ) as client:
            result: list[str] = []
            for rtype, type_no in (("A", 1), ("AAAA", 28)):
                response = await client.get(
                    self._endpoint,
                    params={"name": host, "type": rtype},
                )
                response.raise_for_status()
                for item in response.json().get("Answer", []):
                    if item.get("type") == type_no:
                        result.append(item["data"])
            return result


__all__ = ["DOH_ENDPOINT", "DohDnsResolver"]
