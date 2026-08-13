"""两级抓取工具：Trafilatura 主路径、Playwright 回退与抓取台账。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from langchain_core.tools import tool

from app.geo_generate.skeleton.agents.fetch_security import (
    FetchSecurityError,
    UrlSecurityPolicy,
)
from app.geo_generate.skeleton.agents.playwright_runtime import (
    PlaywrightFetchError,
    PlaywrightRuntime,
)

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

    def to_tool_json(self) -> str:
        payload: dict[str, Any] = {
            "url": self.url,
            "attempted": self.attempted,
            "ok": self.ok,
            "method": self.method,
            "title": self.title,
            "text": self.text,
            "primary_error": self.primary_error,
            "fallback_error": self.fallback_error,
        }
        return json.dumps(payload, ensure_ascii=False)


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
    """默认正文抽取；供 asyncio.to_thread 调用。"""
    text = trafilatura.extract(html)
    if text is None:
        return None
    cleaned = text.strip()
    return cleaned or None


def _is_html_content_type(value: str) -> bool:
    mime = value.split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


class TieredUrlFetcher:
    """httpx HTML + Trafilatura；失败后 Playwright page.content() + Trafilatura。"""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        extractor: Extractor,
        playwright_runtime: PlaywrightRuntime | Any,
        security_policy: UrlSecurityPolicy,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        max_chars: int = _DEFAULT_MAX_CHARS,
    ) -> None:
        self._http = http_client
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

    async def fetch_once(self, url: str) -> FetchOutcome:
        await self._security.validate_allowed_url(url)
        primary_html, primary_error = await self._fetch_raw_html(url)
        if primary_html is not None:
            text = await asyncio.to_thread(self._extractor, primary_html)
            if text:
                return FetchOutcome.success(
                    url=url,
                    method="trafilatura",
                    text=text[: self._max_chars],
                )
            primary_error = "extract_failed"

        fallback_error: str | None = None
        try:
            rendered = await self._playwright.render_html(
                url, security_policy=self._security
            )
            text = await asyncio.to_thread(self._extractor, rendered.html)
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


def build_fetch_tool(*, ledger: FetchLedger, fetcher: TieredUrlFetcher):
    """返回 LangChain ``fetch_url`` 工具。"""

    @tool("fetch_url")
    async def fetch_url(url: str) -> str:
        """抓取当前组合白名单 URL；两级失败时返回 ok=false。"""
        try:
            ledger.ensure_allowed(url)
        except FetchSecurityError as exc:
            host = urlparse(url).hostname or "-"
            logger.warning(
                "[骨架Agent] 抓取拒绝 host=%s reason=%s",
                host,
                exc.code,
            )
            return json.dumps(
                {
                    "url": url,
                    "attempted": False,
                    "ok": False,
                    "error": exc.code,
                },
                ensure_ascii=False,
            )
        outcome = await ledger.get_or_fetch(url, fetcher.fetch_once)
        return outcome.to_tool_json()

    return fetch_url
