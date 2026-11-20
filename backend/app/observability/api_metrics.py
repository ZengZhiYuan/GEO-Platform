"""API 请求指标：路由模板、HTTP 状态、耗时、处理中请求与业务错误。

实现要点：

- 纯 ASGI 中间件，不读取/缓存响应体，不改变流式响应或异常传播；
- 路由标签使用 Starlette 路由模板，未匹配统一为 ``unmatched``；
- 方法/状态码/业务错误码均归一化，避免标签基数无限增长；
- 指标记录失败只写日志，不影响请求结果；
- 每个 ``create_app`` 使用独立 ``CollectorRegistry``，重复创建不会重复注册。
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import sys
import time
from typing import Callable, Iterable, Mapping

from fastapi import Request
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from starlette.responses import Response

from app.observability.http_server import MetricsHTTPServer

logger = logging.getLogger(__name__)

KNOWN_METHODS = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
STATUS_CLASSES = frozenset({"1xx", "2xx", "3xx", "4xx", "5xx", "other"})
EXCEPTION_REASONS = frozenset({"unhandled", "cancelled", "client_disconnect"})
DEFAULT_STATIC_PREFIXES = ("/static/", "/assets/")

DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
    float("inf"),
)


def normalize_method(method: str | None) -> str:
    normalized = (method or "").upper()
    return normalized if normalized in KNOWN_METHODS else "OTHER"


def normalize_status_class(status_code: int | None) -> str:
    if status_code is None:
        return "other"
    value = f"{int(status_code) // 100}xx"
    return value if value in STATUS_CLASSES else "other"


def normalize_status_code(status_code: int | None) -> str:
    """把实际 HTTP 状态码归一化为受控标签值。

    ``None`` 表示响应尚未开始（取消/断开/异常），不得伪造为 500；
    100–599 保留精确状态码，其余归一化为 ``other``。
    """
    if status_code is None:
        return "none"
    try:
        value = int(status_code)
    except (TypeError, ValueError):
        return "other"
    if 100 <= value <= 599:
        return str(value)
    return "other"


MAX_BUSINESS_CODE = 99999


def normalize_business_code(code: object) -> str:
    """业务 code 只保留 0..99999 的十进制整数；其他值归一化。

    当前统一错误码均为 5 位以内；上限防止未来任意数值造成标签基数膨胀。
    """
    if isinstance(code, bool):
        return "unknown"
    if isinstance(code, int):
        value = code
    else:
        text = str(code or "").strip()
        if not text.isdigit():
            return "unknown"
        value = int(text)
    if 0 <= value <= MAX_BUSINESS_CODE:
        return str(value)
    return "other"


def route_template_from_scope(scope: Mapping) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None) if route is not None else None
    if isinstance(path, str) and path:
        return path
    return "unmatched"


def extract_bearer_token(headers: Mapping[str, str]) -> str | None:
    """只接受 ``Authorization: Bearer <token>``，不接受查询参数 token。"""
    raw = headers.get("authorization") or headers.get("Authorization")
    if not raw:
        return None
    scheme, separator, value = raw.partition(" ")
    if not separator or scheme.strip().lower() != "bearer":
        return None
    token = value.strip()
    return token or None


def check_metrics_auth(headers: Mapping[str, str], expected_token: str | None) -> bool:
    if not expected_token:
        return False
    token = extract_bearer_token(headers)
    if not token:
        return False
    # compare_digest 的 str 版本仅支持 ASCII；统一按 UTF-8 bytes 做常量时间比较。
    return secrets.compare_digest(
        token.encode("utf-8"), expected_token.encode("utf-8")
    )


class ApiMetrics:
    """单个 API 进程/应用实例的指标集合。"""

    def __init__(self) -> None:
        self.registry = CollectorRegistry(auto_describe=False)
        self.requests = Counter(
            "geo_api_requests_total",
            "HTTP requests by method, route template, HTTP status class and "
            "exact HTTP status code (none when no response was started).",
            ["method", "route", "status_class", "status_code"],
            registry=self.registry,
        )
        self.request_duration = Histogram(
            "geo_api_request_duration_seconds",
            "HTTP request wall-clock duration until response body completion.",
            ["method", "route"],
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.requests_in_progress = Gauge(
            "geo_api_requests_in_progress",
            "HTTP requests currently being processed.",
            ["method"],
            registry=self.registry,
        )
        self.exceptions = Counter(
            "geo_api_request_exceptions_total",
            "HTTP requests that ended with an unhandled exception, cancellation "
            "or client disconnect.",
            ["method", "route", "reason"],
            registry=self.registry,
        )
        self.business_errors = Counter(
            "geo_api_business_errors_total",
            "HTTP 200 responses whose unified response code was non-zero.",
            ["method", "route", "code"],
            registry=self.registry,
        )

    def record_business_error(
        self, *, method: str | None, route: str | None, code: object
    ) -> None:
        try:
            self.business_errors.labels(
                normalize_method(method),
                route or "unmatched",
                normalize_business_code(code),
            ).inc()
        except Exception:  # noqa: BLE001 - 指标失败不影响业务响应
            logger.exception("api business error metric recording failed")

    def render(self) -> bytes:
        return generate_latest(self.registry)

    @staticmethod
    def unsupported_reason() -> str | None:
        """当前进程模式是否支持可信的进程内 API 指标。"""
        if os.environ.get("PROMETHEUS_MULTIPROC_DIR") or os.environ.get(
            "prometheus_multiproc_dir"
        ):
            return "PROMETHEUS_MULTIPROC_DIR is not supported for API metrics"
        for env_name in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
            workers = os.environ.get(env_name, "").strip()
            if workers.isdigit() and int(workers) > 1:
                return "multiple uvicorn workers are not supported for API metrics"
        argv = [item.lower() for item in sys.argv]
        if "--workers" in argv:
            index = argv.index("--workers")
            if index + 1 < len(argv):
                value = argv[index + 1]
                if value.isdigit() and int(value) > 1:
                    return (
                        "multiple uvicorn workers are not supported for API metrics"
                    )
        return None


class ApiMetricsMiddleware:
    """纯 ASGI 中间件；异常原样向上抛出，响应体不被读取或缓冲。"""

    def __init__(
        self,
        app,
        metrics: ApiMetrics,
        excluded_paths: Iterable[str] = (),
        *,
        exclude_static_prefixes: Iterable[str] = DEFAULT_STATIC_PREFIXES,
    ) -> None:
        self.app = app
        self.metrics = metrics
        self._excluded_paths = frozenset(
            path.rstrip("/") or "/" for path in excluded_paths
        )
        self._static_prefixes = tuple(exclude_static_prefixes)

    def _is_excluded(self, path: str) -> bool:
        normalized = path.rstrip("/") or "/"
        # /metrics 自身始终排除，避免配置遗漏造成自观测递归/噪声。
        if normalized == "/metrics":
            return True
        if normalized in self._excluded_paths:
            return True
        return any(path.startswith(prefix) for prefix in self._static_prefixes)

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if self._is_excluded(path):
            await self.app(scope, receive, send)
            return

        method = normalize_method(scope.get("method"))
        started = time.perf_counter()
        # None 表示响应尚未开始；不得把取消/断开/未返回响应伪造成 500。
        status_code: int | None = None
        response_started = False
        disconnected = False
        failure: BaseException | None = None
        self._safe_inc_in_progress(method)

        async def receive_wrapper():
            nonlocal disconnected
            message = await receive()
            if isinstance(message, Mapping) and message.get("type") == "http.disconnect":
                disconnected = True
            return message

        async def send_wrapper(message):
            nonlocal status_code, response_started
            if isinstance(message, Mapping) and message.get("type") == "http.response.start":
                status_code = int(message.get("status", 500))
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive_wrapper, send_wrapper)
        except BaseException as exc:  # noqa: BLE001 - 记录后原样抛出
            failure = exc
            raise
        finally:
            duration = time.perf_counter() - started
            route = route_template_from_scope(scope)
            if not response_started:
                # 保留 None：没有实际 HTTP 响应，不伪造状态码。
                status_code = None
            reason: str | None = None
            if isinstance(failure, asyncio.CancelledError):
                reason = "cancelled"
            elif disconnected:
                reason = "client_disconnect"
            elif failure is not None:
                reason = "unhandled"
            self._safe_record(
                method,
                route,
                status_code,
                duration,
                reason,
            )

    def _safe_inc_in_progress(self, method: str) -> None:
        try:
            self.metrics.requests_in_progress.labels(method).inc()
        except Exception:  # noqa: BLE001
            logger.exception("api in-progress metric increment failed")

    def _safe_record(
        self,
        method: str,
        route: str,
        status_code: int | None,
        duration: float,
        reason: str | None,
    ) -> None:
        try:
            self.metrics.requests.labels(
                method,
                route,
                normalize_status_class(status_code),
                normalize_status_code(status_code),
            ).inc()
        except Exception:  # noqa: BLE001
            logger.exception("api request counter recording failed")
        try:
            self.metrics.request_duration.labels(method, route).observe(duration)
        except Exception:  # noqa: BLE001
            logger.exception("api request duration recording failed")
        try:
            self.metrics.requests_in_progress.labels(method).dec()
        except Exception:  # noqa: BLE001
            logger.exception("api in-progress metric decrement failed")
        if reason in EXCEPTION_REASONS:
            try:
                self.metrics.exceptions.labels(method, route, reason).inc()
            except Exception:  # noqa: BLE001
                logger.exception("api exception metric recording failed")


def build_metrics_route_handler(metrics: ApiMetrics):
    """构造 FastAPI 路由函数，按请求读取最新 settings（支持热更新）。"""

    async def metrics_endpoint(request: Request) -> Response:
        from app.core.config import settings as settings_proxy

        if not settings_proxy.METRICS_ENABLED:
            return Response(status_code=404)
        unsupported = ApiMetrics.unsupported_reason()
        if unsupported:
            return Response(
                content=f"metrics unsupported: {unsupported}\n",
                status_code=503,
                media_type="text/plain",
                headers={"Cache-Control": "no-store"},
            )
        expected = settings_proxy.metrics_token_value()
        if not check_metrics_auth(request.headers, expected):
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="metrics"'},
            )
        return Response(
            content=metrics.render(),
            media_type=CONTENT_TYPE_LATEST,
            headers={"Cache-Control": "no-store"},
        )

    return metrics_endpoint


def build_dedicated_auth_check() -> Callable[[Mapping[str, str]], bool]:
    """专用端口认证：每次请求读取 settings，支持 token 轮换/关闭。"""

    def _check(headers: Mapping[str, str]) -> bool:
        from app.core.config import settings as settings_proxy

        if not settings_proxy.METRICS_ENABLED:
            return False
        return check_metrics_auth(headers, settings_proxy.metrics_token_value())

    return _check


def start_api_metrics_server(metrics: ApiMetrics) -> MetricsHTTPServer | None:
    """启动 API 专用回环指标端口；失败只记录日志，不影响 API。"""
    from app.core.config import settings as settings_proxy

    if not settings_proxy.METRICS_ENABLED or settings_proxy.API_METRICS_PORT <= 0:
        return None
    server = MetricsHTTPServer(
        settings_proxy.API_METRICS_HOST,
        settings_proxy.API_METRICS_PORT,
        metrics.registry,
        auth=build_dedicated_auth_check(),
        component="api",
    )
    try:
        server.start()
    except OSError:
        logger.exception(
            "api dedicated metrics server failed to bind %s:%s; "
            "continuing without it",
            settings_proxy.API_METRICS_HOST,
            settings_proxy.API_METRICS_PORT,
        )
        return None
    return server
