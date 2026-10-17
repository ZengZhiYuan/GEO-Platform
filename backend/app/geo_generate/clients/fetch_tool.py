"""两级抓取：httpx 正文抽取（extract_article_body）、Playwright 回退与抓取台账。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit, urljoin

import httpx

from app.geo_generate.clients.fetch_security import (
    FetchSecurityError,
    UrlSecurityPolicy,
)
from app.geo_generate.clients.playwright_runtime import (
    PlaywrightFetchError,
    PlaywrightRuntime,
)
from app.geo_generate.clients.body_extract import (
    count_quoted_hits,
    extract_article_body,
    inspect_article_body_extraction,
)

logger = logging.getLogger(__name__)

FetchOnce = Callable[[str], Awaitable["FetchOutcome"]]

_DEFAULT_MAX_BYTES = 2_000_000
_DEFAULT_MAX_CHARS = 20_000
_MAX_REDIRECTS = 5

DESKTOP_FETCH_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
MOBILE_FETCH_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
# 移动端站点（如 m.ctrip.com）对桌面 UA 返回验证页；实测移动 UA 可直取正文。
# m.toutiao.com 对桌面 UA 302 跳 PC 端 JS 空壳，移动 UA 直取 SSR 全文。
DEFAULT_MOBILE_UA_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "ctrip.com",
    "trip.com",
    "toutiao.com",
)

# 不可分析 URL 排除规则：(域名精确匹配, 路径包含子串)。命中即失败
# （错误码 url_excluded），不发起任何请求（含 Playwright 渲染）——
# 这类页面（POI 详情、榜单页）无法产出可分析正文，骨架链路不消费。
EXCLUDED_URL_RULES: tuple[tuple[str, str], ...] = (
    ("tw.trip.com", "/poi-"),
    ("hk.trip.com", "/poi-"),
    ("m.ctrip.com", "/xranking/cranking"),
)


def is_excluded_url(url: str) -> bool:
    """URL 是否命中不可分析排除规则（域名精确匹配 + 路径子串包含）。"""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").rstrip(".").casefold()
    path = parsed.path.casefold()
    for domain, marker in EXCLUDED_URL_RULES:
        if host == domain and marker in path:
            return True
    return False


def select_fetch_headers(
    url: str,
    *,
    mobile_domain_suffixes: tuple[str, ...] = DEFAULT_MOBILE_UA_DOMAIN_SUFFIXES,
) -> dict[str, str]:
    """按 URL 域名后缀选择请求头：移动端站点用移动 UA，其余用默认桌面 UA。"""
    host = urlsplit(url).hostname or ""
    host = host.rstrip(".").lower()
    for suffix in mobile_domain_suffixes:
        normalized = suffix.lower().rstrip(".")
        if not normalized:
            continue
        if host == normalized or host.endswith(f".{normalized}"):
            return dict(MOBILE_FETCH_HEADERS)
    return dict(DESKTOP_FETCH_HEADERS)


def select_user_agent(
    url: str,
    *,
    mobile_domain_suffixes: tuple[str, ...] = DEFAULT_MOBILE_UA_DOMAIN_SUFFIXES,
) -> str | None:
    """按 URL 返回 Playwright 渲染应使用的 UA；默认桌面域名返回 None 保持浏览器默认。"""
    headers = select_fetch_headers(url, mobile_domain_suffixes=mobile_domain_suffixes)
    if headers is DESKTOP_FETCH_HEADERS or headers == DESKTOP_FETCH_HEADERS:
        return None
    return headers["User-Agent"]


@dataclass(frozen=True, slots=True)
class FetchOutcome:
    url: str
    attempted: bool
    ok: bool
    method: str | None
    title: str | None
    text: str | None
    primary_error: str | None
    fallback_error: str | None
    diagnostics: dict[str, Any] | None = None

    @classmethod
    def success(
        cls,
        *,
        url: str,
        method: str,
        text: str,
        title: str | None = None,
        primary_error: str | None = None,
        fallback_error: str | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> FetchOutcome:
        return cls(
            url=url,
            attempted=True,
            ok=True,
            method=method,
            title=title,
            text=text,
            primary_error=primary_error,
            fallback_error=fallback_error,
            diagnostics=diagnostics,
        )

    @classmethod
    def failure(
        cls,
        *,
        url: str,
        primary_error: str | None = None,
        fallback_error: str | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> FetchOutcome:
        return cls(
            url=url,
            attempted=True,
            ok=False,
            method=None,
            title=None,
            text=None,
            primary_error=primary_error,
            fallback_error=fallback_error,
            diagnostics=diagnostics,
        )


@dataclass(frozen=True, slots=True)
class FetchLedgerSummary:
    total: int
    attempted: int
    succeeded: int
    skipped: int


class FetchLedger:
    """组合内 URL 抓取台账：精确白名单 + single-flight。"""

    def __init__(self, allowed_urls: Iterable[str]) -> None:
        self._allowed_urls = set(allowed_urls)
        self._tasks: dict[str, asyncio.Task[FetchOutcome]] = {}

    def ensure_allowed(self, url: str) -> None:
        if url not in self._allowed_urls:
            raise FetchSecurityError("not_allowed")

    async def get_or_fetch(self, url: str, fetch_once: FetchOnce) -> FetchOutcome:
        self.ensure_allowed(url)
        task = self._tasks.get(url)
        if task is None:
            # 首个合法调用立即建 task 并计入 attempted；无 await 间隙，并发共享同一 task。
            task = asyncio.create_task(self._run_fetch(url, fetch_once))
            self._tasks[url] = task
        return await task

    async def _run_fetch(self, url: str, fetch_once: FetchOnce) -> FetchOutcome:
        try:
            return await fetch_once(url)
        except FetchSecurityError as exc:
            return FetchOutcome.failure(url=url, primary_error=exc.code)
        except Exception as exc:  # noqa: BLE001 — 受控失败入台账，不向外抛堆栈
            code = getattr(exc, "code", None)
            if isinstance(code, str) and code:
                return FetchOutcome.failure(url=url, primary_error=code)
            return FetchOutcome.failure(url=url, primary_error="fetch_failed")

    def summary(self) -> FetchLedgerSummary:
        completed = [task.result() for task in self._tasks.values() if task.done()]
        succeeded = sum(1 for item in completed if item.ok)
        attempted = len(self._tasks)
        skipped = attempted - succeeded
        return FetchLedgerSummary(
            total=len(self._allowed_urls),
            attempted=attempted,
            succeeded=succeeded,
            skipped=skipped,
        )

    def missing_urls(self) -> list[str]:
        return sorted(self._allowed_urls - self._tasks.keys())

    def outcomes(self) -> list[FetchOutcome]:
        items: list[FetchOutcome] = []
        for url in sorted(self._tasks):
            task = self._tasks[url]
            if task.done():
                items.append(task.result())
        return items


def _is_html_content_type(value: str) -> bool:
    mime = value.split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


class TieredUrlFetcher:
    """httpx 主路径 + ``extract_article_body``；正文为 None 时 Playwright 渲染回退。"""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        playwright_runtime: PlaywrightRuntime | Any,
        security_policy: UrlSecurityPolicy,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        max_chars: int = _DEFAULT_MAX_CHARS,
        include_diagnostics: bool = False,
        force_playwright: bool = False,
        mobile_ua_domain_suffixes: tuple[str, ...] | None = None,
    ) -> None:
        self._http = http_client
        self.playwright = playwright_runtime
        self._playwright = playwright_runtime
        self._security = security_policy
        self._max_bytes = max_bytes
        self._max_chars = max_chars
        self._include_diagnostics = include_diagnostics
        self._force_playwright = force_playwright
        # None 表示未配置分流：保持既有行为（桌面 UA、渲染不注入自定义 UA）。
        self._mobile_ua_domain_suffixes = (
            DEFAULT_MOBILE_UA_DOMAIN_SUFFIXES
            if mobile_ua_domain_suffixes is None
            else tuple(mobile_ua_domain_suffixes)
        )

    async def _fetch_raw_html(self, url: str) -> tuple[str | None, str | None]:
        current = url
        for hop in range(_MAX_REDIRECTS + 1):
            try:
                await self._security.validate_network_target(current)
            except FetchSecurityError as exc:
                return None, exc.code

            try:
                async with self._http.stream(
                    "GET",
                    current,
                    follow_redirects=False,
                ) as response:
                    if response.is_redirect:
                        if hop >= _MAX_REDIRECTS:
                            return None, "too_many_redirects"
                        location = response.headers.get("location")
                        if not location:
                            return None, "redirect_missing_location"
                        current = urljoin(current, location)
                        continue

                    if not 200 <= response.status_code < 300:
                        return None, "http_error"

                    content_type = response.headers.get("content-type", "")
                    if not _is_html_content_type(content_type):
                        return None, "non_html"

                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > self._max_bytes:
                            return None, "response_too_large"
                        chunks.append(chunk)
                    return b"".join(chunks).decode("utf-8", errors="replace"), None
            except httpx.TimeoutException:
                return None, "timeout"
            except httpx.HTTPError:
                return None, "http_error"

        return None, "too_many_redirects"

    def _inspect_body(
        self,
        html: str,
        *,
        quoted_texts: Sequence[str],
    ) -> tuple[str | None, dict[str, Any] | None]:
        """抽取正文；诊断开启时同时返回候选评分。"""
        if not self._include_diagnostics:
            return extract_article_body(html, quoted_texts=quoted_texts), None

        diagnostic = inspect_article_body_extraction(
            html,
            quoted_texts=quoted_texts,
        )
        return diagnostic.selected_text, {
            "html_chars": len(html),
            "selected_index": diagnostic.selected_index,
            "selected_kind": diagnostic.selected_kind,
            "candidate_count": len(diagnostic.candidates),
            "candidates": [asdict(item) for item in diagnostic.candidates],
        }

    async def fetch_once(
        self,
        url: str,
        *,
        quoted_texts: Sequence[str] = (),
    ) -> FetchOutcome:
        """抓取单个 URL：httpx 正文抽取优先，失败/空正文才走 Playwright 回退。

        ``quoted_texts`` 为平台实际引用句子列表，透传给 ``extract_article_body``
        作为候选评分加权（命中 +12）。正文抽取是同步纯函数，经
        ``asyncio.to_thread`` 执行避免阻塞事件循环。

        引文闸门：抽取出的正文必须至少命中一条引用片段（空 quoted_texts
        亦视为未命中），否则判失败（``quoted_not_matched``）且不进入
        Playwright 回退——无引文佐证的正文不采信，避免为注定失败的页面
        白跑渲染。
        排除规则：命中 ``EXCLUDED_URL_RULES``（如 POI 详情 / 榜单页）的
        URL 直接失败（``url_excluded``），不发任何请求。
        """
        await self._security.validate_allowed_url(url)
        if is_excluded_url(url):
            return FetchOutcome.failure(url=url, primary_error="url_excluded")
        primary_html, primary_error = await self._fetch_raw_html(url)
        diagnostics: dict[str, Any] | None = {} if self._include_diagnostics else None
        if primary_html is not None:
            text = await asyncio.to_thread(
                self._inspect_body,
                primary_html,
                quoted_texts=tuple(quoted_texts),
            )
            primary_text, primary_diagnostic = text
            if diagnostics is not None:
                diagnostics["primary"] = primary_diagnostic
            if primary_text:
                if count_quoted_hits(primary_text, quoted_texts=quoted_texts) <= 0:
                    return FetchOutcome.failure(
                        url=url,
                        primary_error="quoted_not_matched",
                        diagnostics=diagnostics,
                    )
                if not self._force_playwright:
                    return FetchOutcome.success(
                        url=url,
                        method="trafilatura",
                        text=primary_text[: self._max_chars],
                        diagnostics=diagnostics,
                    )
            primary_error = "forced_playwright" if primary_text else "extract_failed"

        fallback_error: str | None = None
        try:
            rendered = await self._playwright.render_html(
                url,
                security_policy=self._security,
                user_agent=select_user_agent(
                    url, mobile_domain_suffixes=self._mobile_ua_domain_suffixes
                ),
            )
            text = await asyncio.to_thread(
                self._inspect_body,
                rendered.html,
                quoted_texts=tuple(quoted_texts),
            )
            fallback_text, fallback_diagnostic = text
            if diagnostics is not None:
                diagnostics["playwright"] = fallback_diagnostic
            if fallback_text:
                if count_quoted_hits(fallback_text, quoted_texts=quoted_texts) <= 0:
                    return FetchOutcome.failure(
                        url=url,
                        primary_error=primary_error,
                        fallback_error="quoted_not_matched",
                        diagnostics=diagnostics,
                    )
                return FetchOutcome.success(
                    url=url,
                    method="playwright",
                    title=rendered.title,
                    text=fallback_text[: self._max_chars],
                    primary_error=primary_error,
                    diagnostics=diagnostics,
                )
            fallback_error = "playwright_extract_failed"
        except (FetchSecurityError, PlaywrightFetchError) as exc:
            fallback_error = exc.code
        return FetchOutcome.failure(
            url=url,
            primary_error=primary_error,
            fallback_error=fallback_error,
            diagnostics=diagnostics,
        )
