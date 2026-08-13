"""统一处理任务列表/详情与 AI 归纳受理 Schema。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.geo_generate.tasks.task_types import TASK_TYPES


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


class KbTaskListItem(BaseModel):
    """列表出站：不得包含 source_material_ids / input_hash（SPEC §12.1）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    brand_id: int
    task_type: KbTaskType
    trigger_type: str
    trigger_id: int | None
    status: KbTaskStatus
    retry_count: int
    error_message: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class KbTaskDetail(KbTaskListItem):
    """详情出站：在列表投影上增加输入快照字段（SPEC §12.2）。"""

    source_material_ids: list[int]
    input_hash: str


class AiSummaryCreate(BaseModel):
    material_ids: list[int] = Field(min_length=1)


class AiSummaryAccepted(BaseModel):
    task_id: int
    status: KbTaskStatus
    source_material_ids: list[int]
    accepted: bool
