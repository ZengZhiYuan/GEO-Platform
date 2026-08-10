"""Structured JSON logging for API, worker and scheduler processes."""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
run_id_var: ContextVar[int | None] = ContextVar("run_id", default=None)
task_id_var: ContextVar[int | None] = ContextVar("task_id", default=None)
platform_code_var: ContextVar[str | None] = ContextVar("platform_code", default=None)

STRUCTURED_FIELDS = (
    "request_id",
    "run_id",
    "task_id",
    "platform_code",
    "duration_ms",
    "event",
    "from_status",
    "to_status",
    "error_category",
)

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
    re.compile(r"(api[_-]?key|secret|password|token)\s*[:=]\s*\S+", re.IGNORECASE),
)


# 生成新的请求追踪 ID（UUID hex）
def new_request_id() -> str:
    return uuid4().hex


# 脱敏日志中的 API Key、Bearer Token 等敏感信息
def redact_sensitive_text(value: str) -> str:
    sanitized = value
    for pattern in _SECRET_PATTERNS:
        sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


_STANDARD_LOGRECORD_ATTRS = frozenset(
    logging.LogRecord(
        name="",
        level=0,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    ).__dict__
)


class StructuredJsonFormatter(logging.Formatter):
    # 将 LogRecord 格式化为 JSON 行，自动注入上下文变量
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
            "request_id": getattr(record, "request_id", None) or request_id_var.get(),
            "run_id": getattr(record, "run_id", None) or run_id_var.get(),
            "task_id": getattr(record, "task_id", None) or task_id_var.get(),
            "platform_code": getattr(record, "platform_code", None) or platform_code_var.get(),
            "duration_ms": getattr(record, "duration_ms", None),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_LOGRECORD_ATTRS or key in payload or value is None:
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


# 初始化根日志器为结构化 JSON 输出
def configure_logging(*, level: int | str = logging.INFO) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredJsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    logging.captureWarnings(True)


# 记录实体状态迁移事件（如 run: pending -> collecting）
def log_state_transition(
    logger: logging.Logger,
    *,
    entity: str,
    entity_id: int | str,
    from_status: str,
    to_status: str,
    **extra: Any,
) -> None:
    logger.info(
        "%s %s transitioned %s -> %s",
        entity,
        entity_id,
        from_status,
        to_status,
        extra={
            "event": "state_transition",
            "from_status": from_status,
            "to_status": to_status,
            **extra,
        },
    )


# 记录外部 AI 平台 API 调用失败（含错误分类）
def log_external_api_error(
    logger: logging.Logger,
    *,
    platform_code: str,
    error_category: str,
    message: str,
    duration_ms: int | None = None,
    **extra: Any,
) -> None:
    logger.warning(
        "external api error platform=%s category=%s",
        platform_code,
        error_category,
        extra={
            "event": "external_api_error",
            "platform_code": platform_code,
            "error_category": error_category,
            "duration_ms": duration_ms,
            "detail": redact_sensitive_text(message),
            **extra,
        },
    )


# 记录 Worker 启动时已注册的 Dramatiq Actor 列表
def log_worker_startup(registered_actors: list[str]) -> None:
    logger = logging.getLogger("app.worker")
    logger.info(
        "worker actors registered",
        extra={
            "event": "worker_startup",
            "registered_actors": sorted(registered_actors),
        },
    )


# 记录调度器启动时的作业数量与轮询间隔
def log_scheduler_startup(*, job_count: int, poll_seconds: int, timezone_name: str) -> None:
    logger = logging.getLogger("app.scheduler")
    logger.info(
        "scheduler jobs loaded",
        extra={
            "event": "scheduler_startup",
            "job_count": job_count,
            "poll_seconds": poll_seconds,
            "timezone": timezone_name,
        },
    )
