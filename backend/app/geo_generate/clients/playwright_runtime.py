"""Playwright/Chromium 运行时：跨调用复用 browser，按 URL 隔离 Context，安全策略按调用传入。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.geo_generate.clients.fetch_security import FetchSecurityError, UrlSecurityPolicy

logger = logging.getLogger(__name__)

PlaywrightFactory = Callable[[], Awaitable[Any]]


class PlaywrightFetchError(Exception):
    """Playwright 抓取受控失败。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(slots=True)
class RenderedPage:
    final_url: str
    title: str
    html: str
    aborted_requests: list[str] = field(default_factory=list)


async def _default_playwright_factory() -> Any:
    from playwright.async_api import async_playwright

    return await async_playwright().start()


class PlaywrightRuntime:
    """跨调用复用一个 Chromium；安全策略按调用隔离。每次 render 使用独立非持久化 Context。"""

    def __init__(
        self,
        *,
        timeout_seconds: float,
        concurrency: int = 2,
        executable_path: str | None = None,
        max_html_bytes: int = 2_000_000,
        factory: PlaywrightFactory | None = None,
    ) -> None:
        self._timeout_ms = int(timeout_seconds * 1000)
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._browser_lock = asyncio.Lock()
        self._executable_path = executable_path or None
        self._max_bytes = max_html_bytes
        self._factory: PlaywrightFactory = factory or _default_playwright_factory
        self._playwright: Any | None = None
        self._browser: Any | None = None

    async def _ensure_browser(self) -> None:
        if self._browser is not None:
            return
        async with self._browser_lock:
            if self._browser is not None:
                return
            try:
                self._playwright = await self._factory()
                launch_kwargs: dict[str, Any] = {}
                if self._executable_path:
                    launch_kwargs["executable_path"] = self._executable_path
                self._browser = await self._playwright.chromium.launch(**launch_kwargs)
            except Exception as exc:  # noqa: BLE001 — 启动失败记日志后原样抛出
                logger.error(
                    "[骨架Agent] Playwright 启动失败 exc_type=%s",
                    type(exc).__name__,
                )
                raise

    async def render_html(
        self, url: str, *, security_policy: UrlSecurityPolicy
    ) -> RenderedPage:
        await security_policy.validate_allowed_url(url)
        await self._ensure_browser()
        assert self._browser is not None
        async with self._semaphore:
            aborted: list[str] = []

            async def route_request(route: Any) -> None:
                req_url = route.request.url
                try:
                    await security_policy.validate_network_target(req_url)
                except FetchSecurityError:
                    aborted.append(req_url)
                    await route.abort()
                    return
                await route.continue_()

            context = await self._browser.new_context(service_workers="block")
            try:
                await context.route("**/*", route_request)
                page = await context.new_page()
                try:
                    response = await page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=self._timeout_ms,
                    )
                except Exception as exc:  # noqa: BLE001 — 映射为受控错误码
                    name = type(exc).__name__
                    if "Timeout" in name:
                        raise PlaywrightFetchError("playwright_timeout") from exc
                    raise PlaywrightFetchError("playwright_http_error") from exc
                if response is None or not 200 <= response.status < 300:
                    raise PlaywrightFetchError("playwright_http_error")
                try:
                    html = await page.content()
                except Exception as exc:  # noqa: BLE001 — 映射页面读取竞态
                    raise PlaywrightFetchError("playwright_http_error") from exc
                if len(html.encode("utf-8")) > self._max_bytes:
                    raise PlaywrightFetchError("rendered_html_too_large")
                try:
                    title = await page.title()
                except Exception as exc:  # noqa: BLE001 — 映射页面读取竞态
                    raise PlaywrightFetchError("playwright_http_error") from exc
                return RenderedPage(
                    final_url=page.url,
                    title=title,
                    html=html,
                    aborted_requests=list(aborted),
                )
            finally:
                await context.close()

    async def aclose(self) -> None:
        browser = self._browser
        playwright = self._playwright
        self._browser = None
        self._playwright = None
        if browser is not None:
            await browser.close()
        if playwright is not None and hasattr(playwright, "stop"):
            await playwright.stop()
