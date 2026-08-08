"""生成文章工作台查询与编辑 API 的输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ArticleStatus(StrEnum):
    PENDING = "pending"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"


class OptimizationPlatform(BaseModel):
    platform_code: str
    platform_name: str


class OptimizationIssueItem(BaseModel):
    id: int
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int | None
    core_keyword: str | None
    contains_brand: bool
    priority: str
    optimization_reason: str
    analyzed_at: datetime
    optimization_platforms: list[OptimizationPlatform]


class OptimizationAnalysisMeta(BaseModel):
    id: int
    period_start: datetime
    period_end: datetime
    monitor_run_ids: list[int]
    analyzed_range_count: int


class OptimizationIssuesResponse(BaseModel):
    analysis: OptimizationAnalysisMeta | None
    issues: list[OptimizationIssueItem]
    total: int


class OptimizationAnalysisRunResponse(BaseModel):
    """人工重跑 POST 成功响应 data。"""

    id: int
    status: str
    period_start: datetime
    period_end: datetime


class ArticleListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str | None
    status: ArticleStatus
    # 快照 JSON 原样透传，内部结构由候选接口 TODO 确定
    publication_source: dict[str, Any]
    adapted_platform: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class ArticleDetail(BaseModel):
    """编辑回显专用：仅标题与正文；列表展示字段与选题/配置快照不在此暴露。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str | None
    content_markdown: str | None
    status: ArticleStatus
    updated_at: datetime


class ArticleContentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    content_markdown: str = Field(min_length=1)

    @field_validator("title", "content_markdown", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value
