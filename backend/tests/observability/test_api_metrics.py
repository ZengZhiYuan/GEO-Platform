"""API Prometheus 指标：路由归一化、错误分类、认证、流式与实例隔离。"""

from __future__ import annotations

import asyncio
import urllib.error
import urllib.request

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from app.core.exceptions import BusinessException
from app.core.response import success
from app.main import create_app
from app.observability.api_metrics import (
    ApiMetrics,
    ApiMetricsMiddleware,
    check_metrics_auth,
    normalize_business_code,
    normalize_method,
    normalize_status_class,
    normalize_status_code,
)
from app.observability.http_server import MetricsHTTPServer
from tests.observability.helpers import reload_settings

TOKEN = "0123456789abcdef0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _restore_settings_proxy():
    from app.core.config import settings as settings_proxy

    original = settings_proxy.current
    yield
    settings_proxy.reload(original)


def _metrics_app(monkeypatch, *, enabled: bool = True) -> FastAPI:
    monkeypatch.setenv("METRICS_ENABLED", "true" if enabled else "false")
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    monkeypatch.setenv("API_METRICS_PORT", "0")
    reload_settings()
    return create_app()


def _samples(text: str, name: str):
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name:
                yield sample


def _metric_text(client: TestClient) -> str:
    response = client.get("/metrics", headers=AUTH)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    return response.text


def test_label_values_are_normalized_and_bounded():
    assert normalize_method("get") == "GET"
    assert normalize_method("TRACE") == "OTHER"
    assert normalize_status_class(200) == "2xx"
    assert normalize_status_class(599) == "5xx"
    assert normalize_status_class(0) == "other"
    assert normalize_status_code(200) == "200"
    assert normalize_status_code(302) == "302"
    assert normalize_status_code(599) == "599"
    assert normalize_status_code(0) == "other"
    assert normalize_status_code(600) == "other"
    assert normalize_status_code(None) == "none"
    assert normalize_business_code(422) == "422"
    assert normalize_business_code("40058") == "40058"
    assert normalize_business_code(100000) == "other"
    assert normalize_business_code("not-a-code") == "unknown"
    assert normalize_business_code(True) == "unknown"


def test_route_template_is_used_and_raw_path_is_not(monkeypatch):
    app = _metrics_app(monkeypatch)

    @app.get("/api/test/items/{item_id}")
    def get_item(item_id: int):
        return success({"id": item_id})

    with TestClient(app) as client:
        assert client.get("/api/test/items/42").status_code == 200
        text = _metric_text(client)

    records = list(_samples(text, "geo_api_requests_total"))
    assert any(
        sample.labels["route"] == "/api/test/items/{item_id}"
        and sample.labels["status_class"] == "2xx"
        for sample in records
    )
    assert "items/42" not in text


def test_unmatched_route_is_normalized(monkeypatch):
    app = _metrics_app(monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as client:
        client.get("/api/definitely-not-a-route/123")
        text = _metric_text(client)

    records = list(_samples(text, "geo_api_requests_total"))
    assert any(
        sample.labels["route"] == "unmatched"
        and sample.labels["status_class"] == "4xx"
        for sample in records
    )
    assert "definitely-not-a-route" not in text


def test_4xx_5xx_and_business_errors_are_separate(monkeypatch):
    app = _metrics_app(monkeypatch)

    @app.get("/api/test/not-found")
    def not_found():
        raise HTTPException(status_code=404, detail="missing")

    @app.get("/api/test/boom")
    def boom():
        raise RuntimeError("boom")

    @app.get("/api/test/business")
    def business():
        raise BusinessException(code=12345, message="business", status_code=200)

    @app.get("/api/test/validated")
    def validated(value: int):
        return success({"value": value})

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/api/test/not-found").status_code == 404
        assert client.get("/api/test/boom").status_code == 500
        assert client.get("/api/test/business").status_code == 200
        assert client.get("/api/test/validated").status_code == 200
        text = _metric_text(client)

    requests = list(_samples(text, "geo_api_requests_total"))
    assert any(
        sample.labels["route"] == "/api/test/not-found"
        and sample.labels["status_class"] == "4xx"
        for sample in requests
    )
    # 未返回响应的异常不伪造 500；由 exceptions 指标单独记录。
    assert any(
        sample.labels["route"] == "/api/test/boom"
        and sample.labels["status_class"] == "other"
        and sample.labels["status_code"] == "none"
        for sample in requests
    )
    assert any(
        sample.labels["route"] == "/api/test/boom"
        and sample.labels["reason"] == "unhandled"
        for sample in _samples(text, "geo_api_request_exceptions_total")
    )
    business_errors = list(_samples(text, "geo_api_business_errors_total"))
    assert any(
        sample.labels["route"] == "/api/test/business"
        and sample.labels["code"] == "12345"
        for sample in business_errors
    )
    assert any(
        sample.labels["route"] == "/api/test/validated"
        and sample.labels["code"] == "422"
        for sample in business_errors
    )
    assert not any(
        sample.labels["route"] == "/api/test/not-found"
        for sample in business_errors
    )


def test_exact_status_code_label_is_recorded_for_all_response_codes(monkeypatch):
    app = _metrics_app(monkeypatch)

    @app.get("/api/test/c201")
    def c201():
        from fastapi.responses import JSONResponse

        return JSONResponse({"ok": True}, status_code=201)

    @app.get("/api/test/c204")
    def c204():
        from fastapi import Response

        return Response(status_code=204)

    @app.get("/api/test/c302")
    def c302():
        from fastapi.responses import RedirectResponse

        return RedirectResponse("/api/test/c201", status_code=302)

    @app.get("/api/test/c401")
    def c401():
        raise HTTPException(status_code=401)

    @app.get("/api/test/c403")
    def c403():
        raise HTTPException(status_code=403)

    @app.get("/api/test/c404")
    def c404():
        raise HTTPException(status_code=404)

    @app.get("/api/test/c500")
    def c500():
        raise HTTPException(status_code=500)

    with TestClient(app, raise_server_exceptions=False) as client:
        for path in (
            "/api/test/c201",
            "/api/test/c204",
            "/api/test/c302",
            "/api/test/c401",
            "/api/test/c403",
            "/api/test/c404",
            "/api/test/c500",
        ):
            client.get(path, follow_redirects=False)
        text = _metric_text(client)

    codes = {
        (sample.labels["route"], sample.labels["status_code"])
        for sample in _samples(text, "geo_api_requests_total")
    }
    assert ("/api/test/c201", "201") in codes
    assert ("/api/test/c204", "204") in codes
    assert ("/api/test/c302", "302") in codes
    assert ("/api/test/c401", "401") in codes
    assert ("/api/test/c403", "403") in codes
    assert ("/api/test/c404", "404") in codes
    assert ("/api/test/c500", "500") in codes
    assert all(
        code in {
            "200",
            "201",
            "204",
            "302",
            "401",
            "403",
            "404",
            "500",
            "none",
            "other",
        }
        for _, code in codes
    )


def test_client_disconnect_does_not_fake_an_http_status():
    async def app(scope, receive, send):
        await receive()

    metrics = ApiMetrics()
    middleware = ApiMetricsMiddleware(app, metrics, excluded_paths=())
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/test/disconnect-status",
        "headers": [],
    }

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    asyncio.run(middleware(scope, receive, send))

    text = metrics.render().decode("utf-8")
    records = list(_samples(text, "geo_api_requests_total"))
    assert any(
        sample.labels["route"] == "unmatched"
        and sample.labels["status_code"] == "none"
        and sample.labels["status_class"] == "other"
        for sample in records
    )
    assert not any(
        sample.labels.get("status_code") in {"200", "500"} for sample in records
    )


def test_streaming_response_is_not_buffered(monkeypatch):
    app = _metrics_app(monkeypatch)

    @app.get("/api/test/stream")
    def stream():
        def chunks():
            yield b"first"
            yield b"second"

        return StreamingResponse(chunks(), media_type="text/plain")

    with TestClient(app) as client:
        response = client.get("/api/test/stream")
        assert response.content == b"firstsecond"
        text = _metric_text(client)

    assert any(
        sample.labels["route"] == "/api/test/stream"
        and sample.labels.get("status_code") == "200"
        for sample in _samples(text, "geo_api_requests_total")
    )
    assert any(
        sample.labels["route"] == "/api/test/stream"
        for sample in _samples(text, "geo_api_request_duration_seconds_count")
    )


def test_unhandled_exception_is_reraised_after_recording():
    app = FastAPI()
    metrics = ApiMetrics()
    app.add_middleware(ApiMetricsMiddleware, metrics=metrics, excluded_paths=())

    @app.get("/api/test/explode")
    async def explode():
        raise RuntimeError("propagate")

    with TestClient(app, raise_server_exceptions=True) as client:
        with pytest.raises(RuntimeError):
            client.get("/api/test/explode")

    text = metrics.render().decode("utf-8")
    assert any(
        sample.labels["route"] == "/api/test/explode"
        and sample.labels["status_class"] == "other"
        and sample.labels["status_code"] == "none"
        for sample in _samples(text, "geo_api_requests_total")
    )
    assert any(
        sample.labels["reason"] == "unhandled"
        for sample in _samples(text, "geo_api_request_exceptions_total")
    )


def test_excluded_paths_are_not_recorded(monkeypatch):
    app = _metrics_app(monkeypatch)

    @app.get("/api/test/included")
    def included():
        return success({})

    with TestClient(app) as client:
        client.get("/api/health")
        client.get("/api/geo-monitoring/health")
        client.get("/docs")
        client.get("/openapi.json")
        client.get("/metrics", headers=AUTH)
        client.get("/api/test/included")
        text = _metric_text(client)

    routes = {
        sample.labels["route"] for sample in _samples(text, "geo_api_requests_total")
    }
    assert "/api/test/included" in routes
    assert not any(route in {"/metrics", "/docs", "/openapi.json"} for route in routes)
    assert not any("health" in route or "ready" in route for route in routes)


def test_metrics_disabled_returns_404(monkeypatch):
    app = _metrics_app(monkeypatch, enabled=False)
    with TestClient(app) as client:
        response = client.get("/metrics", headers=AUTH)
    assert response.status_code == 404


def test_metrics_requires_bearer_and_rejects_query_token(monkeypatch):
    app = _metrics_app(monkeypatch)
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 401
        assert (
            client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
        assert client.get(f"/metrics?token={TOKEN}").status_code == 401
        response = client.get("/metrics", headers=AUTH)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        list(text_string_to_metric_families(response.text))


def test_repeated_create_app_uses_isolated_metrics(monkeypatch):
    first = _metrics_app(monkeypatch)
    second = _metrics_app(monkeypatch)

    @first.get("/api/test/first-only")
    def first_only():
        return success({})

    @second.get("/api/test/second-only")
    def second_only():
        return success({})

    with TestClient(first) as client:
        client.get("/api/test/first-only")
        first_text = _metric_text(client)
    with TestClient(second) as client:
        client.get("/api/test/second-only")
        second_text = _metric_text(client)

    assert "first-only" in first_text
    assert "second-only" not in first_text
    assert "second-only" in second_text
    assert "first-only" not in second_text


def test_in_progress_gauge_returns_to_zero(monkeypatch):
    app = _metrics_app(monkeypatch)

    @app.get("/api/test/count")
    def count():
        return success({})

    with TestClient(app) as client:
        client.get("/api/test/count")
        text = _metric_text(client)

    values = [
        sample.value
        for sample in _samples(text, "geo_api_requests_in_progress")
        if sample.labels.get("method") == "GET"
    ]
    assert values == [0.0]


@pytest.mark.anyio
async def test_metrics_path_is_always_excluded():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    metrics = ApiMetrics()
    middleware = ApiMetricsMiddleware(app, metrics, excluded_paths=())
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/metrics",
        "headers": [],
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    await middleware(scope, receive, send)

    assert not list(_samples(metrics.render().decode(), "geo_api_requests_total"))


@pytest.mark.anyio
async def test_client_disconnect_is_recorded():
    async def app(scope, receive, send):
        await receive()

    metrics = ApiMetrics()
    middleware = ApiMetricsMiddleware(app, metrics, excluded_paths=())
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/test/disconnect",
        "headers": [],
    }
    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    await middleware(scope, receive, send)

    text = metrics.render().decode("utf-8")
    assert any(
        sample.labels["reason"] == "client_disconnect"
        for sample in _samples(text, "geo_api_request_exceptions_total")
    )


@pytest.mark.anyio
async def test_cancelled_request_is_recorded_and_reraised():
    async def app(scope, receive, send):
        raise asyncio.CancelledError()

    metrics = ApiMetrics()
    middleware = ApiMetricsMiddleware(app, metrics, excluded_paths=())
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/test/cancelled",
        "headers": [],
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    with pytest.raises(asyncio.CancelledError):
        await middleware(scope, receive, send)

    text = metrics.render().decode("utf-8")
    assert any(
        sample.labels["reason"] == "cancelled"
        for sample in _samples(text, "geo_api_request_exceptions_total")
    )
    assert any(
        sample.labels["route"] == "unmatched"
        and sample.labels["status_code"] == "none"
        for sample in _samples(text, "geo_api_requests_total")
    )


def test_api_metrics_rejects_unsupported_process_modes(monkeypatch):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "/tmp/shared")
    assert "PROMETHEUS_MULTIPROC_DIR" in (ApiMetrics.unsupported_reason() or "")
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR")
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    assert "multiple uvicorn workers" in (ApiMetrics.unsupported_reason() or "")
    monkeypatch.delenv("WEB_CONCURRENCY")
    monkeypatch.setattr("sys.argv", ["uvicorn", "app.main:app", "--workers", "2"])
    assert "multiple uvicorn workers" in (ApiMetrics.unsupported_reason() or "")


def test_dedicated_metrics_server_bearer_auth():
    metrics = ApiMetrics()
    metrics.requests.labels("GET", "/api/test", "2xx", "200").inc()
    server = MetricsHTTPServer(
        "127.0.0.1",
        0,
        metrics.registry,
        auth=lambda headers: check_metrics_auth(headers, TOKEN),
    )
    server.start()
    try:
        url = f"http://127.0.0.1:{server.bound_port}/metrics"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(url, timeout=5)
        assert exc.value.code == 401
        request = urllib.request.Request(url, headers=AUTH)
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = response.read().decode("utf-8")
            assert response.status == 200
            assert response.headers["Content-Type"].startswith("text/plain")
        assert "geo_api_requests_total" in payload
    finally:
        server.stop()
