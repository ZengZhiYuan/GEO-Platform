"""作品引用追踪请求与响应 Schema。"""

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Annotated, Generic, Literal, TypeVar
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.response import ResponseModel
from app.core.timezone import to_store

# strptime 的 %H/%M 对单个数字宽容，这里先按格式严格要求 HH 两位零填充
_PUBLISHED_AT_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?$")
_PUBLISHED_AT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def parse_published_at_text(value: str) -> datetime:
    """解析导入/手工发稿时间：两种字符串格式，naive 按上海时区解释，返回 UTC aware。

    非法格式或空白抛 ValueError，消息提示支持的两种格式。
    """
    stripped = value.strip()
    if not stripped:
        raise ValueError("发稿时间为空")
    if not _PUBLISHED_AT_PATTERN.fullmatch(stripped):
        raise ValueError("发稿时间格式应为 yyyy-MM-dd HH:mm 或 yyyy-MM-dd HH:mm:ss")
    for fmt in _PUBLISHED_AT_FORMATS:
        try:
            parsed = datetime.strptime(stripped, fmt)
        except ValueError:
            continue
        return to_store(parsed.replace(tzinfo=_SHANGHAI_TZ))
    raise ValueError("发稿时间格式应为 yyyy-MM-dd HH:mm 或 yyyy-MM-dd HH:mm:ss")


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("字段不能为空")
    return stripped


class TrackedWorkCreateInput(BaseModel):
    """手动添加/导入复用的单条作品输入。"""

    title: str = Field(min_length=1)
    url: str = Field(min_length=1, max_length=2048)
    author: str | None = None
    published_at: str | None = None
    # 导入链路内部透传已解析的 UTC aware 时间；exclude 保证不出现在 OpenAPI
    published_at_utc: datetime | None = Field(default=None, exclude=True)

    @field_validator("title", "url")
    @classmethod
    def strip_required_fields(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("author")
    @classmethod
    def strip_optional_author(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("published_at")
    @classmethod
    def validate_published_at(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parse_published_at_text(value)  # 格式校验，非法抛 ValueError → FastAPI 422
        return value


@dataclass(frozen=True, slots=True)
class TrackedWorkImportRow:
    """文件解析链保留的原始数据行；row_no 是 Excel 物理行号（表头为第 1 行）。"""

    row_no: int
    title: str
    url: str
    author: str = ""
    # 已由 parse_published_at_text 解析为 UTC aware
    published_at: datetime | None = None


class TrackedWorkBatchCreate(BaseModel):
    items: list[TrackedWorkCreateInput] = Field(min_length=1, max_length=100)


class TrackedWorkBatchStatusRequest(BaseModel):
    """批量状态查询请求；返回顺序与 ``work_ids`` 一致。"""

    model_config = ConfigDict(extra="forbid")
    work_ids: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=100)


class TrackedWorkBatchStatusItem(BaseModel):
    """批量接口的轻量作品状态；刻意只暴露四个字段。

    不复用 ``TrackedWorkRead`` 再裁剪字段，避免基础响应扩展时意外泄露引用统计、
    投影状态或时间字段。
    """

    work_id: int
    title: str
    url: str
    link_status: Literal["checking", "normal", "invalid", "unknown"]


class TrackedWorkBatchStatusData(BaseModel):
    items: list[TrackedWorkBatchStatusItem]


class TrackedWorkUrlUpdateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_id: int = Field(ge=1)
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def strip_url(cls, value: str) -> str:
        return _strip_required(value)


class TrackedWorkBatchUrlUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[TrackedWorkUrlUpdateItem] = Field(min_length=1, max_length=100)


class TrackedWorkBatchUrlUpdateData(BaseModel):
    updated_count: int
    items: list[TrackedWorkBatchStatusItem]
    link_check_queued: bool
    projection_pending_count: int


class CitationTrackingPeriod(BaseModel):
    start_at: str
    end_at: str


class CitationQueryScope(BaseModel):
    """项目级共享引用统计范围（设计 §7.1）；引用指标的唯一范围权威来源。

    ``calculated_period`` 为 ``unavailable`` 时为 ``null``；``reason`` 仅在非完整
    或不可用时非空。``requested_period`` 始终为调用方请求区间。
    作品库存不受范围影响；期间追踪作品数按 requested_period 的 created_at 统计。
    """

    requested_period: CitationTrackingPeriod
    calculated_period: CitationTrackingPeriod | None
    status: Literal["complete", "partial", "unavailable"]
    is_complete: bool
    reason: str | None
    calculated_through: str | None


class CitationTrackingDataScope(CitationTrackingPeriod):
    timezone: str
    platform_codes: list[str]
    eligible_run_count: int
    eligible_observation_count: int
    fact_schema_versions: list[int]
    has_observation_data: bool
    has_citation_data: bool
    actual_has_citation_data: bool
    latest_collected_at: str | None = None
    # 投影读路径新增的水位字段（写/读开关关闭时为 None，不参与序列化）
    projection_status: str | None = None
    projection_version: int | None = None
    projection_updated_at: str | None = None
    calculated_through: str | None = None
    has_stale_projection: bool | None = None


class CitationTrackingOverview(BaseModel):
    tracked_work_count: int
    period_tracked_work_count: int = Field(
        description="按请求区间 [start_at, end_at) 的 created_at 统计当前未删除追踪作品数；不受平台筛选或引用投影水位影响"
    )
    # 范围统计：unavailable 时统一为 null，绝不伪装为零；库存计数不受影响
    cited_work_count: int | None
    actual_cited_work_count: int | None
    citation_count: int | None
    actual_citation_count: int | None
    citing_prompt_count: int | None
    actual_citing_prompt_count: int | None


class SourcePerformanceItem(BaseModel):
    rank_no: int
    source_name: str
    source_domain: str
    normalized_domain: str
    source_type: str
    source_type_name: str
    source_type_label: str
    published_work_count: int
    # 信源排行中属于请求范围的计数在 unavailable 时同样可空
    cited_work_count: int | None
    actual_cited_work_count: int | None
    citation_count: int | None
    actual_citation_count: int | None


class CitationTrackingSummaryData(BaseModel):
    period: CitationTrackingPeriod
    data_scope: CitationTrackingDataScope
    overview: CitationTrackingOverview
    source_performance: list[SourcePerformanceItem]
    query_scope: CitationQueryScope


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
    actual_citation_count: int


class CitingPromptPreview(BaseModel):
    prompt_id: int
    prompt_text: str


class WorkCitationSummary(BaseModel):
    citation_count: int
    actual_citation_count: int
    citing_prompt_count: int
    actual_citing_prompt_count: int
    first_cited_at: str | None = None
    last_cited_at: str | None = None
    actual_first_cited_at: str | None = None
    actual_last_cited_at: str | None = None
    platforms: list[WorkPlatformSummary]
    citing_prompts_preview: list[CitingPromptPreview]
    actual_citing_prompts_preview: list[CitingPromptPreview]
    remaining_prompt_count: int
    actual_remaining_prompt_count: int


class WorkDetailCitationSummary(BaseModel):
    """作品详情引用汇总：与列表摘要分离。

    范围统计去掉 ``citation_count``，新增全历史 ``citation_days``：该作品被引用
    次数不为 0 的去重自然日总和（按项目时区折算），不受请求时间与平台筛选影响。
    """

    citing_prompt_count: int
    actual_citing_prompt_count: int
    first_cited_at: str | None = None
    last_cited_at: str | None = None
    actual_first_cited_at: str | None = None
    actual_last_cited_at: str | None = None
    platforms: list[WorkPlatformSummary]
    citing_prompts_preview: list[CitingPromptPreview]
    actual_citing_prompts_preview: list[CitingPromptPreview]
    remaining_prompt_count: int
    actual_remaining_prompt_count: int
    citation_days: int
    actual_citation_days: int


class TrackedWorkRead(BaseModel):
    id: int
    title: str
    source_url: str
    normalized_url: str
    normalized_domain: str
    source_name: str
    author: str | None = None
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


class WorkProjectionRead(BaseModel):
    """作品级投影读状态（设计 §13.1）。

    ``is_complete`` 只表达本次查询范围是否全部落在可信覆盖内；作品自身
    ``status`` 表达处理状态（processing/stale/failed/failed_stale/completed）。
    ``window_start_at`` 是当前请求窗口起点，不替代 ``coverage_start_at``。
    """

    status: str
    operation: str
    has_snapshot: bool
    is_current: bool
    is_complete: bool
    window_start_at: str | None = None
    coverage_start_at: str | None = None
    coverage_through_at: str | None = None
    requested_at: str | None = None
    completed_at: str | None = None
    projected_event_count: int | None = None
    error_code: str | None = None


class TrackedWorkListItem(TrackedWorkRead):
    citation_summary: WorkCitationSummary | None
    projection: WorkProjectionRead | None = None
    # allow_partial=true 且查询越界时返回实际计算区间；未计算则为 null
    calculated_period: CitationTrackingPeriod | None = None


class TrackedWorkCreatedItem(TrackedWorkRead):
    row_no: int
    work_id: int
    # 投影启用时每个 item 返回 projection.status=processing（新请求尚未执行）
    projection: WorkProjectionRead | None = None


class TrackedWorkBatchResult(BaseModel):
    created_count: int
    items: list[TrackedWorkCreatedItem]
    link_check_queued: bool
    projection_pending_count: int = 0


class TrackedWorkImportSkippedItem(BaseModel):
    """导入成功侧跳过的重复行；row_no 是原始 Excel 物理行号。"""

    row_no: int
    title: str
    url: str
    reason: str
    message: str
    duplicate_of_row_no: int | None = None
    existing_work_id: int | None = None


class TrackedWorkImportResult(TrackedWorkBatchResult):
    file_name: str
    parsed_row_count: int
    unique_row_count: int
    skipped_count: int
    skipped_items: list[TrackedWorkImportSkippedItem]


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
    citation_summary: WorkDetailCitationSummary | None
    projection: WorkProjectionRead | None = None
    calculated_period: CitationTrackingPeriod | None = None
    query_scope: CitationQueryScope


class MatchedCitationRead(BaseModel):
    citation_id: int
    citation_no: int
    title: str | None = None
    url: str | None = None
    site_name: str | None = None
    quoted_text: str | None = None
    # 原始来源事实标记：true=正文实际引用，false=仅参考
    is_citation: bool
    # submitted/redirect/canonical=原 URL 别名匹配；title=小红书标题命中，
    # 不代表新增 URL 别名，数据库 alias_type 仍只保存前三种。
    matched_alias_type: str = Field(
        description=(
            "submitted/redirect/canonical：URL 别名匹配；"
            "title：小红书整理后标题命中（不是 URL 别名）"
        )
    )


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
    # 业务时间语义（投影读路径 / 补录晚到审计）
    monitoring_at: str | None = None
    source_collected_at: str | None = None
    is_late_arrival: bool = False
    matched_citations: list[MatchedCitationRead]
    mentioned_brands: list[MentionedBrandRead]


PageItem = TypeVar("PageItem")


class CitationTrackingPage(BaseModel, Generic[PageItem]):
    items: list[PageItem]
    total: int
    page: int
    page_size: int
    query_scope: CitationQueryScope


class DeleteTrackedWorkResult(BaseModel):
    work_id: int
    deleted: bool


class WorkCitationTrendItem(BaseModel):
    date: str
    citation_count: int
    citing_prompt_count: int
    matched_citation_count: int
    actual_citation_count: int
    actual_citing_prompt_count: int
    actual_matched_citation_count: int


class WorkCitationTrendData(BaseModel):
    work_id: int
    period: CitationTrackingPeriod
    timezone: str
    # 作品级投影读状态（覆盖 Run 水位）；原 run 级 version/updated_at 不再单独暴露
    projection: WorkProjectionRead
    items: list[WorkCitationTrendItem]
    query_scope: CitationQueryScope


class WorkCitationEvidencePage(CitationTrackingPage[WorkCitationItem]):
    """证据分页保持精确事实行，并携带作品 coverage 状态与共享范围（设计 §13.2/§7.4）。"""

    projection: WorkProjectionRead | None = None
    # 证据范围总数在 unavailable 时为 null；库存总数保持 int（作品列表分页）
    total: int | None
    # 整个查询范围的实际引用回答数（不是当前页数量），unavailable 时为 null
    actual_total: int | None = None


CitationTrackingSummaryResponse = ResponseModel[CitationTrackingSummaryData]
TrackedWorkBatchResponse = ResponseModel[TrackedWorkBatchResult]
TrackedWorkBatchStatusResponse = ResponseModel[TrackedWorkBatchStatusData]
TrackedWorkBatchUrlUpdateResponse = ResponseModel[TrackedWorkBatchUrlUpdateData]
TrackedWorkImportResponse = ResponseModel[TrackedWorkImportResult]
TrackedWorkListResponse = ResponseModel[CitationTrackingPage[TrackedWorkListItem]]
TrackedWorkDetailResponse = ResponseModel[TrackedWorkDetail]
WorkCitationListResponse = ResponseModel[WorkCitationEvidencePage]
WorkCitationTrendResponse = ResponseModel[WorkCitationTrendData]
TrackedWorkRetryResponse = ResponseModel[WorkProjectionRead]
DeleteTrackedWorkResponse = ResponseModel[DeleteTrackedWorkResult]
