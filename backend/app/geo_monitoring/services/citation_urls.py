"""作品引用 URL 的版本化规范化与匹配键。"""

from __future__ import annotations

import hashlib
import ipaddress
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit, urlunsplit


CITATION_URL_MATCH_VERSION = 1
MAX_CITATION_URL_LENGTH = 2048
LEGACY_CITATION_URL_INDEX_PREFIX_CHARS = 256


@dataclass(frozen=True, slots=True)
class CitationUrlMatchKey:
    version: int
    normalized_url: str
    sha256: str


def _normalized_host(hostname: str) -> str | None:
    host = hostname.rstrip(".").lower()
    if not host:
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            return host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    if address.version == 6:
        return f"[{address.compressed}]"
    return address.compressed


def normalize_citation_domain(value: str | None) -> str | None:
    """把已保存的域名/主机规范为小写、去尾点、IDNA ASCII 形式。

    接受纯域名或带端口的主机名；不是合法主机时返回 ``None``。
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or "\x00" in candidate or "/" in candidate:
        return None
    try:
        parsed = urlsplit("//" + candidate)
    except ValueError:
        return None
    if parsed.hostname is None:
        return None
    return _normalized_host(parsed.hostname)


def normalize_citation_match_url(raw_url: str | None) -> str | None:
    """按 V1 规则规范化作品/引用 URL；非法输入返回 ``None``。"""
    if not isinstance(raw_url, str):
        return None
    value = raw_url.strip()
    if not value or len(value) > MAX_CITATION_URL_LENGTH or "\x00" in value:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = _normalized_host(parsed.hostname)
    if host is None:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    if (
        port is None
        or (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        netloc = host
    else:
        netloc = f"{host}:{port}"
    normalized = urlunsplit(
        SplitResult(
            scheme=scheme,
            netloc=netloc,
            path=parsed.path or "/",
            query=parsed.query,
            fragment="",
        )
    )
    if len(normalized) > MAX_CITATION_URL_LENGTH:
        return None
    return normalized


def build_citation_url_match_key(
    raw_url: str | None,
) -> CitationUrlMatchKey | None:
    normalized = normalize_citation_match_url(raw_url)
    if normalized is None:
        return None
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return CitationUrlMatchKey(
        version=CITATION_URL_MATCH_VERSION,
        normalized_url=normalized,
        sha256=digest,
    )
