"""Worker 失败摘要 JSON 构造 / 投影 / 旧文本兼容。"""

from __future__ import annotations

from typing import Any, Final, Literal, get_args

from app.core.logging import redact_sensitive_text

ERROR_SUMMARY_MESSAGE_MAX: Final[int] = 500
ERROR_SUMMARY_DETAIL_MAX: Final[int] = 1000

ErrorSummaryStage = Literal[
    "dispatch",
    "claim",
    "context",
    "llm",
    "persist",
    "pipeline",
]

ERROR_SUMMARY_STAGES: Final[frozenset[str]] = frozenset(get_args(ErrorSummaryStage))


def _truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len]


def build_error_summary(
    *,
    message: str,
    detail: str | None = None,
    stage: str | None = None,
    exc: BaseException | None = None,
) -> dict[str, Any]:
    """构造固定四键 error_summary；message/detail 先脱敏再截断。"""
    if not message or not message.strip():
        raise ValueError("error_summary.message 不能为空")

    safe_message = _truncate(redact_sensitive_text(message), ERROR_SUMMARY_MESSAGE_MAX)
    exc_type = type(exc).__name__ if exc is not None else None

    if detail is None and exc is not None:
        redacted_exc = redact_sensitive_text(str(exc))
        detail = f"{exc_type}: {redacted_exc}"

    safe_detail: str | None = None
    if detail is not None:
        safe_detail = _truncate(redact_sensitive_text(detail), ERROR_SUMMARY_DETAIL_MAX)

    return {
        "message": safe_message,
        "detail": safe_detail,
        "stage": stage,
        "exc_type": exc_type,
    }


def project_error_summary_message(value: Any) -> str | None:
    """对外只投影 message 字符串；兼容未迁完的纯文本。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        message = value.get("message")
        if isinstance(message, str):
            return message
        return None
    return None


def legacy_text_to_error_summary(text: str | None) -> dict[str, Any] | None:
    """旧 TEXT 失败摘要 → JSON 四键对象；空/空白保持 None。"""
    if text is None:
        return None
    if not text.strip():
        return None
    return {
        "message": _truncate(redact_sensitive_text(text), ERROR_SUMMARY_MESSAGE_MAX),
        "detail": None,
        "stage": None,
        "exc_type": None,
    }
