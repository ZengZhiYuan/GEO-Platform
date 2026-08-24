"""URL 白名单与 SSRF 网络目标校验。

httpx 客户端不得自动跟随重定向（follow_redirects=False）；每个 Location
必须重新调用 UrlSecurityPolicy.validate_network_target。实际 httpx 抓取
客户端由 Task 7 装配，本模块只提供可复用的安全策略。
"""

from __future__ import annotations

import ipaddress
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

Resolver = Callable[[str], Awaitable[Sequence[str]]]

_BLOCKED = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


class FetchSecurityError(Exception):
    """抓取安全策略拒绝。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _is_public_address(value: str) -> bool:
    """公网单播目标：排除 _BLOCKED、非 global、组播与保留地址。

    SPEC D15 要求禁止回环/私网/链路本地/保留/元数据地址；Python 的
    ``is_global`` 对部分组播地址仍返回 True，故额外拒绝 multicast / reserved。
    """
    address = ipaddress.ip_address(value)
    if any(address in network for network in _BLOCKED):
        return False
    if not address.is_global:
        return False
    if address.is_multicast or address.is_reserved:
        return False
    return True


class UrlSecurityPolicy:
    """组合白名单 + 协议/DNS/IP 校验。"""

    def __init__(self, allowed_urls: set[str], resolver: Resolver) -> None:
        self._allowed_urls = set(allowed_urls)
        self._resolver = resolver

    async def validate_allowed_url(self, url: str) -> None:
        if url not in self._allowed_urls:
            raise FetchSecurityError("not_allowed")

    async def validate_network_target(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"}:
            raise FetchSecurityError("invalid_scheme")
        if parts.username is not None or parts.password is not None:
            raise FetchSecurityError("userinfo_forbidden")
        host = parts.hostname
        if not host:
            raise FetchSecurityError("missing_host")

        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None

        if literal is not None:
            addresses = [str(literal)]
        else:
            addresses = list(await self._resolver(host))
            if not addresses:
                raise FetchSecurityError("dns_empty")

        for address in addresses:
            if not _is_public_address(address):
                raise FetchSecurityError("ssrf_blocked")
