"""两级抓取：httpx 正文抽取（extract_article_body）、Playwright 回退与单 URL 异常隔离。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx

from app.geo_generate.agents.fetch_security import FetchSecurityError, UrlSecurityPolicy
from app.geo_generate.agents.playwright_runtime import (
    PlaywrightFetchError,
    PlaywrightRuntime,
)
from app.geo_generate.services.skeleton_body_extract import extract_article_body

logger = logging.getLogger(__name__)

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


async def fetch_url_safely(
    fetcher: Any,
    *,
    url: str,
    quoted_texts: Sequence[str],
) -> FetchOutcome:
    """单 URL 抓取安全包装（SPEC §12）：唯一异常隔离入口，返回 ``FetchOutcome``。

    - 正常返回的 ``FetchOutcome`` 原样返回；
    - ``FetchSecurityError`` / ``PlaywrightFetchError`` 等带 ``.code`` 的
      稳定业务异常映射该 code 为 ``primary_error``；
    - 其他 ``Exception`` 映射为 ``primary_error="fetch_failed"``；
    - 只捕获 ``Exception``，不捕获 ``BaseException``：
      ``asyncio.CancelledError``、Dramatiq ``TimeLimitExceeded`` 与进程退出
      必须向外传播，不得转成业务失败；
    - 日志只含异常类型与受控错误码，不记录 URL、正文或查询参数。
    """
    try:
        return await fetcher.fetch_once(url, quoted_texts=tuple(quoted_texts))
    except Exception as exc:  # noqa: BLE001 — 只隔离普通异常，见函数 docstring
        code = getattr(exc, "code", None)
        if not (isinstance(code, str) and code):
            code = "fetch_failed"
        logger.warning(
            "[骨架抓取] 单 URL 抓取失败 exc_type=%s code=%s",
            type(exc).__name__,
            code,
        )
        return FetchOutcome.failure(url=url, primary_error=code)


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
    ) -> None:
        self._http = http_client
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
        except (FetchSecurityError, PlaywrightFetchError) as exc:
            fallback_error = exc.code
        except Exception as exc:  # noqa: BLE001 — run 级 Playwright 初始化/渲染不可用
            # 显式映射为 fallback outcome（fallback_error），不伪造成 httpx 失败；
            # 只捕获渲染运行级错误，CancelledError / TimeLimitExceeded 等 BaseException
            # 向外传播。正文抽取异常不在此捕获（见下），避免误判为浏览器不可用（审查 P1-6）。
            logger.warning(
                "[骨架抓取] Playwright 回退不可用 exc_type=%s code=playwright_unavailable",
                type(exc).__name__,
            )
            fallback_error = "playwright_unavailable"
        else:
            # 渲染成功后的正文抽取：异常与 httpx 主路径同语义，传播至
            # fetch_url_safely 统一映射为 fetch_failed，不得伪装成 playwright_unavailable。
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
        return FetchOutcome.failure(
            url=url,
            primary_error=primary_error,
            fallback_error=fallback_error,
        )
