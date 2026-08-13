"""生成域跨域 API 投影 Schema：失败摘要。"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator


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


# 三表 error_summary（库内 JSON）→ API 响应 str|None 的唯一投影类型。
# 凡对外暴露失败摘要字段，必须使用本类型，禁止直接塞入原始 dict。
ErrorSummaryApi = Annotated[
    str | None,
    BeforeValidator(project_error_summary_message),
]
