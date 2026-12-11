"""骨架分类阶段的正文缓存与抓取。

本模块只负责 Stage B 的缓存读取/续期、URL 级隔离抓取和批量缓存写入；
任务认领、LLM 分类、fencing 与任务终态由 classification_execution 编排。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import httpx
from sqlalchemy.orm import Session

from app.core.timezone import to_store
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
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.services.source_analysis import (
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)

logger = logging.getLogger(__name__)

DEFAULT_FETCH_CONCURRENCY = 3
DEFAULT_FETCH_TIMEOUT_SECONDS = 20
DEFAULT_FETCH_MAX_BYTES = 2_000_000
DEFAULT_FETCH_MAX_CHARS = 20_000
# EveryInfra 分批落盘粒度：单批完成即写缓存，任务超时可保留已付费正文。
_EVERYINFRA_CACHE_BATCH_SIZE = 20

# 请求头与 UA 分流统一由 fetch_tool 维护；此处转发导出保持既有导入路径可用。
MOBILE_UA_HEADERS = _MOBILE_UA_HEADERS
MOBILE_UA_DOMAIN_SUFFIXES = _MOBILE_UA_DOMAIN_SUFFIXES
_DNS_RESOLVER = DohDnsResolver()

FetcherFactory = Callable[..., Any]

# Stage B 正文来源路由：按归一化信源域名分流，规则与站点数据结构强绑定。
ContentSourceRoute = Literal["crawler", "db_citation", "everyinfra_api"]
SOURCE_ROUTE_CRAWLER: ContentSourceRoute = "crawler"
SOURCE_ROUTE_DB_CITATION: ContentSourceRoute = "db_citation"
SOURCE_ROUTE_EVERYINFRA: ContentSourceRoute = "everyinfra_api"

CONTENT_SOURCE_ROUTES: dict[str, ContentSourceRoute] = {
    # 小红书：监测引用已落库 quoted_text，与正文一致，直接直供。
    "xiaohongshu.com": SOURCE_ROUTE_DB_CITATION,
    # 知乎/抖音：强反爬，走 EveryInfra Social API，失败不回退爬虫。
    "zhuanlan.zhihu.com": SOURCE_ROUTE_EVERYINFRA,
    "zhihu.com": SOURCE_ROUTE_EVERYINFRA,
    "iesdouyin.com": SOURCE_ROUTE_EVERYINFRA,
    "douyin.com": SOURCE_ROUTE_EVERYINFRA,
    "m.douyin.com": SOURCE_ROUTE_EVERYINFRA,
}


def resolve_content_source_route(domain: str) -> ContentSourceRoute:
    """归一化域名后返回正文获取路线；未登记域名默认爬虫。"""
    normalized = normalize_domain(domain)
    if not normalized:
        return SOURCE_ROUTE_CRAWLER
    return CONTENT_SOURCE_ROUTES.get(normalized, SOURCE_ROUTE_CRAWLER)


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


def _cache_fetched_outcomes(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    items: Sequence[CitedUrl],
    outcomes: Mapping[str, FetchOutcome],
    now: datetime,
) -> dict[str, PreparedContent]:
    """把成功正文批量 upsert 到 7 天缓存，返回 URL -> PreparedContent。

    三条路线（爬虫 / 数据库直供 / 外部 API）共用；按 ``url_hash`` 去重，
    防止异常重复输入触发 upsert 的重复校验。
    """
    items_by_url = {item.url: item for item in items}
    cache_items: list[skeleton_repo.ContentUpsert] = []
    written_hashes: set[str] = set()
    # url -> fetch_method：包含所有成功 URL（含同 hash 的重复 URL），
    # 去重只作用于写库行数，不丢结果的回填映射。
    success_by_url: dict[str, str] = {}
    for url, outcome in outcomes.items():
        if not (outcome.ok and outcome.text and outcome.text.strip()):
            continue
        cited = items_by_url.get(url)
        if cited is None:
            continue
        method = outcome.method or "trafilatura"
        success_by_url[url] = method
        normalized_hash = url_hash(cited.normalized_url)
        if normalized_hash in written_hashes:
            continue
        written_hashes.add(normalized_hash)
        cache_items.append(
            skeleton_repo.ContentUpsert(
                url_hash=normalized_hash,
                url=cited.url,
                normalized_url=cited.normalized_url,
                content=outcome.text,
                fetch_method=method,
            )
        )

    prepared_by_url: dict[str, PreparedContent] = {}
    if not cache_items:
        return prepared_by_url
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
        for url, method in success_by_url.items():
            cited = items_by_url[url]
            row = cached_rows[url_hash(cited.normalized_url)]
            prepared_by_url[url] = PreparedContent(
                content_id=int(row.id),
                content=str(outcomes[url].text),
                fetch_method=method,
            )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return prepared_by_url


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
    return FetchBatchResult(
        prepared_by_url=_cache_fetched_outcomes(
            session_factory,
            project_id=project_id,
            run_id=run_id,
            items=items,
            outcomes=outcomes,
            now=now,
        ),
        outcome_by_url=outcomes,
    )


def load_longest_quoted_texts(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    normalized_domain: str,
    window_start: datetime,
    window_end: datetime,
    normalized_urls: set[str],
) -> dict[str, str]:
    """只读短会话：复用 Stage A 引用口径，返回每个 URL 最长非空 quoted_text。

    会话在返回前关闭，调用方再进入写缓存事务。窗口先经 ``to_store`` 归一：
    与 Stage A 同口径，避免 naive UTC 被当项目本地时间而整体偏移。
    """
    domain = normalize_domain(normalized_domain)
    if not domain or not normalized_urls:
        return {}
    window_start = to_store(window_start)
    window_end = to_store(window_end)
    db = session_factory()
    try:
        _project, scope, _data_scope = resolve_source_url_observation_scope(
            db,
            project_id,
            run_id=None,
            run_ids=None,
            platform_codes=None,
            prompt_ids=None,
            start_at=window_start,
            end_at=window_end,
        )
        longest: dict[str, str] = {}
        for fact in iter_source_citation_url_facts(
            db,
            scope,
            requested_domains=[domain],
            include_evidence=True,
            contains_brand=False,
        ):
            if fact.normalized_url not in normalized_urls:
                continue
            text = (fact.quoted_text or "").strip()
            if not text:
                continue
            if len(text) > len(longest.get(fact.normalized_url, "")):
                longest[fact.normalized_url] = text
        return longest
    finally:
        db.close()


def fetch_and_cache_db_citation_contents(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    items: list[CitedUrl],
    normalized_domain: str,
    window_start: datetime | None,
    window_end: datetime | None,
    options: FetchOptions,
    now: datetime,
) -> FetchBatchResult:
    """小红书正文直供：取监测引用中最长非空 quoted_text 入缓存，不发网络请求。"""
    if window_start is None or window_end is None:
        outcomes = {
            item.url: FetchOutcome.failure(
                url=item.url, primary_error="window_missing"
            )
            for item in items
        }
    else:
        longest = load_longest_quoted_texts(
            session_factory,
            project_id=project_id,
            normalized_domain=normalized_domain,
            window_start=window_start,
            window_end=window_end,
            normalized_urls={item.normalized_url for item in items},
        )
        outcomes = {}
        for item in items:
            text = longest.get(item.normalized_url)
            if not text:
                outcomes[item.url] = FetchOutcome.failure(
                    url=item.url, primary_error="empty_content"
                )
                continue
            outcomes[item.url] = FetchOutcome.success(
                url=item.url,
                method=SOURCE_ROUTE_DB_CITATION,
                text=text[: options.max_chars],
            )
    return FetchBatchResult(
        prepared_by_url=_cache_fetched_outcomes(
            session_factory,
            project_id=project_id,
            run_id=run_id,
            items=items,
            outcomes=outcomes,
            now=now,
        ),
        outcome_by_url=outcomes,
    )


def fetch_and_cache_everyinfra_contents(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    items: list[CitedUrl],
    client: Any,
    options: FetchOptions,
    now: datetime,
) -> FetchBatchResult:
    """知乎/抖音正文：分批调用 EveryInfraClient，逐批入缓存。

    只向客户端透传正文截断上限 ``max_chars``；超时/并发/重试由客户端内置
    常量掌控，不被爬虫 FetchOptions 覆盖。按批落盘保证任务超时或进程中断时
    已付费获取的正文不会全部丢失，重试可直接命中 7 天缓存。
    """
    outcomes: dict[str, FetchOutcome] = {}
    prepared_by_url: dict[str, PreparedContent] = {}
    for offset in range(0, len(items), _EVERYINFRA_CACHE_BATCH_SIZE):
        batch = items[offset : offset + _EVERYINFRA_CACHE_BATCH_SIZE]
        batch_outcomes = run_on_process_loop(
            client.fetch_batch(
                [item.url for item in batch], max_chars=options.max_chars
            )
        )
        outcomes.update(batch_outcomes)
        prepared_by_url.update(
            _cache_fetched_outcomes(
                session_factory,
                project_id=project_id,
                run_id=run_id,
                items=batch,
                outcomes=batch_outcomes,
                now=now,
            )
        )
    return FetchBatchResult(
        prepared_by_url=prepared_by_url,
        outcome_by_url=outcomes,
    )


__all__ = [
    "CONTENT_SOURCE_ROUTES",
    "DEFAULT_FETCH_CONCURRENCY",
    "DEFAULT_FETCH_MAX_BYTES",
    "DEFAULT_FETCH_MAX_CHARS",
    "DEFAULT_FETCH_TIMEOUT_SECONDS",
    "MOBILE_UA_DOMAIN_SUFFIXES",
    "MOBILE_UA_HEADERS",
    "SOURCE_ROUTE_CRAWLER",
    "SOURCE_ROUTE_DB_CITATION",
    "SOURCE_ROUTE_EVERYINFRA",
    "FetchBatchResult",
    "FetchContentsResult",
    "FetchOptions",
    "FetcherFactory",
    "PreparedContent",
    "fetch_and_cache_contents",
    "fetch_and_cache_db_citation_contents",
    "fetch_and_cache_everyinfra_contents",
    "fetch_contents",
    "load_longest_quoted_texts",
    "lookup_fresh_contents",
    "lookup_reuse",
    "resolve_content_source_route",
    "select_fetch_headers",
    "touch_contents",
    "url_hash",
]
