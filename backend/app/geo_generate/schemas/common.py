"""生成域公共枚举与基础 Schema。"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BeforeValidator

from app.geo_generate.task_types import TASK_TYPES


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


class MaterialStatus(StrEnum):
    PENDING = "pending"
    PARSING = "parsing"
    READY = "ready"
    USED = "used"
    PARSE_FAILED = "parse_failed"
    DELETING = "deleting"
    DELETED = "deleted"
    DELETION_FAILED = "deletion_failed"


class KbTaskType(StrEnum):
    MATERIAL_VECTORIZE = "material_vectorize"
    KB_REBUILD = "kb_rebuild"
    KB_MANUAL = "kb_manual"
    COMPETITOR_VECTORIZE = "competitor_vectorize"


# 与 task_types.TASK_TYPES 对齐，防止枚举与常量漂移
assert frozenset(member.value for member in KbTaskType) == TASK_TYPES


class KbTaskStatus(StrEnum):
    PENDING = "pending"
    REBUILDING = "rebuilding"
    VECTORIZING = "vectorizing"
    SUCCESS = "success"
    FAILED = "failed"
