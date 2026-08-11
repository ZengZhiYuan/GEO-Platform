"""BusinessException 可选 data 经全局 handler 进入统一失败响应。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import BusinessException, register_exception_handlers


def _build_client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/conflict")
    def conflict() -> None:
        raise BusinessException(
            message="分析进行中",
            code=40948,
            status_code=409,
            data={"id": 1, "status": "pending"},
        )

    return TestClient(app, raise_server_exceptions=False)


def test_business_exception_data_in_response():
    client = _build_client()

    response = client.get("/conflict")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40948
    assert body["message"] == "分析进行中"
    assert body["data"]["id"] == 1
    assert body["data"]["status"] == "pending"
