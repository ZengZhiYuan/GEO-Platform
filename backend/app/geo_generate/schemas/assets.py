"""图片分组、统一图片与链接输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def validate_image_name(value: str) -> str:
    normalized = value.strip()
    if Path(normalized).suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
        raise PydanticCustomError("invalid_image_name", "仅支持 JPG、PNG、WebP")
    return normalized


class ImageGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    sort_order: int = 0

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


class ImageGroupItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    sort_order: int
    created_at: datetime
    updated_at: datetime


class ImageGroupDeleted(BaseModel):
    deleted: bool
    group_id: int


class ImageFileItem(BaseModel):
    oss_id: str = Field(min_length=1, max_length=128)
    file_name: str = Field(min_length=1, max_length=255)

    @field_validator("oss_id", mode="before")
    @classmethod
    def strip_oss_id(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("file_name")
    @classmethod
    def check_file_name(cls, value: str) -> str:
        return validate_image_name(value)


class ImageCreate(BaseModel):
    brand_id: int = Field(ge=1)
    group_id: int | None = Field(default=None, ge=1)
    fileList: list[ImageFileItem] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def reject_duplicate_oss_ids(self) -> ImageCreate:
        oss_ids = [item.oss_id for item in self.fileList]
        if len(oss_ids) != len(set(oss_ids)):
            raise PydanticCustomError(
                "duplicate_oss_id", "fileList 中 oss_id 不得重复"
            )
        return self


class ImageCreateSuccessItem(BaseModel):
    oss_id: str
    image_id: int
    file_name: str


class ImageCreateFailedItem(BaseModel):
    oss_id: str
    code: int
    message: str


class ImageCreateResult(BaseModel):
    items: list[ImageCreateSuccessItem]
    failed: list[ImageCreateFailedItem]


class ImageListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    brand_id: int
    group_id: int | None
    file_name: str
    description: str | None
    oss_id: str
    sort_order: int
    created_at: datetime
    updated_at: datetime


class ImageDetail(ImageListItem):
    pass


class ImageDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_id: int = Field(ge=1)
    image_ids: list[int] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def reject_duplicate_ids(self) -> ImageDelete:
        if len(self.image_ids) != len(set(self.image_ids)):
            raise PydanticCustomError("duplicate_image_ids", "image_ids 不得重复")
        return self


class ImageDeleteResult(BaseModel):
    deleted: bool
    deleted_count: int


class LinkCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    url: AnyHttpUrl

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


class LinkItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    brand_id: int
    name: str
    url: str
    created_at: datetime
    updated_at: datetime


class LinkDetail(LinkItem):
    pass


class LinkDeleted(BaseModel):
    link_id: int
    deleted: bool
