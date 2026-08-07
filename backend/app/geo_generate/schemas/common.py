"""生成域公共枚举与基础 Schema。"""

from __future__ import annotations

from enum import StrEnum

from app.geo_generate.task_types import TASK_TYPES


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
