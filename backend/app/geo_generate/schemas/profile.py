"""品牌形象输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BrandProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_name: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=500)
    # 键必填可为 null；非 null 时 trim 后长度 1–128（空串不得当作 null）
    logo_oss_id: str | None = Field(min_length=1, max_length=128)

    @field_validator("brand_name", "description", "logo_oss_id", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


class BrandProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    brand_id: int
    project_id: int
    brand_name: str
    description: str | None
    logo_oss_id: str | None
    updated_at: datetime
