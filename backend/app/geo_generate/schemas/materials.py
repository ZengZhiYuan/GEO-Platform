"""素材输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator

from app.geo_generate.schemas.common import MaterialStatus


class MaterialCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    material_type: Literal["txt", "markdown", "pdf", "doc", "docx"]
    file_size_bytes: int = Field(ge=0)
    oss_id: str = Field(min_length=1, max_length=128)
    source_url: AnyHttpUrl | None = None

    @field_validator("name", "oss_id", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


class MaterialListItem(BaseModel):
    """列表出站：含 oss_id；不含 parsed_content / content_hash / source_url。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    brand_id: int
    name: str
    material_type: str
    file_size_bytes: int
    oss_id: str | None
    status: MaterialStatus
    error_message: str | None
    parsed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MaterialDetail(MaterialListItem):
    source_url: str | None
    parsed_content: str | None
    content_hash: str | None


class MaterialDeletionAccepted(BaseModel):
    material_id: int
    status: MaterialStatus
    task_id: int | None
    accepted: bool
