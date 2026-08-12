"""作品引用追踪请求与响应 Schema。"""

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field, field_validator

from app.core.response import ResponseModel


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("字段不能为空")
    return stripped


class TrackedWorkCreateInput(BaseModel):
    """手动添加/导入复用的单条作品输入。"""

    title: str = Field(min_length=1, max_length=255)
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("title", "url")
    @classmethod
    def strip_required_fields(cls, value: str) -> str:
        return _strip_required(value)


class TrackedWorkBatchCreate(BaseModel):
    items: list[TrackedWorkCreateInput] = Field(min_length=1, max_length=100)


class CitationTrackingPeriod(BaseModel):
    start_at: str
    end_at: str


class CitationTrackingDataScope(CitationTrackingPeriod):
    timezone: str
    platform_codes: list[str]
    eligible_run_count: int
    eligible_observation_count: int
    fact_schema_versions: list[int]
    has_observation_data: bool
    has_citation_data: bool
    latest_collected_at: str | None = None


class CitationTrackingOverview(BaseModel):
    tracked_work_count: int
    cited_work_count: int
    citation_count: int
    citing_prompt_count: int


class SourcePerformanceItem(BaseModel):
    rank_no: int
    source_name: str
    source_domain: str
    normalized_domain: str
    source_type: str
    source_type_name: str
    source_type_label: str
    published_work_count: int
    cited_work_count: int
    citation_count: int


class CitationTrackingSummaryData(BaseModel):
    period: CitationTrackingPeriod
    data_scope: CitationTrackingDataScope
    overview: CitationTrackingOverview
    source_performance: list[SourcePerformanceItem]


class CitationTrackingRunData(BaseModel):
    run_id: int
    project_id: int
    status: str
    collection_ready: bool
    workflow_mode: str = "full"
    workflow_finalized_at: datetime | None = None
    analysis_status: str
    fact_integrity_status: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    attempt_count: int
    result: dict[str, Any] | None = None
    last_error: str | None = None
    skip_reason: str | None = None
    invalidated_at: datetime | None = None
    queued: bool = False


class WorkSource(BaseModel):
    domain: str
    name: str
    type: str
    type_name: str


class PlatformRead(BaseModel):
    platform_code: str
    platform_name: str
    base_platform: str
    base_platform_label: str
    endpoint_type: str | None = None
    endpoint_label: str | None = None
    logo_url: str | None = None


class WorkPlatformSummary(PlatformRead):
    citation_count: int


class CitingPromptPreview(BaseModel):
    prompt_id: int
    prompt_text: str


class WorkCitationSummary(BaseModel):
    is_cited: bool
    citation_count: int
    citing_prompt_count: int
    first_cited_at: str | None = None
    last_cited_at: str | None = None
    platforms: list[WorkPlatformSummary]
    citing_prompts_preview: list[CitingPromptPreview]
    remaining_prompt_count: int


class TrackedWorkRead(BaseModel):
    id: int
    title: str
    source_url: str
    normalized_url: str
    normalized_domain: str
    source_name: str
    source_type: str
    source_type_label: str
    source: WorkSource
    published_at: str | None = None
    published_at_source: str | None = None
    link_status: str
    link_status_label: str
    last_http_status: int | None = None
    last_checked_at: str | None = None
    created_at: str


class TrackedWorkListItem(TrackedWorkRead):
    citation_summary: WorkCitationSummary


class TrackedWorkCreatedItem(TrackedWorkRead):
    row_no: int
    work_id: int
    citation_summary: WorkCitationSummary


class TrackedWorkBatchResult(BaseModel):
    created_count: int
    items: list[TrackedWorkCreatedItem]
    link_check_queued: bool


class TrackedWorkImportResult(TrackedWorkBatchResult):
    file_name: str
    parsed_row_count: int


class TrackedWorkAliasRead(BaseModel):
    id: int
    alias_type: str
    url: str
    normalized_url: str
    discovered_at: str


class TrackedWorkDetail(TrackedWorkRead):
    resolved_url: str | None = None
    canonical_url: str | None = None
    check_error_code: str | None = None
    aliases: list[TrackedWorkAliasRead]
    citation_summary: WorkCitationSummary


class MatchedCitationRead(BaseModel):
    citation_id: int
    citation_no: int
    title: str | None = None
    url: str | None = None
    site_name: str | None = None
    quoted_text: str | None = None
    matched_alias_type: str


class MentionedBrandRead(BaseModel):
    brand_identity_id: int
    brand_name: str
    brand_role: str
    rank_no: int | None = None


class WorkCitationItem(BaseModel):
    observation_id: int
    answer_id: int
    run_id: int
    prompt_id: int
    prompt_text: str
    platform: PlatformRead
    collected_at: str
    matched_citations: list[MatchedCitationRead]
    mentioned_brands: list[MentionedBrandRead]


PageItem = TypeVar("PageItem")


class CitationTrackingPage(BaseModel, Generic[PageItem]):
    items: list[PageItem]
    total: int
    page: int
    page_size: int


class DeleteTrackedWorkResult(BaseModel):
    work_id: int
    deleted: bool


CitationTrackingSummaryResponse = ResponseModel[CitationTrackingSummaryData]
CitationTrackingRunResponse = ResponseModel[CitationTrackingRunData]
TrackedWorkBatchResponse = ResponseModel[TrackedWorkBatchResult]
TrackedWorkImportResponse = ResponseModel[TrackedWorkImportResult]
TrackedWorkListResponse = ResponseModel[CitationTrackingPage[TrackedWorkListItem]]
TrackedWorkDetailResponse = ResponseModel[TrackedWorkDetail]
WorkCitationListResponse = ResponseModel[CitationTrackingPage[WorkCitationItem]]
DeleteTrackedWorkResponse = ResponseModel[DeleteTrackedWorkResult]
