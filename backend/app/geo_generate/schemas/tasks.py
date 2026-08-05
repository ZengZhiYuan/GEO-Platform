"""统一处理任务列表/详情出站 Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.geo_generate.schemas.common import KbTaskStatus, KbTaskType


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
