"""骨架分类阶段的正文缓存与抓取。

本模块只负责 Stage B 的缓存读取/续期、URL 级隔离抓取和批量缓存写入；
任务认领、LLM 分类、fencing 与任务终态由 classification_execution 编排。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.geo_generate.clients.doh_resolver import DohDnsResolver
from app.geo_generate.clients.fetch_security import UrlSecurityPolicy
from app.geo_generate.clients.fetch_tool import (
    DESKTOP_FETCH_HEADERS as _DESKTOP_FETCH_HEADERS,
)
from app.geo_generate.clients.fetch_tool import (
    DEFAULT_MOBILE_UA_DOMAIN_SUFFIXES as _MOBILE_UA_DOMAIN_SUFFIXES,
)
from app.geo_generate.clients.fetch_tool import (
    MOBILE_FETCH_HEADERS as _MOBILE_UA_HEADERS,
)
from app.geo_generate.clients.fetch_tool import (
    FetchOutcome,
    TieredUrlFetcher,
    select_fetch_headers,
)
from app.geo_generate.clients.chromium_process_runtime import run_on_process_loop
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.skeleton.citations import CitedUrl

logger = logging.getLogger(__name__)

DEFAULT_FETCH_CONCURRENCY = 3
DEFAULT_FETCH_TIMEOUT_SECONDS = 20
DEFAULT_FETCH_MAX_BYTES = 2_000_000
DEFAULT_FETCH_MAX_CHARS = 20_000

# 请求头与 UA 分流统一由 fetch_tool 维护；此处转发导出保持既有导入路径可用。
MOBILE_UA_HEADERS = _MOBILE_UA_HEADERS
MOBILE_UA_DOMAIN_SUFFIXES = _MOBILE_UA_DOMAIN_SUFFIXES
_DNS_RESOLVER = DohDnsResolver()

FetcherFactory = Callable[..., Any]


@dataclass(frozen=True, slots=True)
class FetchOptions:
    timeout_seconds: float
    max_bytes: int
    max_chars: int
    concurrency: int


@dataclass(frozen=True, slots=True)
class PreparedContent:
    content_id: int
    content: str
    fetch_method: str


@dataclass(frozen=True, slots=True)
class FetchBatchResult:
    prepared_by_url: dict[str, PreparedContent]
    outcome_by_url: dict[str, FetchOutcome]


@dataclass(frozen=True, slots=True)
class FetchContentsResult:
    """只读抓取结果；用于探查脚本等不应写正文缓存的调用方。"""

    content_by_url: dict[str, str]
    outcome_by_url: dict[str, FetchOutcome]


def url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def lookup_reuse(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    url_hashes: Sequence[str],
    prompt_version: int,
) -> dict[str, skeleton_repo.ClassificationReuseHit]:
    db = session_factory()
    try:
        return skeleton_repo.lookup_latest_successful_classifications(
            db,
            project_id=project_id,
            url_hashes=url_hashes,
            prompt_version=prompt_version,
            exclude_run_id=run_id,
        )
    finally:
        db.close()


def lookup_fresh_contents(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    url_hashes: Sequence[str],
    ttl_days: int,
    now: datetime,
) -> dict[str, skeleton_repo.ContentCacheHit]:
    db = session_factory()
    try:
        return skeleton_repo.lookup_fresh_contents(
            db,
            project_id=project_id,
            url_hashes=url_hashes,
            ttl_days=ttl_days,
            now=now,
        )
    finally:
        db.close()


def touch_contents(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    url_hashes: set[str],
    run_id: int,
    now: datetime,
) -> None:
    if not url_hashes:
        return
    db = session_factory()
    try:
        skeleton_repo.touch_content(
            db,
            project_id=project_id,
            url_hashes=url_hashes,
            run_id=run_id,
            now=now,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def _default_dns_resolver(host: str) -> list[str]:
    return await _DNS_RESOLVER.resolve(host)


def _build_http_client(
    timeout: httpx.Timeout, *, headers: dict[str, str] | None = None
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=timeout,
        headers=headers if headers is not None else dict(_DESKTOP_FETCH_HEADERS),
    )


async def _fetch_pending_bodies(
    *,
    fetcher: Any,
    items: list[CitedUrl],
    concurrency: int,
) -> dict[str, FetchOutcome]:
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def _fetch_one(item: CitedUrl) -> tuple[str, FetchOutcome]:
        async with semaphore:
            try:
                outcome = await fetcher.fetch_once(
                    item.url, quoted_texts=tuple(item.quoted_texts)
                )
            except Exception as exc:
                # 单页异常只降级当前 URL，不能放大为整个信源分类失败。
                code = getattr(exc, "code", None)
                error_code = code if isinstance(code, str) and code else "fetch_failed"
                logger.warning(
                    "[骨架分析] 单 URL 抓取异常已隔离 url=%s code=%s exc_type=%s",
                    item.url,
                    error_code,
                    type(exc).__name__,
                )
                outcome = FetchOutcome.failure(
                    url=item.url,
                    primary_error=error_code,
                )
            return item.url, outcome

    fetched = await asyncio.gather(*(_fetch_one(item) for item in items))
    return dict(fetched)


async def _fetch_async(
    *,
    items: list[CitedUrl],
    fetcher_factory: FetcherFactory | None,
    runtime: Any,
    options: FetchOptions,
) -> dict[str, FetchOutcome]:
    timeout = httpx.Timeout(options.timeout_seconds)
    # 按 UA 分流分组：移动端域名与默认桌面域名各自建 client，避免串 UA。
    groups: dict[tuple[str, ...], list[CitedUrl]] = {}
    for item in items:
        headers = select_fetch_headers(item.url)
        key = tuple(sorted(headers.items()))
        groups.setdefault(key, []).append(item)

    outcomes: dict[str, FetchOutcome] = {}
    for group_items in groups.values():
        headers = select_fetch_headers(group_items[0].url)
        outcomes.update(
            await _fetch_group_async(
                items=group_items,
                fetcher_factory=fetcher_factory,
                runtime=runtime,
                options=options,
                timeout=timeout,
                headers=headers,
            )
        )
    return outcomes


async def _fetch_group_async(
    *,
    items: list[CitedUrl],
    fetcher_factory: FetcherFactory | None,
    runtime: Any,
    options: FetchOptions,
    timeout: httpx.Timeout,
    headers: dict[str, str],
) -> dict[str, FetchOutcome]:
    allowed = {item.url for item in items}
    policy = UrlSecurityPolicy(allowed, _default_dns_resolver)
    async with _build_http_client(timeout, headers=headers) as http_client:
        if fetcher_factory is not None:
            fetcher = fetcher_factory(
                runtime=runtime,
                security_policy=policy,
                http_client=http_client,
                allowed_urls=allowed,
            )
        else:
            fetcher = TieredUrlFetcher(
                http_client=http_client,
                playwright_runtime=runtime,
                security_policy=policy,
                max_bytes=options.max_bytes,
                max_chars=options.max_chars,
            )
        return await _fetch_pending_bodies(
            fetcher=fetcher,
            items=items,
            concurrency=options.concurrency,
        )


def fetch_contents(
    *,
    items: list[CitedUrl],
    fetcher_factory: FetcherFactory | None,
    runtime: Any,
    options: FetchOptions,
) -> FetchContentsResult:
    """复用 Stage B 抓取链路并返回正文，不创建或更新任何缓存记录。"""
    outcomes = run_on_process_loop(
        _fetch_async(
            items=items,
            fetcher_factory=fetcher_factory,
            runtime=runtime,
            options=options,
        )
    )
    content_by_url = {
        url: str(outcome.text)
        for url, outcome in outcomes.items()
        if outcome.ok and outcome.text and outcome.text.strip()
    }
    return FetchContentsResult(
        content_by_url=content_by_url,
        outcome_by_url=outcomes,
    )


def fetch_and_cache_contents(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    items: list[CitedUrl],
    fetcher_factory: FetcherFactory | None,
    runtime: Any,
    options: FetchOptions,
    now: datetime,
) -> FetchBatchResult:
    """并发抓取并在一个短事务中批量写缓存。"""
    outcomes = run_on_process_loop(
        _fetch_async(
            items=items,
            fetcher_factory=fetcher_factory,
            runtime=runtime,
            options=options,
        )
    )
    items_by_url = {item.url: item for item in items}
    cache_items: list[skeleton_repo.ContentUpsert] = []
    successful_outcomes: dict[str, FetchOutcome] = {}
    for url, outcome in outcomes.items():
        if not (outcome.ok and outcome.text and outcome.text.strip()):
            continue
        cited = items_by_url[url]
        method = outcome.method or "trafilatura"
        cache_items.append(
            skeleton_repo.ContentUpsert(
                url_hash=url_hash(cited.normalized_url),
                url=cited.url,
                normalized_url=cited.normalized_url,
                content=outcome.text,
                fetch_method=method,
            )
        )
        successful_outcomes[url] = outcome

    prepared_by_url: dict[str, PreparedContent] = {}
    if cache_items:
        db = session_factory()
        try:
            cached_rows = skeleton_repo.upsert_contents(
                db,
                project_id=project_id,
                items=cache_items,
                run_id=run_id,
                now=now,
            )
            db.commit()
            for url, outcome in successful_outcomes.items():
                cited = items_by_url[url]
                row = cached_rows[url_hash(cited.normalized_url)]
                prepared_by_url[url] = PreparedContent(
                    content_id=int(row.id),
                    content=str(outcome.text),
                    fetch_method=outcome.method or "trafilatura",
                )
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    return FetchBatchResult(
        prepared_by_url=prepared_by_url,
        outcome_by_url=outcomes,
    )


__all__ = [
    "DEFAULT_FETCH_CONCURRENCY",
    "DEFAULT_FETCH_MAX_BYTES",
    "DEFAULT_FETCH_MAX_CHARS",
    "DEFAULT_FETCH_TIMEOUT_SECONDS",
    "FetcherFactory",
    "FetchBatchResult",
    "FetchContentsResult",
    "FetchOptions",
    "MOBILE_UA_DOMAIN_SUFFIXES",
    "MOBILE_UA_HEADERS",
    "PreparedContent",
    "fetch_and_cache_contents",
    "fetch_contents",
    "lookup_fresh_contents",
    "lookup_reuse",
    "select_fetch_headers",
    "touch_contents",
    "url_hash",
]
