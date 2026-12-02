"""EveryInfra Social API 客户端（知乎 content_detail / 抖音 video）。

内聚接口地址、鉴权、超时、并发、瞬态重试与路径过滤；只负责把单条 URL
转换为 ``FetchOutcome``，不写数据库，也不回退爬虫。Stage B 通过
``classification_fetch.fetch_and_cache_everyinfra_contents`` 复用。

安全：任何日志、异常消息与 ``FetchOutcome`` 都不携带 API Key 或
Authorization 头。
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

import httpx

from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_monitoring.analysis.sources import normalize_domain

logger = logging.getLogger(__name__)

EVERYINFRA_BASE_URL = "https://api.everyinfra.com/api/v1/social"
# 实测知乎 7.5–9.5s、抖音 1.3–5.5s；45s 覆盖长尾。
DEFAULT_TIMEOUT_SECONDS = 45.0
# 账号限流 60 RPM；结合 2 个 worker 进程，并发 3 可压在安全阈值内。
DEFAULT_CONCURRENCY = 3
DEFAULT_MAX_RETRIES = 1
# 重试退避上限：防止 retry_after=60 拖垮 900s 单任务超时。
DEFAULT_MAX_RETRY_DELAY_SECONDS = 5.0
DEFAULT_RETRY_DELAY_SECONDS = 2.0
DEFAULT_MAX_CHARS = 20_000

_METHOD = "everyinfra_api"

# 归一化域名 -> (platform, action)；未登记的域名一律 url_excluded，不发请求。
_PLATFORM_ACTIONS: dict[str, tuple[str, str]] = {
    "zhuanlan.zhihu.com": ("zhihu", "content_detail"),
    "zhihu.com": ("zhihu", "content_detail"),
    "iesdouyin.com": ("douyin", "video"),
    "douyin.com": ("douyin", "video"),
    "m.douyin.com": ("douyin", "video"),
}

_ZHIHU_COLUMN_PATH = re.compile(r"^/p/\d+/?$")
_ZHIHU_CONTENT_PATH = re.compile(
    r"^/(?:question/\d+/answer/\d+|zvideo/\d+|column/p/\d+)/?$"
)
# 抖音仅支持单作品链接：必须带非空作品 ID，搜索页/用户主页子路径不得放行。
_DOUYIN_WORK_PATH = re.compile(
    r"^/(?:share/)?(?:video|note)/[^/?#\s]+/?$", re.IGNORECASE
)
_DOUYIN_SHIPIN_PATH = re.compile(r"^/shipin/[^/?#\s]+/?$", re.IGNORECASE)

_TRANSIENT_STATUS_CODES = frozenset({429, 503})


def _resolve_target(url: str) -> tuple[str, str] | None:
    """归一化主机名与路径后返回 (platform, action)；不支持的链接返回 None。"""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    domain = normalize_domain(parsed.hostname)
    if not domain:
        return None
    target = _PLATFORM_ACTIONS.get(domain)
    if target is None:
        return None
    path = parsed.path or ""
    if domain == "zhuanlan.zhihu.com":
        if not _ZHIHU_COLUMN_PATH.match(path):
            return None
    elif domain == "zhihu.com":
        if not _ZHIHU_CONTENT_PATH.match(path):
            return None
    else:  # douyin / iesdouyin / m.douyin：仅单作品链接
        if not (
            _DOUYIN_WORK_PATH.match(path) or _DOUYIN_SHIPIN_PATH.match(path)
        ):
            return None
    return target


def _payload_dict(response: httpx.Response) -> dict[str, object] | None:
    """解析 JSON 对象体；非 JSON 或顶层非 dict 返回 None。"""
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _retryable_false(payload: dict[str, object] | None) -> bool:
    """错误体显式 retryable=false 时，即使是 429/503 也不重试。"""
    return payload is not None and payload.get("retryable") is False


class EveryInfraClient:
    """同步/异步两用的外部 API 客户端；同步入口由调用方经进程级 loop 执行。"""

    def __init__(
        self,
        *,
        api_key: str,
        max_chars: int = DEFAULT_MAX_CHARS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        concurrency: int = DEFAULT_CONCURRENCY,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_delay_seconds: float = DEFAULT_MAX_RETRY_DELAY_SECONDS,
        retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._max_chars = max(1, int(max_chars))
        self._timeout_seconds = float(timeout_seconds)
        self._concurrency = max(1, int(concurrency))
        self._max_retries = max(0, int(max_retries))
        self._max_retry_delay_seconds = max(0.0, float(max_retry_delay_seconds))
        self._retry_delay_seconds = max(0.0, float(retry_delay_seconds))
        self._transport = transport
        self._sleep = sleep or asyncio.sleep
        self._missing_key_logged = False

    # ---- 对外入口 ---------------------------------------------------------

    async def fetch_batch(
        self,
        urls: Sequence[str],
        *,
        max_chars: int | None = None,
    ) -> dict[str, FetchOutcome]:
        """批量获取正文；重复 URL 去重，单条异常相互隔离。"""
        unique_urls = list(dict.fromkeys(str(url) for url in urls))
        if not unique_urls:
            return {}
        if not self._has_api_key():
            self._log_missing_key()
            return {
                url: FetchOutcome.failure(url=url, primary_error="api_key_missing")
                for url in unique_urls
            }
        limit = self._resolve_max_chars(max_chars)
        semaphore = asyncio.Semaphore(self._concurrency)
        async with self._build_http_client() as http_client:

            async def _one(url: str) -> tuple[str, FetchOutcome]:
                async with semaphore:
                    try:
                        outcome = await self._fetch_with_client(
                            http_client, url, max_chars=limit
                        )
                    except Exception as exc:  # noqa: BLE001 - 单 URL 异常必须隔离，不回退爬虫
                        self._log_isolated_error(url, exc)
                        outcome = FetchOutcome.failure(
                            url=url, primary_error="api_request_error"
                        )
                    return url, outcome

            fetched = await asyncio.gather(*(_one(url) for url in unique_urls))
        return dict(fetched)

    async def fetch_one(
        self,
        url: str,
        *,
        max_chars: int | None = None,
    ) -> FetchOutcome:
        """单 URL 获取；仅供单条调用与测试，批量请用 ``fetch_batch``。"""
        if not self._has_api_key():
            self._log_missing_key()
            return FetchOutcome.failure(url=url, primary_error="api_key_missing")
        limit = self._resolve_max_chars(max_chars)
        async with self._build_http_client() as http_client:
            try:
                return await self._fetch_with_client(
                    http_client, url, max_chars=limit
                )
            except Exception as exc:  # noqa: BLE001 - 单 URL 异常不得向调用方抛出
                self._log_isolated_error(url, exc)
                return FetchOutcome.failure(
                    url=url, primary_error="api_request_error"
                )

    # ---- 内部实现 ---------------------------------------------------------

    def _build_http_client(self) -> httpx.AsyncClient:
        # 每次批量调用独立生命周期；不跟随重定向（3xx 直接失败）。
        return httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(self._timeout_seconds),
            transport=self._transport,
        )

    def _has_api_key(self) -> bool:
        return bool(self._api_key)

    @staticmethod
    def _log_isolated_error(url: str, exc: BaseException) -> None:
        logger.warning(
            "[EveryInfra] 单 URL 获取异常已隔离 url=%s exc_type=%s",
            url,
            type(exc).__name__,
        )

    def _log_missing_key(self) -> None:
        if self._missing_key_logged:
            return
        self._missing_key_logged = True
        logger.warning(
            "[EveryInfra] 未配置 EVERYINFR_APIKEY，知乎/抖音 URL 将按单条失败收尾"
        )

    def _resolve_max_chars(self, override: int | None) -> int:
        if override is None:
            return self._max_chars
        try:
            value = int(override)
        except (TypeError, ValueError):
            return self._max_chars
        return value if value > 0 else self._max_chars

    async def _fetch_with_client(
        self,
        http_client: httpx.AsyncClient,
        url: str,
        *,
        max_chars: int,
    ) -> FetchOutcome:
        target = _resolve_target(url)
        if target is None:
            return FetchOutcome.failure(url=url, primary_error="url_excluded")
        platform, action = target
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body = {"platform": platform, "action": action, "params": {"url": url}}

        for attempt in range(self._max_retries + 1):
            try:
                response = await http_client.post(
                    EVERYINFRA_BASE_URL, headers=headers, json=body
                )
            except httpx.TimeoutException:
                if attempt < self._max_retries:
                    await self._sleep(self._bounded_delay(self._retry_delay_seconds))
                    continue
                return FetchOutcome.failure(url=url, primary_error="api_timeout")
            except httpx.TransportError:
                if attempt < self._max_retries:
                    await self._sleep(self._bounded_delay(self._retry_delay_seconds))
                    continue
                return FetchOutcome.failure(
                    url=url, primary_error="api_request_error"
                )

            if response.status_code == 200:
                return self._parse_success(url, response, max_chars=max_chars)

            status = response.status_code
            payload = _payload_dict(response)
            transient = status in _TRANSIENT_STATUS_CODES and not _retryable_false(
                payload
            )
            if transient and attempt < self._max_retries:
                await self._sleep(self._retry_delay(payload, response))
                continue
            return FetchOutcome.failure(url=url, primary_error=f"api_http_{status}")

        # 循环必然在内部返回；保留兜底避免静态分析告警。
        return FetchOutcome.failure(url=url, primary_error="api_request_error")

    def _parse_success(
        self,
        url: str,
        response: httpx.Response,
        *,
        max_chars: int,
    ) -> FetchOutcome:
        payload = _payload_dict(response)
        if payload is None:
            return FetchOutcome.failure(url=url, primary_error="api_invalid_json")
        results = payload.get("results")
        if not isinstance(results, dict):
            return FetchOutcome.failure(url=url, primary_error="empty_content")
        raw_text = results.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            return FetchOutcome.failure(url=url, primary_error="empty_content")
        text = raw_text.strip()[:max_chars]
        raw_title = results.get("title")
        title = (
            raw_title.strip()
            if isinstance(raw_title, str) and raw_title.strip()
            else None
        )
        return FetchOutcome.success(
            url=url, method=_METHOD, text=text, title=title
        )

    def _bounded_delay(self, delay: float) -> float:
        return min(delay, self._max_retry_delay_seconds)

    def _retry_delay(
        self, payload: dict[str, object] | None, response: httpx.Response
    ) -> float:
        """优先错误体 retry_after，其次 Retry-After；仅接受有限正数，上限 5s。"""
        delay = self._parse_delay(payload.get("retry_after")) if payload else None
        if delay is None:
            delay = self._parse_delay(response.headers.get("Retry-After"))
        if delay is None:
            delay = self._retry_delay_seconds
        return self._bounded_delay(delay)

    @staticmethod
    def _parse_delay(raw: object) -> float | None:
        if isinstance(raw, bool) or raw is None:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        return value


__all__ = [
    "DEFAULT_CONCURRENCY",
    "DEFAULT_MAX_CHARS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_RETRY_DELAY_SECONDS",
    "DEFAULT_RETRY_DELAY_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "EVERYINFRA_BASE_URL",
    "EveryInfraClient",
]
