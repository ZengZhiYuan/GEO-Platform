"""竞品信息输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator


class CompetitorCreate(BaseModel):
    brand_name: str = Field(min_length=1, max_length=255)
    aliases: list[str] = Field(default_factory=list)
    description: str | None = Field(default=None, max_length=500)
    url: AnyHttpUrl

    @field_validator("brand_name", mode="before")
    @classmethod
    def strip_brand_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("description", mode="before")
    @classmethod
    def strip_description(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class CompetitorUpdate(CompetitorCreate):
    pass


class CompetitorItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    brand_id: int
    competitor_kb_id: int
    brand_name: str
    aliases: list[str]
    description: str | None
    url: str | None
    content_hash: str
    vector_task_status: str | None
    created_at: datetime
    updated_at: datetime


class CompetitorDetail(CompetitorItem):
    pass


class CompetitorDeleted(BaseModel):
    brand_id: int
    competitor_kb_id: int
    deleted: bool


class CompetitorSyncItem(BaseModel):
    brand_id: int
    brand_name: str
    aliases: list[str]
    description: str | None
    url: str | None


class CompetitorSyncResult(BaseModel):
    created_count: int
    reactivated_count: int
    skipped_count: int
    items: list[CompetitorSyncItem]


class CompetitorAliasGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    url: AnyHttpUrl | None = None

    @field_validator("brand_name", mode="before")
    @classmethod
    def strip_brand_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("description", mode="before")
    @classmethod
    def strip_description(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class CompetitorAliasGenerateResult(BaseModel):
    aliases: list[str]
