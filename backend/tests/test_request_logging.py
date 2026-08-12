"""HTTP request parameter capture and redaction unit tests."""

from __future__ import annotations

import json
import logging
from typing import Annotated

import pytest
from fastapi import Depends, Form, HTTPException, Query, Request, UploadFile
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.logging import HTTP_REQUEST_LOG_FIELDS, HttpRequestJsonFormatter
from app.core.security import AuthContext, require_api_auth
from app.main import create_app
from app.core.request_logging import (
    capture_request_body,
    complete_request_snapshot,
)


class _FakeRoute:
    def __init__(self, path: str) -> None:
        self.path = path


class _SpyRequest(Request):
    """记录 body() 是否被调用，验证超限请求不会读取正文（P1 回归）。"""

    body_called = False

    async def body(self) -> bytes:
        type(self).body_called = True
        return await super().body()


def make_request(
    method, path, headers, body, query_string=b"", auto_content_length=True
):
    """构造最小 ASGI Request，预置已缓存的请求体。

    默认补 Content-Length 头（与真实客户端一致）；显式传了该头或
    auto_content_length=False 时保留原样，用于缺失/非法长度场景。
    """
    header_items = list(headers)
    if auto_content_length and not any(
        key.lower() == b"content-length" for key, _ in header_items
    ):
        header_items.append((b"content-length", str(len(body)).encode()))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query_string,
        "root_path": "",
        "headers": header_items,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    }
    request = Request(scope)
    request._body = body
    return request


@pytest.mark.anyio
async def test_capture_request_body_redacts_nested_and_free_text_secrets():
    secret = "sk-" + "testsecret"
    request = make_request(
        method="POST",
        path="/api/items/7",
        query_string=b"tag=a&tag=b&access_token=plain-secret",
        headers=[(b"content-type", b"application/json")],
        body=json.dumps(
            {"profile": {"password": "p", "name": f"Bearer {secret}"}}
        ).encode(),
    )

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset({"mobile"}),
    )

    assert snapshot.query_params == {
        "tag": ["a", "b"],
        "access_token": ["[REDACTED]"],
    }
    assert snapshot.body["profile"]["password"] == "[REDACTED]"
    assert secret not in json.dumps(snapshot.body)


@pytest.mark.anyio
async def test_capture_request_body_redacts_common_sensitive_name_variants():
    """camelCase / 连字符 / 全大写变体必须同样脱敏（P0 回归）。"""
    request = make_request(
        method="POST",
        path="/api/items",
        query_string=b"apiKey=q&access-key=k&privateKey=p",
        headers=[(b"content-type", b"application/json")],
        body=json.dumps(
            {
                "apiKey": "a",
                "access-key": "b",
                "privateKey": "c",
                "ApiKey": "d",
                "token": "e",
            }
        ).encode(),
    )

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.query_params == {
        "apiKey": ["[REDACTED]"],
        "access-key": ["[REDACTED]"],
        "privateKey": ["[REDACTED]"],
    }
    assert snapshot.body == {
        "apiKey": "[REDACTED]",
        "access-key": "[REDACTED]",
        "privateKey": "[REDACTED]",
        "ApiKey": "[REDACTED]",
        "token": "[REDACTED]",
    }


@pytest.mark.anyio
async def test_capture_request_body_redacts_acronym_and_uppercase_variants():
    """APIKey / xAPIKey / APIKEY / XAPIKEY 等缩写驼峰与全大写变体（P0 回归）。"""
    request = make_request(
        method="POST",
        path="/api/items",
        query_string=b"APIKey=q&xAPIKey=r&APIKEY=s",
        headers=[(b"content-type", b"application/json")],
        body=json.dumps(
            {
                "APIKey": "a",
                "xAPIKey": "b",
                "APIKEY": "c",
                "XAPIKEY": "d",
            }
        ).encode(),
    )

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.query_params == {
        "APIKey": ["[REDACTED]"],
        "xAPIKey": ["[REDACTED]"],
        "APIKEY": ["[REDACTED]"],
    }
    assert snapshot.body == {
        "APIKey": "[REDACTED]",
        "xAPIKey": "[REDACTED]",
        "APIKEY": "[REDACTED]",
        "XAPIKEY": "[REDACTED]",
    }


@pytest.mark.anyio
async def test_capture_request_body_redacts_variants_in_form():
    """表单字段的缩写驼峰 / 全大写变体同样脱敏（P0 回归）。"""
    request = make_request(
        method="POST",
        path="/api/items",
        headers=[(b"content-type", b"application/x-www-form-urlencoded")],
        body=b"APIKey=a&xAPIKey=b&APIKEY=c&title=t",
    )

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.body == {
        "APIKey": "[REDACTED]",
        "xAPIKey": "[REDACTED]",
        "APIKEY": "[REDACTED]",
        "title": "t",
    }


@pytest.mark.anyio
async def test_capture_request_body_skips_oversized_body_without_reading():
    """Content-Length 超过捕获上限时跳过正文解析，且不读取/缓存正文（P1 回归）。"""
    _SpyRequest.body_called = False
    request = _SpyRequest(
        make_request(
            method="POST",
            path="/api/items",
            headers=[
                (b"content-type", b"application/json"),
                (b"content-length", b"5000"),
            ],
            body=b"x" * 5000,
        ).scope
    )
    request._body = b"x" * 5000

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1000,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.body_type == "omitted"
    assert snapshot.body is None
    assert snapshot.files == []
    assert snapshot.query_params == {}
    assert _SpyRequest.body_called is False


@pytest.mark.anyio
async def test_capture_request_body_without_length_headers_records_none():
    """无 Content-Length 且无 Transfer-Encoding 的请求正文长度恒为 0
    （RFC 7230 §3.3.2），记录 none 且不读取正文（P1 契约回归）。"""
    _SpyRequest.body_called = False
    request = _SpyRequest(
        make_request(
            method="POST",
            path="/api/items",
            headers=[(b"content-type", b"text/plain")],
            body=b"x" * 5000,
            auto_content_length=False,
        ).scope
    )
    request._body = b"x" * 5000

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1000,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.body_type == "none"
    assert snapshot.body is None
    assert _SpyRequest.body_called is False


@pytest.mark.anyio
async def test_capture_request_body_skips_on_chunked_transfer_encoding():
    """分块传输无法从头部判定长度，保留 omitted 安全策略（P1 回归）。"""
    _SpyRequest.body_called = False
    request = _SpyRequest(
        make_request(
            method="POST",
            path="/api/items",
            headers=[
                (b"content-type", b"text/plain"),
                (b"transfer-encoding", b"chunked"),
            ],
            body=b"x" * 5000,
            auto_content_length=False,
        ).scope
    )
    request._body = b"x" * 5000

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1000,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.body_type == "omitted"
    assert snapshot.body is None
    assert _SpyRequest.body_called is False


@pytest.mark.anyio
async def test_capture_request_body_skips_on_invalid_content_length():
    """非法 Content-Length 不得完整读取正文（P1 回归）。"""
    _SpyRequest.body_called = False
    request = _SpyRequest(
        make_request(
            method="POST",
            path="/api/items",
            headers=[
                (b"content-type", b"text/plain"),
                (b"content-length", b"not-a-number"),
            ],
            body=b"x" * 10,
        ).scope
    )
    request._body = b"x" * 10

    snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1000,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.body_type == "omitted"
    assert snapshot.body is None
    assert _SpyRequest.body_called is False


@pytest.mark.anyio
async def test_capture_request_body_truncates_without_extra_metadata_fields():
    request = make_request(
        method="POST",
        path="/api/items",
        headers=[(b"content-type", b"text/plain")],
        body=b"x" * 40,
    )

    snapshot = await capture_request_body(
        request,
        max_body_chars=20,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )

    assert snapshot.body_type == "text"
    assert snapshot.body == "x" * 20 + "...[TRUNCATED]"
    assert not hasattr(snapshot, "body_truncated")


@pytest.mark.anyio
async def test_complete_request_snapshot_reads_route_and_path_params():
    request = make_request(
        method="GET",
        path="/api/items/7",
        headers=[],
        query_string=b"",
        body=b"",
    )
    request.scope["route"] = _FakeRoute("/api/items/{item_id}")
    request.scope["path_params"] = {"item_id": "7"}

    body_snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )
    snapshot = complete_request_snapshot(
        request, body_snapshot, sensitive_field_names=frozenset()
    )

    assert snapshot.route == "/api/items/{item_id}"
    assert snapshot.path_params == {"item_id": "7"}
    assert snapshot.body == body_snapshot.body
    assert snapshot.query_params == body_snapshot.query_params


@pytest.mark.anyio
async def test_complete_request_snapshot_redacts_sensitive_path_params():
    request = make_request(
        method="GET",
        path="/api/items/secret-value",
        headers=[],
        query_string=b"",
        body=b"",
    )
    request.scope["route"] = _FakeRoute("/api/items/{secret_id}")
    request.scope["path_params"] = {"secret_id": "super-secret-value"}

    body_snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )
    snapshot = complete_request_snapshot(
        request, body_snapshot, sensitive_field_names=frozenset()
    )

    assert snapshot.route == "/api/items/{secret_id}"
    assert snapshot.path_params == {"secret_id": "[REDACTED]"}


@pytest.mark.anyio
async def test_complete_request_snapshot_without_route_is_safe():
    request = make_request(
        method="GET",
        path="/api/not-found",
        headers=[],
        query_string=b"",
        body=b"",
    )

    body_snapshot = await capture_request_body(
        request,
        max_body_chars=20000,
        max_capture_bytes=1048576,
        sensitive_field_names=frozenset(),
    )
    snapshot = complete_request_snapshot(
        request, body_snapshot, sensitive_field_names=frozenset()
    )

    assert snapshot.route is None
    assert snapshot.path_params == {}


# ---------------------------------------------------------------------------
# 全局中间件集成测试：真实 create_app + TestClient + 捕获 app.http_request 日志
# ---------------------------------------------------------------------------


def only_payload(records: list[logging.LogRecord]) -> dict:
    """断言恰好一条日志，并以专用 formatter 输出为精确 JSON。"""
    assert len(records) == 1, f"expected one log record, got {len(records)}"
    return json.loads(HttpRequestJsonFormatter().format(records[0]))


@pytest.fixture
def request_log_client():
    app = create_app()

    @app.get("/api/_request-log/items/{item_id}")
    async def get_item(item_id: int, tag: list[str] = Query(default=[])) -> dict:
        return {"item_id": item_id, "tag": tag}

    @app.post("/api/_request-log/json")
    async def post_json(payload: dict) -> dict:
        return payload

    @app.put("/api/_request-log/form")
    async def put_form(
        title: Annotated[str, Form()], token: Annotated[str, Form()]
    ) -> dict:
        return {"title": title}

    @app.delete("/api/_request-log/items/{item_id}")
    async def delete_item(item_id: int, force: bool = False) -> dict:
        return {"item_id": item_id, "force": force}

    @app.patch("/api/_request-log/upload")
    async def patch_upload(
        note: Annotated[str, Form()], file: UploadFile
    ) -> dict:
        return {"note": note, "filename": file.filename}

    @app.post("/api/_request-log/raw")
    async def post_raw(request: Request) -> dict:
        body = await request.body()
        return {"len": len(body)}

    @app.get("/api/_request-log/authed")
    async def authed(
        _ctx: Annotated[AuthContext, Depends(require_api_auth)],
    ) -> dict:
        return {"ok": True}

    @app.get("/api/_request-log/forbidden")
    async def forbidden() -> dict:
        raise HTTPException(status_code=403, detail="forbidden")

    @app.get("/api/_request-log/boom")
    async def boom() -> dict:
        raise RuntimeError("boom")

    logger = logging.getLogger("app.http_request")
    original_handlers = list(logger.handlers)
    original_level = logger.level
    original_propagate = logger.propagate
    records: list[logging.LogRecord] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger.handlers.clear()
    logger.addHandler(_CaptureHandler())
    logger.setLevel(logging.INFO)
    logger.propagate = False

    with TestClient(app, raise_server_exceptions=False) as client:
        try:
            yield client, records
        finally:
            logger.handlers.clear()
            logger.handlers.extend(original_handlers)
            logger.setLevel(original_level)
            logger.propagate = original_propagate


def test_get_logs_path_and_repeated_query(request_log_client):
    client, records = request_log_client
    response = client.get(
        "/api/_request-log/items/7", params=[("tag", "a"), ("tag", "b")]
    )
    payload = only_payload(records)

    assert response.json() == {"item_id": 7, "tag": ["a", "b"]}
    assert response.headers["X-Request-ID"]
    assert response.headers["X-Response-Time-Ms"].isdigit()
    assert set(payload) == set(HTTP_REQUEST_LOG_FIELDS)
    assert payload["method"] == "GET"
    assert payload["path"] == "/api/_request-log/items/7"
    assert payload["route"] == "/api/_request-log/items/{item_id}"
    assert payload["path_params"] == {"item_id": "7"}
    assert payload["query_params"] == {"tag": ["a", "b"]}
    # 无正文 GET 不带 Content-Length，按协议正文长度为 0，契约应为 none
    assert payload["body_type"] == "none"
    assert payload["body"] is None


def test_post_logs_redacted_json_without_breaking_body_parsing(request_log_client):
    client, records = request_log_client
    response = client.post(
        "/api/_request-log/json",
        json={"name": "demo", "token": "never-log"},
    )
    payload = only_payload(records)

    assert response.json()["token"] == "never-log"
    assert payload["body_type"] == "json"
    assert payload["body"] == {"name": "demo", "token": "[REDACTED]"}
    assert "never-log" not in json.dumps(payload)
    assert set(payload) == set(HTTP_REQUEST_LOG_FIELDS)


def test_put_logs_redacted_form_without_breaking_form_parsing(request_log_client):
    client, records = request_log_client
    response = client.put(
        "/api/_request-log/form",
        data={"title": "t", "token": "form-token"},
    )
    payload = only_payload(records)

    assert response.json() == {"title": "t"}
    assert payload["body_type"] == "form"
    assert payload["body"] == {"title": "t", "token": "[REDACTED]"}
    assert "form-token" not in json.dumps(payload)


def test_delete_logs_empty_body_and_query(request_log_client):
    client, records = request_log_client
    response = client.delete("/api/_request-log/items/3?force=true")
    payload = only_payload(records)

    assert response.json() == {"item_id": 3, "force": True}
    assert payload["method"] == "DELETE"
    assert payload["path_params"] == {"item_id": "3"}
    assert payload["query_params"] == {"force": ["true"]}
    # 无正文 DELETE 不带 Content-Length，按协议正文长度为 0，契约应为 none
    assert payload["body_type"] == "none"
    assert payload["body"] is None


def test_patch_logs_multipart_metadata_only(request_log_client):
    client, records = request_log_client
    secret_bytes = b"private-binary-content"
    response = client.patch(
        "/api/_request-log/upload",
        data={"note": "hello"},
        files={"file": ("a.txt", secret_bytes, "text/plain")},
    )
    payload = only_payload(records)

    assert response.json() == {"note": "hello", "filename": "a.txt"}
    assert payload["body_type"] == "multipart"
    assert payload["body"] == {"note": "hello"}
    assert payload["files"] == [
        {
            "field_name": "file",
            "filename": "a.txt",
            "content_type": "text/plain",
            "size_bytes": len(secret_bytes),
        }
    ]
    assert "private-binary" not in json.dumps(payload)
    assert set(payload) == set(HTTP_REQUEST_LOG_FIELDS)


def test_invalid_json_is_logged_without_echoing_raw_body(request_log_client):
    client, records = request_log_client
    response = client.post(
        "/api/_request-log/json",
        content=b"{not-json",
        headers={"content-type": "application/json"},
    )
    payload = only_payload(records)

    # 项目契约：参数校验失败返回 HTTP 200，包体内 code=422
    assert response.status_code == 200
    assert response.json()["code"] == 422
    assert payload["body_type"] == "invalid_json"
    assert payload["body"] is None
    assert "not-json" not in json.dumps(payload)


def test_non_api_path_with_api_prefix_is_not_logged(request_log_client):
    """/api-not-a-route 以 /api 开头但非 API 路径，不得记录（P1 回归）。"""
    client, records = request_log_client
    response = client.get("/api-not-a-route", params={"value": "checked"})

    assert response.status_code == 404
    assert records == []


def test_404_logged_with_null_route(request_log_client):
    client, records = request_log_client
    response = client.get("/api/_request-log/not-exist")
    payload = only_payload(records)

    assert response.status_code == 404
    assert payload["route"] is None
    assert payload["path_params"] == {}
    assert payload["status_code"] == 404


def test_500_logged_with_default_status_code(request_log_client):
    client, records = request_log_client
    response = client.get("/api/_request-log/boom")
    payload = only_payload(records)

    assert response.status_code == 500
    assert payload["status_code"] == 500


def test_401_logged_with_status_code(monkeypatch, request_log_client):
    """鉴权依赖拒绝（401）也必须记录，且不泄露 token（P2 补测）。"""
    import app.core.security as security_module

    client, records = request_log_client
    monkeypatch.setattr(security_module, "get_settings", lambda: settings)
    monkeypatch.setattr(settings, "API_AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "lookup_api_auth_token", lambda _token: None)

    response = client.get(
        "/api/_request-log/authed",
        headers={"Authorization": "Bearer super-secret-token"},
    )
    payload = only_payload(records)

    assert response.status_code == 401
    assert payload["status_code"] == 401
    assert "super-secret-token" not in json.dumps(payload)


def test_403_logged_with_status_code(request_log_client):
    """业务禁止（403）必须按实际状态码记录（P2 补测）。"""
    client, records = request_log_client
    response = client.get("/api/_request-log/forbidden")
    payload = only_payload(records)

    assert response.status_code == 403
    assert payload["status_code"] == 403


def test_oversized_request_body_skipped_but_route_receives_full_body(
    monkeypatch, request_log_client
):
    client, records = request_log_client
    monkeypatch.setattr(settings, "HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES", 100)
    body = b"y" * 500
    response = client.post(
        "/api/_request-log/raw",
        content=body,
        headers={"content-type": "text/plain"},
    )
    payload = only_payload(records)

    assert response.json() == {"len": 500}
    assert payload["body_type"] == "omitted"
    assert payload["body"] is None
    assert payload["files"] == []


def test_long_body_truncated_in_log_but_route_receives_full_body(
    monkeypatch, request_log_client
):
    client, records = request_log_client
    monkeypatch.setattr(settings, "HTTP_REQUEST_LOG_MAX_BODY_CHARS", 20)
    response = client.post(
        "/api/_request-log/raw",
        content=b"x" * 40,
        headers={"content-type": "text/plain"},
    )
    payload = only_payload(records)

    assert response.json() == {"len": 40}
    assert payload["body_type"] == "text"
    assert payload["body"] == "x" * 20 + "...[TRUNCATED]"


def test_disabled_switch_skips_logging_but_keeps_tracing_headers(
    monkeypatch, request_log_client
):
    client, records = request_log_client
    monkeypatch.setattr(settings, "HTTP_REQUEST_LOG_ENABLED", False)
    response = client.get("/api/_request-log/items/1")

    assert response.status_code == 200
    assert "X-Request-ID" in response.headers
    assert "X-Response-Time-Ms" in response.headers
    assert records == []


def test_broken_logging_handler_does_not_break_response(request_log_client):
    client, records = request_log_client
    logger = logging.getLogger("app.http_request")
    original_handlers = list(logger.handlers)

    class _BoomHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            raise RuntimeError("handler boom")

    logger.handlers.clear()
    logger.addHandler(_BoomHandler())
    try:
        response = client.post("/api/_request-log/json", json={"name": "demo"})
    finally:
        logger.handlers.clear()
        logger.handlers.extend(original_handlers)

    assert response.status_code == 200
    assert response.json() == {"name": "demo"}
    assert "X-Request-ID" in response.headers


def test_log_http_request_failure_is_suppressed(monkeypatch, request_log_client):
    import app.main as main_module

    client, records = request_log_client

    def _boom(_payload):
        raise RuntimeError("log boom")

    monkeypatch.setattr(main_module, "log_http_request", _boom)
    response = client.post("/api/_request-log/json", json={"name": "demo"})

    assert response.status_code == 200
    assert response.json() == {"name": "demo"}


def test_options_docs_and_openapi_are_not_logged(request_log_client):
    client, records = request_log_client

    options_response = client.options("/api/_request-log/json")
    assert options_response.status_code in {200, 405}
    assert records == []

    docs_response = client.get("/docs")
    assert docs_response.status_code == 200
    assert records == []

    openapi_response = client.get("/openapi.json")
    assert openapi_response.status_code == 200
    assert records == []
