"""轻量 Prometheus exposition HTTP 服务。

只用于专用指标端口：默认绑定回环地址，生产容器内绑定 0.0.0.0 并由
Compose 映射到宿主 127.0.0.1。API 主业务端口的 /metrics 走 FastAPI 路由，
复用同一套 Bearer 校验逻辑。
"""

from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Mapping

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

logger = logging.getLogger(__name__)

AuthCheck = Callable[[Mapping[str, str]], bool]
HealthCheck = Callable[[], tuple[bool, str]]


class MetricsHTTPServer:
    """线程化指标服务；启动失败向上抛出，由调用方决定是否影响进程。"""

    def __init__(
        self,
        host: str,
        port: int,
        registry: CollectorRegistry,
        *,
        auth: AuthCheck | None = None,
        health: HealthCheck | None = None,
        server_name: str = "geo-metrics",
        component: str = "metrics",
    ) -> None:
        self._host = host
        self._port = int(port)
        self._registry = registry
        self._auth = auth
        self._health = health
        self._server_name = server_name
        self._component = component
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int:
        if self._httpd is None:
            return self._port
        return int(self._httpd.server_address[1])

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self._httpd is not None:
            return
        handler = self._build_handler()
        httpd = ThreadingHTTPServer((self._host, self._port), handler)
        httpd.daemon_threads = True
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            name=f"{self._component}-metrics-server",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "%s metrics server listening on %s:%s",
            self._component,
            self._host,
            self.bound_port,
        )

    def stop(self) -> None:
        httpd, thread = self._httpd, self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)
        if httpd is not None:
            logger.info("%s metrics server stopped", self._component)

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        registry = self._registry
        auth = self._auth
        health = self._health
        server_name = self._server_name
        component = self._component

        class _Handler(BaseHTTPRequestHandler):
            server_version = server_name
            sys_version = ""

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                path = self.path.split("?", 1)[0]
                if path == "/healthz" and health is not None:
                    ok, detail = health()
                    self._respond(
                        200 if ok else 503,
                        detail.encode("utf-8"),
                        "text/plain; charset=utf-8",
                    )
                    return
                if path != "/metrics":
                    self._respond(404, b"not found\n", "text/plain; charset=utf-8")
                    return
                if auth is not None and not auth(self.headers):
                    self._respond(
                        401,
                        b"unauthorized\n",
                        "text/plain; charset=utf-8",
                        extra_headers={"WWW-Authenticate": 'Bearer realm="metrics"'},
                    )
                    return
                try:
                    payload = generate_latest(registry)
                except Exception:  # noqa: BLE001 - 指标失败不返回 200 假数据
                    logger.exception("%s metrics generation failed", component)
                    self._respond(
                        503,
                        b"metrics unavailable\n",
                        "text/plain; charset=utf-8",
                    )
                    return
                self._respond(
                    200,
                    payload,
                    CONTENT_TYPE_LATEST,
                    extra_headers={"Cache-Control": "no-store"},
                )

            def _respond(
                self,
                status: int,
                payload: bytes,
                content_type: str,
                *,
                extra_headers: Mapping[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                for key, value in (extra_headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt: str, *args) -> None:
                logger.debug("%s metrics: " + fmt, component, *args)

        return _Handler
