"""后端入口。

启动：
    uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.api.router import api_router
from app.core.config import handle_nacos_config_change, settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import (
    configure_logging,
    log_http_request,
    new_request_id,
    request_id_var,
)
from app.core.nacos_config import NacosConfigWatcher, NacosReadinessProbe
from app.core.request_logging import (
    capture_request_body,
    complete_request_snapshot,
    parse_sensitive_field_names,
)
from app.core.readiness import check_nacos_ready, check_platform_runtime_diagnostics, check_readiness
from app.core.response import success
from app.core.security import bind_request, reset_request_binding
from app.observability.api_metrics import (
    ApiMetrics,
    ApiMetricsMiddleware,
    build_metrics_route_handler,
    start_api_metrics_server,
)


logger = logging.getLogger(__name__)


# 从环境变量解析 CORS 允许的源列表（逗号分隔）
def _parse_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """进程级号段游标：启动初始化，关闭释放；失败不阻断进程，由 readiness 报告。"""
    from app.core.database import SessionLocal
    from app.core.id_generator_runtime import initialize_id_generator, shutdown_id_generator

    try:
        initialize_id_generator(SessionLocal)
    except Exception:
        logger.exception("id generator initialization failed")

    # Nacos 热更新 watcher：启动失败只降级（无热更新），不阻断服务。
    # 启动期 get_settings() 已 fail-fast 校验过 Nacos 连通性，此处是最佳努力。
    nacos_watcher = NacosConfigWatcher(on_change=handle_nacos_config_change)
    try:
        nacos_watcher.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Nacos config watcher failed to start: %s", type(exc).__name__
        )
    # API 专用指标端口：只绑定配置的地址；失败仅告警，不阻断 API。
    metrics_server = None
    api_metrics = getattr(_app.state, "api_metrics", None)
    if api_metrics is not None:
        metrics_server = start_api_metrics_server(api_metrics)
    try:
        yield
    finally:
        if metrics_server is not None:
            metrics_server.stop()
        nacos_watcher.stop()
        shutdown_id_generator()


# 为每个 HTTP 请求注入 request_id 并记录响应耗时
class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # 复用客户端传入的 X-Request-ID，否则生成新 ID
        request_id = request.headers.get("X-Request-ID") or new_request_id()
        token = request_id_var.set(request_id)
        bind_request(request)
        started = time.perf_counter()
        # 仅记录 /api 前缀下受支持方法的业务请求；OPTIONS、/docs、/openapi.json
        # 和非 API 路径只保留既有 request context 行为，不采集入参。
        # 以 API_PREFIX + "/" 为边界匹配，避免 /api-not-a-route 这类同名前缀误记录。
        request_path = request.url.path
        should_log = (
            settings.HTTP_REQUEST_LOG_ENABLED
            and (
                request_path == settings.API_PREFIX
                or request_path.startswith(f"{settings.API_PREFIX}/")
            )
            and request.method in {"GET", "POST", "PUT", "PATCH", "DELETE"}
        )
        sensitive_field_names = parse_sensitive_field_names(
            settings.HTTP_REQUEST_LOG_SENSITIVE_FIELDS
        ) if should_log else frozenset()
        body_snapshot = (
            await capture_request_body(
                request,
                max_body_chars=settings.HTTP_REQUEST_LOG_MAX_BODY_CHARS,
                max_capture_bytes=settings.HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES,
                sensitive_field_names=sensitive_field_names,
            )
            if should_log
            else None
        )
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            response.headers["X-Response-Time-Ms"] = str(
                int((time.perf_counter() - started) * 1000)
            )
            return response
        finally:
            if body_snapshot is not None:
                try:
                    snapshot = complete_request_snapshot(
                        request,
                        body_snapshot,
                        sensitive_field_names=sensitive_field_names,
                    )
                    log_http_request(
                        {
                            "method": request.method,
                            "path": request.url.path,
                            "route": snapshot.route,
                            "path_params": snapshot.path_params,
                            "query_params": snapshot.query_params,
                            "body_type": snapshot.body_type,
                            "body": snapshot.body,
                            "files": snapshot.files,
                            "status_code": status_code,
                            "duration_ms": int(
                                (time.perf_counter() - started) * 1000
                            ),
                        }
                    )
                except Exception:
                    logger.exception("http request logging failed")
            reset_request_binding()
            request_id_var.reset(token)


# 创建并配置 FastAPI 应用实例（中间件、路由、探针）
def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(
        title=settings.APP_NAME,
        debug=settings.APP_DEBUG,
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    allowed_origins = _parse_cors_origins()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=bool(allowed_origins),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestContextMiddleware)

    # 每个 app 实例使用独立 registry；重复 create_app 不会重复注册或串数据。
    api_metrics = ApiMetrics()
    app.state.api_metrics = api_metrics
    app.add_middleware(
        ApiMetricsMiddleware,
        metrics=api_metrics,
        excluded_paths=settings.metrics_excluded_paths(),
    )
    unsupported = ApiMetrics.unsupported_reason()
    if settings.METRICS_ENABLED and unsupported:
        logger.error(
            "API metrics enabled but unsupported in this process mode: %s",
            unsupported,
        )

    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.API_PREFIX)
    _register_geo_monitoring_probes(app)
    # /metrics 不在业务 API 前缀下，返回裸 Prometheus exposition，不套 JSON 包装。
    app.add_api_route(
        "/metrics",
        build_metrics_route_handler(api_metrics),
        methods=["GET"],
        include_in_schema=False,
    )

    return app


# 注册监测域专用的 health / ready 探针端点
def _register_geo_monitoring_probes(app: FastAPI) -> None:
    prefix = f"{settings.API_PREFIX}/geo-monitoring"

    # 轻量健康检查：仅返回应用名与环境，不探测依赖
    @app.get(f"{prefix}/health", summary="监测服务健康检查", tags=["AI 应用监测"])
    async def geo_monitoring_health() -> dict:
        return success(
            {
                "status": "ok",
                "app": settings.APP_NAME,
                "env": settings.APP_ENV,
            }
        )

    # 就绪检查：探测数据库、Redis、号段生成器，可选探测 Nacos。
    # 整体超时 15 秒兜底：任一子探测挂起也不会让请求无限等待。
    _READY_PROBE_TIMEOUT_SECONDS = 15.0

    @app.get(f"{prefix}/ready", summary="监测服务就绪检查", tags=["AI 应用监测"])
    async def geo_monitoring_ready() -> dict:
        from app.core.database import SessionLocal

        def _run_probes() -> dict:
            """同步就绪探测（在独立线程中执行，可被 asyncio 超时取消）。"""
            payload = check_readiness()
            with SessionLocal() as db:
                payload["platform_runtime"] = check_platform_runtime_diagnostics(db)
            platform_runtime = payload.get("platform_runtime") or {}
            if settings.APP_ENV == "prod":
                if not platform_runtime.get("collection_ready", False):
                    payload["status"] = "not_ready"
                key_pool = platform_runtime.get("key_pool") or {}
                if key_pool.get("redis_expected") and not key_pool.get("redis_available"):
                    payload["status"] = "not_ready"
            # Nacos 启用时追加配置中心连通性探测
            if settings.NACOS_ENABLED:
                try:
                    payload["nacos"] = check_nacos_ready(
                        enabled=True,
                        server_addresses=settings.NACOS_SERVER_ADDRESSES,
                        client_factory=lambda: NacosReadinessProbe(),
                    )
                except Exception as exc:  # noqa: BLE001
                    # 仅写受控日志（warning 只记异常类型，debug 记详情），响应只回固定文案，
                    # 避免把 SDK/代理/鉴权异常原文（可能含内部地址等敏感上下文）暴露给调用方。
                    logger.warning("Nacos readiness probe failed: %s", type(exc).__name__)
                    logger.debug("Nacos readiness probe failure detail", exc_info=True)
                    payload["nacos"] = {
                        "ok": False,
                        "enabled": True,
                        "target": settings.NACOS_SERVER_ADDRESSES,
                        "error": "nacos probe failed",
                    }
                    payload["status"] = "not_ready"
            return payload

        try:
            payload = await asyncio.wait_for(
                asyncio.to_thread(_run_probes),
                timeout=_READY_PROBE_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "geo-monitoring /ready probe timed out after %.0fs",
                _READY_PROBE_TIMEOUT_SECONDS,
            )
            payload = {
                "status": "not_ready",
                "reason": "probe timeout",
                "database": {"ok": False, "target": None},
                "redis": {"ok": False, "target": None},
            }
            return JSONResponse(status_code=503, content=success(payload))
        except Exception as exc:  # noqa: BLE001
            logger.exception("geo-monitoring /ready probe failed")
            payload = {
                "status": "not_ready",
                "reason": "probe error",
                "error": str(exc),
            }
            return JSONResponse(status_code=503, content=success(payload))
        # degraded 仍可消耗本地余量发号，不按 503 摘流
        status_code = 200 if payload.get("status") in {"ready", "degraded"} else 503
        return JSONResponse(status_code=status_code, content=success(payload))


app = create_app()
