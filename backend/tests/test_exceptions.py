"""全局异常处理：校验错误响应必须可 JSON 序列化。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.exceptions import register_exception_handlers


class _EchoBody(BaseModel):
    name: str


def _build_client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/echo")
    def echo(body: _EchoBody) -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False)


def test_validation_error_with_non_json_body_returns_422_not_500():
    """非 JSON body 触发校验失败时，不得因 errors().input=bytes 二次崩溃成 500。"""
    client = _build_client()

    response = client.post(
        "/echo",
        content=b"page=1&page_size=10&status=ready",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 422
    assert body["message"] == "参数校验失败"
    assert isinstance(body["data"], list)
    assert body["data"]
    # input 原为 bytes，序列化后应为字符串
    assert isinstance(body["data"][0].get("input"), str)
