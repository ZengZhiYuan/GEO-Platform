"""生成文章工作台查询与编辑 API 的输入输出 Schema。"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.geo_generate.schemas.common import ErrorSummaryApi


class ArticleStatus(StrEnum):
    PENDING = "pending"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"


AnalysisRunStatus = Literal["none", "pending", "running", "succeeded", "failed"]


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
    analysis_run_status: AnalysisRunStatus


class OptimizationAnalysisRunResponse(BaseModel):
    """人工重跑 POST 成功响应 data。"""

    id: int
    status: str
    period_start: datetime
    period_end: datetime


class SkeletonAnalysisRunResponse(BaseModel):
    """骨架分析人工触发 POST 成功响应 data。"""

    id: int
    status: str
    window_start: datetime
    window_end: datetime
    source_count: int
    url_total: int
    combo_total: int
    combo_succeeded: int
    combo_skipped: int
    combo_failed: int
    initialization_elapsed_ms: int
    error_message: ErrorSummaryApi = None


class SkeletonWeekConfigPushResponse(BaseModel):
    """手动触发骨架周配置推送成功响应 data（本次推送记录摘要）。

    失败不返回本结构：接口以业务异常返回，``data`` 同字段形态便于前端复用。
    成功时 ``status`` 恒为 ``succeeded``。
    """

    record_id: int
    run_id: int
    project_id: int
    week_start: date
    status: str
    http_status: int | None = None
    business_code: int | None = None
    response_summary: str | None = None
    error_message: str | None = None


class ArticleTypeRef(BaseModel):
    """文章类型引用：name=中文展示名，type=稳定业务编码。"""

    name: str
    type: str


class ArticleListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str | None
    status: ArticleStatus
    # 快照 JSON 原样透传，内部结构由候选接口 TODO 确定
    publication_source: dict[str, Any]
    adapted_platform: list[dict[str, Any]]
    # 文章类型（体裁）：ORM 存为 {article_type_code, article_type_name}，对外归一为 {name, type}
    article_type: ArticleTypeRef | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("article_type", mode="before")
    @classmethod
    def _map_article_type(cls, value: object) -> object:
        if isinstance(value, dict):
            # 生产结构：{article_type_code, article_type_name} -> {name, type}
            if "article_type_code" in value or "article_type_name" in value:
                return {
                    "name": value.get("article_type_name"),
                    "type": value.get("article_type_code"),
                }
            # 兼容旧/测试结构：{code, name} -> {name, type}
            if "code" in value or "name" in value:
                return {
                    "name": value.get("name"),
                    "type": value.get("code"),
                }
            # 已经是目标结构（name/type）或未知空结构，原样或省略
            if "name" in value or "type" in value:
                return value
            return None
        return value


class ArticleDetail(BaseModel):
    """编辑回显：标题/正文 + 当前有效配图 oss_ids；完整 image 快照不暴露。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str | None
    content_markdown: str | None
    status: ArticleStatus
    updated_at: datetime
    oss_ids: list[str]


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


def _validate_id_list(value: list[int], *, field: str) -> list[int]:
    if len(value) != len(set(value)):
        raise ValueError(f"{field} 不得重复")
    if any(v <= 0 for v in value):
        raise ValueError(f"{field} 必须为正整数")
    return value


class ArticleConfigCandidatesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    optimization_analysis_id: int = Field(gt=0)
    optimization_issue_ids: list[int] = Field(min_length=1, max_length=5)

    @field_validator("optimization_issue_ids")
    @classmethod
    def _check_issue_ids(cls, value: list[int]) -> list[int]:
        return _validate_id_list(value, field="optimization_issue_ids")


class PublicationPlatformCandidate(BaseModel):
    platform_code: str
    platform_name: str


class PublicationArticleType(BaseModel):
    article_type_code: str
    article_type_name: str


class PublicationSourceCandidate(BaseModel):
    source_id: str
    source_name: str
    source_category_code: str
    source_category_name: str
    adapted_platforms: list[PublicationPlatformCandidate]
    article_types: list[PublicationArticleType]


class ArticleConfigCandidatesResult(BaseModel):
    optimization_analysis_id: int
    optimization_issue_ids: list[int]
    publication_sources: list[PublicationSourceCandidate]


class ArticleCreateConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publication_source_id: str = Field(min_length=1)
    article_type_code: str = Field(min_length=1)
    image_ids: list[int] = Field(default_factory=list)

    @field_validator("publication_source_id", "article_type_code", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("image_ids")
    @classmethod
    def _check_image_ids(cls, value: list[int]) -> list[int]:
        return _validate_id_list(value, field="image_ids")


class ArticleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    optimization_analysis_id: int = Field(gt=0)
    optimization_issue_ids: list[int] = Field(min_length=1, max_length=5)
    articles: list[ArticleCreateConfig] = Field(min_length=1, max_length=5)

    @field_validator("optimization_issue_ids")
    @classmethod
    def _check_issue_ids(cls, value: list[int]) -> list[int]:
        return _validate_id_list(value, field="optimization_issue_ids")


class ArticleCreatedItem(BaseModel):
    id: int
    status: ArticleStatus
    created_at: datetime


class ArticleCreateResult(BaseModel):
    items: list[ArticleCreatedItem]
    total: int


class ArticleDeleted(BaseModel):
    article_id: int
    deleted: bool
