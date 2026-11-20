"""业务异常与全局异常处理。

业务异常统一以 HTTP 200 返回，通过响应体的 code 字段表达错误，
与统一响应契约保持一致；参数校验错误返回 code=422，未捕获异常返回 code=500。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.response import fail

logger = logging.getLogger("app")


def _route_template(request: Request) -> str:
    route = request.scope.get("route")
    path = getattr(route, "path", None) if route is not None else None
    return path if isinstance(path, str) and path else "unmatched"


def _record_business_error(request: Request, code: int) -> None:
    """仅 HTTP 200 + 非零业务 code 计入业务错误；失败不影响异常处理。"""
    try:
        metrics = getattr(request.app.state, "api_metrics", None)
        if metrics is None:
            return
        metrics.record_business_error(
            method=request.method,
            route=_route_template(request),
            code=code,
        )
    except Exception:  # noqa: BLE001 - 指标失败不得改变业务响应
        logger.exception("business error metric recording failed")


class BusinessException(Exception):
    """业务异常。在 service / router 中主动抛出。"""

    # 构造业务异常，默认 HTTP 200 + 非零 code；可选 data 透传到统一失败响应
    def __init__(
        self,
        message: str = "business error",
        code: int = 1,
        status_code: int = 200,
        data: Any = None,
    ) -> None:
        self.message = message
        self.code = code
        self.status_code = status_code
        self.data = data
        super().__init__(message)


def _json_safe(value: Any) -> Any:
    """将校验错误细节转为可 JSON 序列化结构（处理 bytes、异常对象等）。"""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Exception):
        # Pydantic 校验器抛出的 ValueError 会出现在 ctx.error 中
        return str(value)
    return value


def register_exception_handlers(app: FastAPI) -> None:
    """注册全局异常处理器。"""

    # 将 BusinessException 转为统一 JSON 失败响应
    @app.exception_handler(BusinessException)
    async def business_exception_handler(
        request: Request, exc: BusinessException
    ) -> JSONResponse:
        if exc.status_code == 200:
            _record_business_error(request, exc.code)
        return JSONResponse(
            status_code=exc.status_code,
            content=fail(code=exc.code, message=exc.message, data=exc.data),
        )

    # 将 Pydantic 参数校验错误转为 code=422 响应
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        _record_business_error(request, 422)
        return JSONResponse(
            status_code=200,
            content=fail(
                code=422,
                message="参数校验失败",
                data=_json_safe(exc.errors()),
            ),
        )

    # 将 Starlette HTTP 异常转为统一失败响应
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        if exc.status_code == 200:
            _record_business_error(request, exc.status_code)
        return JSONResponse(
            status_code=exc.status_code,
            content=fail(code=exc.status_code, message=str(exc.detail)),
        )

    # 兜底处理未捕获异常，返回 500 并记录堆栈
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.exception("未处理异常: %s", exc)
        return JSONResponse(
            status_code=500,
            content=fail(code=500, message="服务器内部错误"),
        )
