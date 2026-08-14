"""两级抓取：httpx 正文抽取（extract_article_body）、Playwright 回退与抓取台账。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx
import trafilatura

from app.geo_generate.agents.fetch_security import FetchSecurityError, UrlSecurityPolicy
from app.geo_generate.agents.playwright_runtime import (
    PlaywrightFetchError,
    PlaywrightRuntime,
)
from app.geo_generate.services.skeleton_body_extract import extract_article_body

logger = logging.getLogger(__name__)

FetchOnce = Callable[[str], Awaitable["FetchOutcome"]]
Extractor = Callable[[str], str | None]

_DEFAULT_MAX_BYTES = 2_000_000
_DEFAULT_MAX_CHARS = 8000
_MAX_REDIRECTS = 5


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
        )

    @classmethod
    def failure(
        cls,
        *,
        url: str,
        primary_error: str | None = None,
        fallback_error: str | None = None,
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


def extract_with_trafilatura(html: str) -> str | None:
    """Trafilatura 单源抽取。

    兼容保留：skeleton_pipeline 仍将其作为 ``TieredUrlFetcher(extractor=...)``
    显式传入；``fetch_once`` 已统一改走 ``extract_article_body``，该参数与函数
    在 Task 10 接线清理 pipeline 传参后移除。
    """
    text = trafilatura.extract(html)
    if text is None:
        return None
    cleaned = text.strip()
    return cleaned or None


def _is_html_content_type(value: str) -> bool:
    mime = value.split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


class TieredUrlFetcher:
    """httpx 主路径 + ``extract_article_body``；正文为 None 时 Playwright 渲染回退。"""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        extractor: Extractor | None = None,
        playwright_runtime: PlaywrightRuntime | Any,
        security_policy: UrlSecurityPolicy,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        max_chars: int = _DEFAULT_MAX_CHARS,
    ) -> None:
        self._http = http_client
        # 兼容保留：skeleton_pipeline 仍显式传入 extract_with_trafilatura；
        # fetch_once 统一走 extract_article_body，Task 10 接线时清理该参数。
        self._extractor = extractor
        self.playwright = playwright_runtime
        self._playwright = playwright_runtime
        self._security = security_policy
        self._max_bytes = max_bytes
        self._max_chars = max_chars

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
        """
        await self._security.validate_allowed_url(url)
        primary_html, primary_error = await self._fetch_raw_html(url)
        if primary_html is not None:
            text = await asyncio.to_thread(
                extract_article_body,
                primary_html,
                quoted_texts=tuple(quoted_texts),
            )
            if text:
                return FetchOutcome.success(
                    url=url,
                    method="trafilatura",
                    text=text[: self._max_chars],
                )
            primary_error = "extract_failed"

        fallback_error: str | None = None
        try:
            rendered = await self._playwright.render_html(url)
            text = await asyncio.to_thread(
                extract_article_body,
                rendered.html,
                quoted_texts=tuple(quoted_texts),
            )
            if text:
                return FetchOutcome.success(
                    url=url,
                    method="playwright",
                    title=rendered.title,
                    text=text[: self._max_chars],
                    primary_error=primary_error,
                )
            fallback_error = "playwright_extract_failed"
        except (FetchSecurityError, PlaywrightFetchError) as exc:
            fallback_error = exc.code
        return FetchOutcome.failure(
            url=url,
            primary_error=primary_error,
            fallback_error=fallback_error,
        )
