"""AI 应用监测请求与响应 Schema。"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.geo_monitoring.agents.schemas import VALID_AI_QUESTION_PROMPT_TYPES
from app.geo_monitoring.analysis.public_metrics import (
    CompetitorMetricCode,
    PublicMetricCode,
)

T = TypeVar("T")

# 品牌级情感汇总标签（ObservationBrand.sentiment_label；不可用时为 NULL）
SentimentLabel = Literal["positive", "neutral", "negative", "mixed"]


# 去除首尾空白并校验非空字符串。
def _strip_required(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("不能为空")
    return value


# 去除可选字符串首尾空白，空串转为 None。
def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    ARCHIVED = "archived"


class BrandType(StrEnum):
    TARGET = "target"
    COMPETITOR = "competitor"
    CANDIDATE = "candidate"


class EntityStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class AliasMatchMode(StrEnum):
    EXACT = "exact"
    CONTAINS = "contains"
    CONTEXT = "context"


class PromptSetStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class RunStatus(StrEnum):
    PENDING = "pending"
    COLLECTING = "collecting"
    ANALYZING = "analyzing"
    REPORTING = "reporting"
    COMPLETED = "completed"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    CANCELLED = "cancelled"


class QueryTaskStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CollectionSource(StrEnum):
    OFFICIAL = "official"
    AIDSO = "aidso"
    MOLIZHISHU = "molizhishu"


class PlatformEndpointType(StrEnum):
    WEB = "web"
    APP = "app"


class RunCreateCollectionSource(StrEnum):
    OFFICIAL = "official"
    MOLIZHISHU = "molizhishu"


PROVIDER_SCREENSHOT_VALUES = frozenset({0, 1, 2})


class ProjectCreate(BaseModel):
    project_name: str = Field(max_length=100)
    industry: str = Field(default="文旅演艺", max_length=100)
    description: str | None = None
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    official_domain: str | None = Field(default=None, max_length=255)
    report_title: str | None = Field(default=None, max_length=255)
    report_subtitle: str | None = Field(default=None, max_length=500)

    @field_validator("project_name", "industry", "timezone")
    @classmethod
    # 校验并规范化必填字符串字段。
    def strip_required(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator(
        "description",
        "official_domain",
        "report_title",
        "report_subtitle",
    )
    @classmethod
    # 规范化可选字符串字段。
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class ProjectUpdate(BaseModel):
    project_name: str | None = Field(default=None, max_length=100)
    industry: str | None = Field(default=None, max_length=100)
    description: str | None = None
    timezone: str | None = Field(default=None, max_length=64)
    status: ProjectStatus | None = None
    official_domain: str | None = Field(default=None, max_length=255)
    report_title: str | None = Field(default=None, max_length=255)
    report_subtitle: str | None = Field(default=None, max_length=500)

    @field_validator("project_name", "industry", "timezone")
    @classmethod
    # 更新时若提供则校验并规范化必填字段。
    def strip_required_when_present(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator(
        "description",
        "official_domain",
        "report_title",
        "report_subtitle",
    )
    @classmethod
    # 更新时规范化可选字符串字段。
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_name: str
    industry: str
    description: str | None
    timezone: str
    status: str
    official_domain: str | None
    report_title: str | None
    report_subtitle: str | None
    default_platform_codes: list[str] = Field(default_factory=list)
    monitoring_paused: bool = False
    created_at: datetime
    updated_at: datetime


class ProjectOptionRead(BaseModel):
    id: int
    project_name: str
    status: str
    monitoring_paused: bool = False


class ProjectOverviewLatestRunRead(BaseModel):
    run_id: int
    run_no: str
    status: str
    collection_status: str
    analysis_status: str
    completed_at: datetime | None = None


class ProjectOverviewCompetitorRead(BaseModel):
    brand_id: int
    brand_name: str


class ProjectOverviewPlatformEndpointRead(BaseModel):
    platform_code: str
    platform_name: str
    base_platform: str
    endpoint_type: PlatformEndpointType
    endpoint_label: str
    logo_url: str | None = None
    enabled: bool


class ProjectOverviewBadgeRead(BaseModel):
    code: str
    label: str


class ProjectOverviewItemRead(BaseModel):
    id: int
    project_name: str
    industry: str
    status: str
    monitoring_paused: bool = False
    target_brand_name: str | None = None
    brand_word_count: int = 0
    brand_words: list[str] = Field(default_factory=list)
    competitor_count: int = 0
    competitors: list[ProjectOverviewCompetitorRead] = Field(default_factory=list)
    question_count: int = 0
    platform_count: int = 0
    endpoint_count: int = 0
    selected_platform_codes: list[str] = Field(default_factory=list)
    platform_endpoints: list[ProjectOverviewPlatformEndpointRead] = Field(
        default_factory=list
    )
    homepage_badges: list[ProjectOverviewBadgeRead] = Field(default_factory=list)
    latest_run: ProjectOverviewLatestRunRead | None = None
    last_updated_at: datetime
    updated_at: datetime


class ProjectDeleteCheckRead(BaseModel):
    project_id: int
    run_count: int = 0
    report_count: int = 0
    schedule_count: int = 0
    can_delete: bool = True
    blocking_reasons: list[str] = Field(default_factory=list)


class BrandCreate(BaseModel):
    brand_name: str = Field(max_length=255)
    brand_type: BrandType = BrandType.COMPETITOR
    official_domain: str | None = Field(default=None, max_length=255)
    description: str | None = None
    status: EntityStatus = EntityStatus.ACTIVE

    @field_validator("brand_name")
    @classmethod
    # 校验并规范化品牌名称。
    def strip_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("official_domain", "description")
    @classmethod
    # 规范化品牌可选字符串字段。
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class BrandUpdate(BaseModel):
    brand_name: str | None = Field(default=None, max_length=255)
    brand_type: BrandType | None = None
    official_domain: str | None = Field(default=None, max_length=255)
    description: str | None = None
    status: EntityStatus | None = None

    @field_validator("brand_name")
    @classmethod
    # 更新时若提供则校验并规范化品牌名称。
    def strip_name(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator("official_domain", "description")
    @classmethod
    # 更新时规范化品牌可选字符串字段。
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class BrandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    brand_name: str
    brand_type: str
    official_domain: str | None
    description: str | None
    status: str
    created_at: datetime
    updated_at: datetime


class BrandAliasCreate(BaseModel):
    alias_name: str = Field(max_length=255)
    match_mode: AliasMatchMode = AliasMatchMode.CONTAINS
    is_ambiguous: bool = False
    context_keywords: list[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("alias_name")
    @classmethod
    # 校验并规范化别名名称。
    def strip_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("context_keywords")
    @classmethod
    # 去重并去除上下文关键词首尾空白。
    def normalize_keywords(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class BrandAliasUpdate(BaseModel):
    alias_name: str | None = Field(default=None, max_length=255)
    match_mode: AliasMatchMode | None = None
    is_ambiguous: bool | None = None
    context_keywords: list[str] | None = None
    enabled: bool | None = None

    @field_validator("alias_name")
    @classmethod
    # 更新时若提供则校验并规范化别名名称。
    def strip_name(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator("context_keywords")
    @classmethod
    # 更新时去重并规范化上下文关键词列表。
    def normalize_keywords(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class BrandAliasOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    brand_id: int
    alias_name: str
    match_mode: str
    is_ambiguous: bool
    context_keywords: list[str]
    enabled: bool
    created_at: datetime
    updated_at: datetime


class PromptSetCreate(BaseModel):
    set_name: str = Field(max_length=100)
    version_no: str = Field(max_length=50)

    @field_validator("set_name", "version_no")
    @classmethod
    # 校验并规范化 Prompt 集名称与版本号。
    def strip_required(cls, value: str) -> str:
        return _strip_required(value)


class PromptSetUpdate(BaseModel):
    set_name: str | None = Field(default=None, max_length=100)

    @field_validator("set_name")
    @classmethod
    # 更新时若提供则校验并规范化 Prompt 集名称。
    def strip_name(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None


class PromptSetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    set_name: str
    version_no: str
    status: str
    prompt_count: int
    checksum: str | None
    activated_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PromptCreate(BaseModel):
    prompt_code: str = Field(max_length=64)
    prompt_text: str
    prompt_type: str = Field(default="generic", max_length=50)
    scene_tag: str | None = Field(default=None, max_length=100)
    core_keyword_id: int | None = Field(default=None, ge=1)
    enabled: bool = True
    sort_order: int = 0

    @field_validator("prompt_code", "prompt_text", "prompt_type")
    @classmethod
    # 校验并规范化 Prompt 必填字段。
    def strip_required(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("scene_tag")
    @classmethod
    # 规范化 Prompt 场景标签。
    def strip_scene(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class PromptUpdate(BaseModel):
    prompt_code: str | None = Field(default=None, max_length=64)
    prompt_text: str | None = None
    prompt_type: str | None = Field(default=None, max_length=50)
    scene_tag: str | None = Field(default=None, max_length=100)
    core_keyword_id: int | None = Field(default=None, ge=1)
    enabled: bool | None = None
    sort_order: int | None = None

    @field_validator("prompt_code", "prompt_text", "prompt_type")
    @classmethod
    # 更新时若提供则校验并规范化 Prompt 必填字段。
    def strip_required_when_present(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator("scene_tag")
    @classmethod
    # 更新时规范化 Prompt 场景标签。
    def strip_scene(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class PromptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    prompt_set_id: int
    prompt_code: str
    prompt_text: str
    prompt_type: str
    scene_tag: str | None
    contains_brand: bool
    core_keyword_id: int | None = None
    enabled: bool
    sort_order: int
    content_hash: str | None
    created_at: datetime
    updated_at: datetime


class AIPlatformUpdate(BaseModel):
    platform_name: str | None = Field(default=None, max_length=100)
    adapter_type: str | None = Field(default=None, max_length=50)
    base_url: str | None = Field(default=None, max_length=500)
    model_name: str | None = Field(default=None, max_length=255)
    search_enabled: bool | None = None
    citation_supported: bool | None = None
    max_concurrency: int | None = Field(default=None, gt=0)
    timeout_seconds: int | None = Field(default=None, gt=0)
    enabled: bool | None = None
    extra_config: dict[str, Any] | None = None

    @field_validator("platform_name", "adapter_type")
    @classmethod
    # 更新时若提供则校验并规范化平台名称与适配器类型。
    def strip_required_when_present(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator("base_url", "model_name")
    @classmethod
    # 更新时规范化平台 URL 与模型名称。
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class AIPlatformOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    platform_code: str
    platform_name: str
    adapter_type: str
    base_url: str | None
    model_name: str | None
    search_enabled: bool
    citation_supported: bool
    max_concurrency: int
    timeout_seconds: int
    enabled: bool
    extra_config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class PlatformEndpointOut(BaseModel):
    platform_code: str
    platform_name: str
    base_platform: str
    base_platform_label: str
    endpoint_type: PlatformEndpointType
    endpoint_label: str
    logo_url: str | None = None
    thinking_mode: str | None = None
    enabled: bool
    adapter_type: str
    search_enabled: bool
    citation_supported: bool


class PlatformEndpointGroupOut(BaseModel):
    base_platform: str
    base_platform_label: str
    endpoints: list[PlatformEndpointOut]


class PlatformEndpointsOut(BaseModel):
    groups: list[PlatformEndpointGroupOut]


class PromptTypeOut(BaseModel):
    code: str
    label: str
    compatible_values: list[str]


class PromptTypesOut(BaseModel):
    items: list[PromptTypeOut]


class SourceTypeOut(BaseModel):
    code: str
    label: str


class SourceTypeStorageMappingOut(BaseModel):
    storage_value: str
    display_code: str
    display_label: str


class SourceTypesOut(BaseModel):
    items: list[SourceTypeOut]
    storage_mappings: list[SourceTypeStorageMappingOut]


class MolizhishuRegionOut(BaseModel):
    province: str
    region_code: str


class MolizhishuRegionsOut(BaseModel):
    items: list[MolizhishuRegionOut]


class BenchmarkMetricsOut(BaseModel):
    mention_rate: str
    mention_count: int
    average_rank: str
    top1_rate: str
    share_of_voice: str


class MarketPositionThresholdOut(BaseModel):
    code: str
    label: str
    min_mention_rate: str


class BenchmarkIndustryOut(BaseModel):
    industry: str
    metrics: BenchmarkMetricsOut
    market_position_thresholds: list[MarketPositionThresholdOut]


class BenchmarkListOut(BaseModel):
    sample_source: str
    industries: list[BenchmarkIndustryOut]


class BenchmarkDetailOut(BaseModel):
    sample_source: str
    industry: str
    metrics: BenchmarkMetricsOut
    market_position_thresholds: list[MarketPositionThresholdOut]


class EvaluationTagItemOut(BaseModel):
    tag: str
    count: int
    share_rate: str | None = None


class EvaluationTagClusterMethod(StrEnum):
    RULE = "rule"
    LLM = "llm"
    AUTO = "auto"


class EvaluationTagsOut(BaseModel):
    run_id: int | None = None
    prompt_id: int
    cluster_method: str
    answer_count: int
    items: list[EvaluationTagItemOut] = Field(default_factory=list)
    total: int
    data_scope: Any | None = None


class AiBrandWordsGenerateIn(BaseModel):
    brand_name: str = Field(min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=100)
    official_domain: str | None = Field(default=None, max_length=255)
    limit: int = Field(default=10, ge=1, le=50)
    enable_thinking: bool = Field(
        default=False,
        description="是否开启模型深度思考，默认不开启；开启后响应时间会显著增加",
    )

    @field_validator("brand_name", mode="before")
    @classmethod
    def strip_brand_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("category", "official_domain")
    @classmethod
    def strip_optional_fields(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class AiBrandWordsGenerateOut(BaseModel):
    brand_words: list[str]
    generation_method: str = Field(
        description="llm 表示 Agent LLM 生成；rule_fallback 表示规则兜底"
    )


class AiCompetitorsGenerateIn(BaseModel):
    brand_name: str = Field(min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=100)
    region: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=5, ge=1, le=20)
    enable_thinking: bool = Field(
        default=False,
        description="是否开启模型深度思考，默认不开启；开启后响应时间会显著增加",
    )

    @field_validator("brand_name", mode="before")
    @classmethod
    def strip_brand_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("category", "region")
    @classmethod
    def strip_optional_fields(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class AiCompetitorCandidateOut(BaseModel):
    brand_name: str
    competitor_words: list[str]
    official_domain: str | None = None


class AiCompetitorsGenerateOut(BaseModel):
    competitors: list[AiCompetitorCandidateOut]
    generation_method: str = Field(
        description="固定为 llm，竞品生成不再提供规则兜底"
    )


class AiQuestionsGenerateIn(BaseModel):
    brand_name: str = Field(default="", max_length=255)
    region: str | None = Field(default=None, max_length=100)
    industry: str = Field(default="文旅演艺", max_length=100)
    competitors: list[str] = Field(default_factory=list, max_length=20)
    is_use_model: bool = Field(default=True, description="是否使用 geo_prompt_library 模板参考")
    limit: int = Field(default=2, ge=1, le=10)
    enable_thinking: bool = Field(
        default=False,
        description="是否开启模型深度思考，默认不开启；开启后响应时间会显著增加",
    )
    prompt_type: str | None = Field(
        default=None,
        max_length=64,
        description="指定单一问题意图；为空时生成全部五类意图",
    )
    core_keywords: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="核心词列表；为空时由模型归纳；非空时必须配合 prompt_type",
    )

    @field_validator("brand_name", mode="before")
    @classmethod
    def strip_brand_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("region")
    @classmethod
    def strip_region(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("industry")
    @classmethod
    def strip_industry(cls, value: str) -> str:
        cleaned = value.strip()
        return cleaned or "文旅演艺"

    @field_validator("competitors")
    @classmethod
    def normalize_competitors(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            cleaned = item.strip()
            if not cleaned:
                continue
            if len(cleaned) > 100:
                raise ValueError("单项长度不能超过 100")
            normalized.append(cleaned)
        return list(dict.fromkeys(normalized))

    @field_validator("core_keywords")
    @classmethod
    def normalize_core_keywords(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            if not isinstance(item, str):
                continue
            cleaned = item.strip()
            if not cleaned:
                continue
            if len(cleaned) > 100:
                raise ValueError("单项长度不能超过 100")
            normalized.append(cleaned)
        return list(dict.fromkeys(normalized))

    @model_validator(mode="after")
    def validate_questions_payload(self) -> "AiQuestionsGenerateIn":
        if not self.brand_name.strip():
            raise PydanticCustomError("brand_name_required", "brand_name 不能为空")
        if not self.competitors:
            raise PydanticCustomError(
                "competitors_required", "competitors 不能为空"
            )
        if self.prompt_type is not None:
            if self.prompt_type not in VALID_AI_QUESTION_PROMPT_TYPES:
                raise PydanticCustomError(
                    "prompt_type_invalid",
                    "prompt_type 必须是 "
                    "brand_sentiment|brand_info|category_sentiment|"
                    "competitor_comparison|category_recommendation 之一",
                )
        elif self.core_keywords:
            raise PydanticCustomError(
                "core_keywords_requires_prompt_type",
                "指定 core_keywords 时必须同时指定 prompt_type",
            )
        return self


class AiGeneratedQuestionOut(BaseModel):
    prompt_text: str
    prompt_type: str
    core_keyword: str | None = None


class AiQuestionItemOut(BaseModel):
    sequence: int = Field(ge=1)
    prompt_text: str


class AiCoreKeywordGroupOut(BaseModel):
    core_keyword: str
    questions: list[AiQuestionItemOut] = Field(default_factory=list)


class AiQuestionGroupOut(BaseModel):
    prompt_type: str
    prompt_type_label: str
    core_keywords: list[AiCoreKeywordGroupOut] = Field(default_factory=list)


class AiQuestionsGenerateOut(BaseModel):
    groups: list[AiQuestionGroupOut] = Field(default_factory=list)
    generation_method: str = Field(
        description="llm 表示 Agent LLM 生成；rule_fallback 表示规则兜底"
    )


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: int = Field(ge=1)
    prompt_set_id: int | None = Field(default=None, ge=1)
    platform_codes: list[str] | None = None
    collection_source: RunCreateCollectionSource = RunCreateCollectionSource.MOLIZHISHU
    provider_mode_by_platform: dict[str, str] = Field(default_factory=dict)
    provider_screenshot: StrictInt = 0
    region_code: str | None = None
    provider_callback_url: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def apply_molizhishu_default_screenshot(self) -> "RunCreate":
        if (
            self.collection_source == RunCreateCollectionSource.MOLIZHISHU
            and "provider_screenshot" not in self.model_fields_set
        ):
            from app.core.config import settings

            # 用 object.__setattr__ 回填默认值，避免普通赋值把 provider_screenshot 写入
            # model_fields_set，保证「客户端是否显式传值」信号在服务层 _resolve_run_provider_screenshot
            # 中仍可区分（显式 > 项目值 > 全局默认三级优先级）。
            object.__setattr__(
                self, "provider_screenshot", settings.MOLIZHISHU_DEFAULT_SCREENSHOT
            )
        return self

    @field_validator("platform_codes")
    @classmethod
    # 去重并校验平台编码列表非空。
    def normalize_platform_codes(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = list(dict.fromkeys(code.strip() for code in value if code.strip()))
        if not normalized:
            raise ValueError("platform_codes 不能为空")
        return normalized

    @field_validator("provider_mode_by_platform")
    @classmethod
    def normalize_provider_mode_by_platform(
        cls, value: dict[str, str]
    ) -> dict[str, str]:
        return {code.strip(): mode.strip() for code, mode in value.items() if code.strip()}

    @field_validator("provider_screenshot")
    @classmethod
    def validate_provider_screenshot(cls, value: int) -> int:
        if isinstance(value, bool):
            raise ValueError("provider_screenshot 必须为整数 0、1 或 2")
        if value not in PROVIDER_SCREENSHOT_VALUES:
            raise ValueError("provider_screenshot 只允许 0、1 或 2")
        return value

    @field_validator("region_code")
    @classmethod
    def validate_region_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("region_code 不能为空")
        return normalized

    @field_validator("provider_callback_url")
    @classmethod
    def validate_provider_callback_url(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @model_validator(mode="after")
    def validate_provider_mode_by_platform(self) -> "RunCreate":
        if not self.provider_mode_by_platform:
            return self

        if self.platform_codes is not None:
            configured = set(self.provider_mode_by_platform)
            outside_request = configured - set(self.platform_codes)
            if outside_request:
                raise PydanticCustomError(
                    "provider_platform_outside_request",
                    "provider_mode_by_platform 只能配置本次 platform_codes 内的平台",
                )

        if self.collection_source != RunCreateCollectionSource.MOLIZHISHU:
            raise PydanticCustomError(
                "provider_mode_requires_molizhishu",
                "provider_mode_by_platform 仅适用于 collection_source=molizhishu",
            )

        return self

    @model_validator(mode="after")
    def validate_molizhishu_provider_options(self) -> "RunCreate":
        if self.collection_source != RunCreateCollectionSource.MOLIZHISHU:
            if self.provider_mode_by_platform:
                raise PydanticCustomError(
                    "provider_mode_requires_molizhishu",
                    "provider_mode_by_platform 仅适用于 collection_source=molizhishu",
                )
            if self.provider_screenshot != 0:
                raise PydanticCustomError(
                    "provider_screenshot_requires_molizhishu",
                    "provider_screenshot 仅适用于 collection_source=molizhishu",
                )
            if self.region_code is not None:
                raise PydanticCustomError(
                    "region_code_requires_molizhishu",
                    "region_code 仅适用于 collection_source=molizhishu",
                )
            if self.provider_callback_url is not None:
                raise PydanticCustomError(
                    "provider_callback_requires_molizhishu",
                    "provider_callback_url 仅适用于 collection_source=molizhishu",
                )
        return self


class MonitorRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_no: str
    project_id: int
    prompt_set_id: int
    prompt_set_version: str
    trigger_type: str
    triggered_by: int | None = None
    status: str
    collection_status: str
    analysis_status: str
    report_status: str
    collection_source: str = "molizhishu"
    aidso_thinking_enabled_by_platform: dict[str, bool] = Field(default_factory=dict)
    provider_mode_by_platform: dict[str, str] = Field(default_factory=dict)
    provider_screenshot: int = 0
    region_code: str | None = None
    provider_callback_url: str | None = None
    platform_codes: list[str]
    expected_query_count: int
    total_tasks: int = 0
    succeeded_tasks: int = 0
    failed_tasks: int = 0
    cancelled_tasks: int = 0
    success_query_count: int
    failed_query_count: int
    valid_answer_count: int
    data_completeness_rate: Decimal
    result_json: dict | None
    error_message: str | None
    error_summary: str | None = None
    started_at: datetime | None
    completed_at: datetime | None = None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RunDetailRead(MonitorRunOut):
    """运行详情，包含任务计数与进度摘要。"""

    progress_rate: Decimal = Decimal("0")


class RunProgressOut(BaseModel):
    """采集进度轻量出参：仅暴露状态与采集完成率，供前端轮询。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    collection_status: str
    analysis_status: str
    # 采集完成率 = 终态任务/总任务，与 GET /runs/{run_id} 详情 progress_rate 同口径；
    # 由 service 计算后通过 model_copy(update=...) 写入，非直接映射 data_completeness_rate。
    progress_rate: Decimal = Decimal("0")


class QueryTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    prompt_id: int
    platform_code: str
    idempotency_key: str
    status: str
    key_slot: int | None
    retry_count: int
    attempt_count: int = 0
    max_attempts: int = 3
    request_json: dict | None
    response_http_status: int | None
    error_code: str | None
    error_message: str | None
    last_error_code: str | None = None
    last_error_message: str | None = None
    provider_request_id: str | None = None
    provider_name: str | None = None
    provider_task_id: str | None = None
    provider_subtask_id: str | None = None
    provider_platform_code: str | None = None
    provider_mode: str | None = None
    provider_status: str | None = None
    provider_error_message: str | None = None
    provider_batch_id: int | None = None
    latency_ms: int | None
    queued_at: datetime | None = None
    started_at: datetime | None
    completed_at: datetime | None = None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CitationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    answer_id: int
    citation_no: int
    title: str | None
    url: str | None
    domain: str | None
    source_type: str | None
    # 枚举中文描述；仅 source_type 有值时由展示字典填充
    source_type_name: str | None = None
    quoted_text: str | None
    site_name: str | None = None
    icon_url: str | None = None
    is_citation: bool = True

    @model_validator(mode="after")
    def fill_source_type_name(self) -> "CitationRead":
        if self.source_type_name is not None:
            return self
        if not (self.source_type and self.source_type.strip()):
            return self
        from app.geo_monitoring.services.metadata import resolve_display_source_type

        _, self.source_type_name = resolve_display_source_type(self.source_type)
        return self


class BrandResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    answer_id: int
    brand_id: int | None = None
    # Provider-only 品牌才返回；配置品牌保持 null，避免与 brand_id 双写。
    brand_identity_id: int | None = None
    is_mentioned: bool
    mention_count: int
    first_position: int | None
    sentiment: str | None
    context_json: dict[str, Any]


class AnswerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    # 兼容字段：Cutover 后等于 Observation 12 位 ID（与 id 同值）。
    answer_id: int | None = None
    # Observation 读路径无 QueryTask；legacy Answer 写入仍可能带 task_id。
    task_id: int | None = None
    platform_code: str
    prompt_id: int
    raw_text: str
    normalized_text: str | None
    model_name: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int | None
    collected_at: datetime
    page_screenshot_url: str | None = None
    provider_sentiment: str | None = None
    citations: list[CitationRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def fill_answer_id(self) -> "AnswerRead":
        if self.answer_id is None:
            self.answer_id = self.id
        return self


class AnswerDetailRead(AnswerRead):
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    reasoning_text: str | None = None
    reasoning_summary: str | None = None
    reasoning_content: str | None = None
    search_keywords: list[str] = Field(default_factory=list)
    raw_response_safe: dict[str, Any] | None = None
    brand_results: list[BrandResultRead] = Field(default_factory=list)


class AnswerCreate(BaseModel):
    task_id: int = Field(ge=1)
    platform_code: str = Field(min_length=1, max_length=32)
    prompt_id: int = Field(ge=1)
    raw_text: str
    normalized_text: str | None = None
    model_name: str | None = Field(default=None, max_length=255)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    raw_response_json: dict[str, Any] | None = None

    @field_validator("raw_text")
    @classmethod
    # 校验并规范化回答原始文本非空。
    def strip_raw_text(cls, value: str) -> str:
        return _strip_required(value)


class MisfirePolicy(StrEnum):
    FIRE_ONCE = "fire_once"
    IGNORE = "ignore"


class ScheduleCreate(BaseModel):
    name: str = Field(max_length=100)
    cron_expr: str = Field(max_length=100)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    enabled: bool = True
    misfire_policy: MisfirePolicy = MisfirePolicy.FIRE_ONCE

    @field_validator("name", "cron_expr", "timezone")
    @classmethod
    # 校验并规范化调度计划名称、cron 表达式与时区。
    def strip_required(cls, value: str) -> str:
        return _strip_required(value)


class ScheduleUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    cron_expr: str | None = Field(default=None, max_length=100)
    timezone: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    misfire_policy: MisfirePolicy | None = None

    @field_validator("name", "cron_expr", "timezone")
    @classmethod
    # 更新时若提供则校验并规范化调度字段。
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None


class ScheduleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    cron_expr: str
    timezone: str
    enabled: bool
    misfire_policy: str
    next_run_at: datetime | None
    last_run_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ScheduleExecutionLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    schedule_id: int
    project_id: int
    planned_fire_time: datetime
    actual_fire_time: datetime
    finished_at: datetime | None
    status: str
    skip_reason: str | None
    run_id: int | None
    blocking_run_id: int | None
    idempotency_key: str
    error_code: str | None
    error_message: str | None
    details_json: dict
    created_at: datetime
    updated_at: datetime


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


class CoreKeywordCreate(BaseModel):
    keyword: str = Field(max_length=100)
    description: str | None = None
    sort_order: int = 0
    enabled: bool = True

    @field_validator("keyword")
    @classmethod
    def strip_keyword(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class CoreKeywordUpdate(BaseModel):
    keyword: str | None = Field(default=None, max_length=100)
    description: str | None = None
    sort_order: int | None = None
    enabled: bool | None = None

    @field_validator("keyword")
    @classmethod
    def strip_keyword(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class CoreKeywordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    keyword: str
    description: str | None
    sort_order: int
    enabled: bool
    created_at: datetime
    updated_at: datetime


class PromptLibraryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    prompt_code: str
    prompt_text: str
    prompt_type: str
    industry: str | None
    scene_tag: str | None
    default_core_keyword: str | None
    enabled: bool
    created_at: datetime
    updated_at: datetime


class PromptLibraryCreate(BaseModel):
    prompt_code: str = Field(max_length=64)
    prompt_text: str
    prompt_type: str = Field(default="generic", max_length=50)
    industry: str | None = Field(default=None, max_length=100)
    scene_tag: str | None = Field(default=None, max_length=100)
    default_core_keyword: str | None = Field(default=None, max_length=100)
    enabled: bool = True

    @field_validator("prompt_code", "prompt_text", "prompt_type")
    @classmethod
    def strip_required(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("industry", "scene_tag", "default_core_keyword")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class PromptLibraryUpdate(BaseModel):
    prompt_code: str | None = Field(default=None, max_length=64)
    prompt_text: str | None = None
    prompt_type: str | None = Field(default=None, max_length=50)
    industry: str | None = Field(default=None, max_length=100)
    scene_tag: str | None = Field(default=None, max_length=100)
    default_core_keyword: str | None = Field(default=None, max_length=100)
    enabled: bool | None = None

    @field_validator("prompt_code", "prompt_text", "prompt_type")
    @classmethod
    def strip_required(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None

    @field_validator("industry", "scene_tag", "default_core_keyword")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class MonitorSetupBrandInput(BaseModel):
    brand_name: str = Field(max_length=255)
    official_domain: str | None = Field(default=None, max_length=255)
    description: str | None = None
    brand_words: list[str] = Field(default_factory=list)

    @field_validator("brand_name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("official_domain", "description")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("brand_words")
    @classmethod
    def normalize_words(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class MonitorSetupCompetitorInput(BaseModel):
    brand_name: str = Field(max_length=255)
    competitor_words: list[str] = Field(default_factory=list)

    @field_validator("brand_name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("competitor_words")
    @classmethod
    def normalize_words(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class MonitorSetupCoreKeywordInput(BaseModel):
    keyword: str = Field(max_length=100)
    description: str | None = None
    sort_order: int = 0
    enabled: bool = True

    @field_validator("keyword")
    @classmethod
    def strip_keyword(cls, value: str) -> str:
        return _strip_required(value)


class MonitorSetupQuestionInput(BaseModel):
    core_keyword: str | None = Field(default=None, max_length=100)
    prompt_text: str | None = None
    prompt_type: str | None = Field(default=None, max_length=50)
    prompt_code: str | None = Field(default=None, max_length=64)
    library_prompt_code: str | None = Field(default=None, max_length=64)

    @field_validator("core_keyword", "prompt_type", "prompt_code", "library_prompt_code")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class MonitorSetupSave(BaseModel):
    brand: MonitorSetupBrandInput | None = None
    competitors: list[MonitorSetupCompetitorInput] = Field(default_factory=list)
    core_keywords: list[MonitorSetupCoreKeywordInput] = Field(default_factory=list)
    ai_questions: list[MonitorSetupQuestionInput] = Field(default_factory=list)
    selected_platform_codes: list[str] = Field(default_factory=list)
    deep_thinking_enabled_by_platform: dict[str, bool] = Field(default_factory=dict)
    search_enabled_by_platform: dict[str, bool] = Field(default_factory=dict)
    provider_screenshot: StrictInt | None = None
    activate_prompt_set: bool = False

    @field_validator("selected_platform_codes")
    @classmethod
    def normalize_platform_codes(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(code.strip() for code in value if code.strip()))

    @field_validator(
        "deep_thinking_enabled_by_platform", "search_enabled_by_platform"
    )
    @classmethod
    def normalize_platform_toggle_maps(
        cls, value: dict[str, bool]
    ) -> dict[str, bool]:
        return {code.strip(): bool(enabled) for code, enabled in value.items() if code.strip()}

    @field_validator("provider_screenshot")
    @classmethod
    def validate_provider_screenshot(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("provider_screenshot 必须为整数 0、1 或 2")
        if value not in PROVIDER_SCREENSHOT_VALUES:
            raise ValueError("provider_screenshot 只允许 0、1 或 2")
        return value


class ProjectSetupCreate(BaseModel):
    project: ProjectCreate
    monitor_setup: MonitorSetupSave
    run_after_create: bool = False


class ProjectSetupOut(BaseModel):
    project: ProjectOut
    monitor_setup: dict[str, Any]
    run: MonitorRunOut | None = None


class ConversationSentimentSummary(BaseModel):
    positive: int = 0
    neutral: int = 0
    negative: int = 0


class ConversationPlatformMetricsRead(BaseModel):
    platform_code: str
    valid_answer_count: int
    visibility_rate: str | None = None
    mention_count: int
    brand_mention_total_count: int | None = None
    average_rank: str | None = None
    top1_rate: str | None = None
    top3_rate: str | None = None
    top10_rate: str | None = None
    share_of_voice: str | None = None
    positive_rate: str | None = None
    neutral_rate: str | None = None
    negative_rate: str | None = None
    sentiment: ConversationSentimentSummary


class ConversationQuestionRead(BaseModel):
    """问题聚合行（Dashboard recent_questions 等内部复用）。"""

    prompt_id: int
    prompt_text: str
    prompt_type: str
    run_id: int
    # Task 7：来自 Run 的 QueryTask.request_json.contains_brand 严格快照
    contains_brand: bool
    conversation_at: str | None = None
    valid_answer_count: int
    visibility_rate: str | None = None
    mention_count: int
    brand_mention_total_count: int | None = None
    average_rank: str | None = None
    top1_rate: str | None = None
    top3_rate: str | None = None
    top10_rate: str | None = None
    share_of_voice: str | None = None
    positive_rate: str | None = None
    neutral_rate: str | None = None
    negative_rate: str | None = None
    sentiment: ConversationSentimentSummary
    platform_metrics: list[ConversationPlatformMetricsRead] = Field(default_factory=list)


class ConversationRecordRead(BaseModel):
    """AI 对话记录主表行：一行 = 一条平台回答（对齐原型列）。"""

    answer_id: int
    run_id: int
    run_no: str | None = None
    platform_code: str
    platform_name: str
    endpoint_type: PlatformEndpointType
    endpoint_type_label: str
    logo_url: str | None = None
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int | None = None
    core_keyword: str | None = None
    collected_at: datetime
    is_brand_mentioned: bool
    # 目标品牌被提及时的情绪；未提及为 null。取值 positive/neutral/negative/mixed
    # 前端建议：positive→正面，neutral→中性，negative→负面，mixed→褒贬不一，null→—
    sentiment: str | None = None


class AnalysisFilterPromptRead(BaseModel):
    id: int
    prompt_text: str


class AnalysisFilterCoreKeywordRead(BaseModel):
    """核心词节点；无绑定或核心词已删除时 id/keyword 为 null。"""

    id: int | None = None
    keyword: str | None = None
    prompts: list[AnalysisFilterPromptRead] = Field(default_factory=list)


class AnalysisFilterIntentRead(BaseModel):
    prompt_type: str
    prompt_type_label: str
    core_keywords: list[AnalysisFilterCoreKeywordRead] = Field(default_factory=list)


class AnalysisFilterOptionsOut(BaseModel):
    """分析范围下拉：意图 → 核心词 → 监测问题整树。"""

    intents: list[AnalysisFilterIntentRead] = Field(default_factory=list)


class AnalysisDataScopeRead(BaseModel):
    mode: Literal["single_run", "latest_run", "daily_latest", "compatible_cohort"]
    anchor_run_id: int | None = None
    run_ids: list[int] = Field(default_factory=list)
    run_count: int = 0
    start_at: datetime | None = None
    end_at: datetime | None = None
    timezone: str
    prompt_set_version: str | None = None
    brand_scope_version: str | None = None
    collection_source: str | None = None
    normalization_version: int | None = None
    metric_version: int | None = None
    fact_schema_version: int | None = None
    excluded_in_progress_run_count: int = 0
    excluded_incompatible_run_count: int = 0
    excluded_integrity_failed_run_count: int = 0


class ConversationQuestionsOut(BaseModel):
    run_id: int | None = None
    items: list[ConversationRecordRead] = Field(default_factory=list)
    total: int
    page: int
    page_size: int
    data_scope: AnalysisDataScopeRead | None = None


class ConversationAnswerBrandResultRead(BaseModel):
    brand_id: int | None = None
    # Provider-only 品牌才返回；配置品牌保持 null。
    brand_identity_id: int | None = None
    brand_name: str
    is_mentioned: bool
    mention_count: int
    first_position: int | None = None
    sentiment: str | None = None
    # 该品牌在该回答中的排名：molizhishu 用 provider effective_rank；其它来源用 first_position 本地相对排名
    rank: int | None = None
    # 排名口径：molizhishu / local；无法计算时为 null
    rank_source: str | None = None
    # molizhishu 对应 effective_rank_source；local 固定为 first_position
    rank_source_detail: str | None = None
    # 仅 molizhishu provider 排名冲突信息；local 为 null
    rank_conflict: bool | None = None


class ConversationAnswerRead(BaseModel):
    answer_id: int
    run_id: int | None = None
    run_no: str | None = None
    platform_code: str
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    raw_text: str
    normalized_text: str | None = None
    collected_at: datetime
    page_screenshot_url: str | None = None
    provider_sentiment: str | None = None
    reasoning_text: str | None = None
    reasoning_summary: str | None = None
    search_keywords: list[str] = Field(default_factory=list)
    citations: list[CitationRead] = Field(default_factory=list)
    brand_results: list[ConversationAnswerBrandResultRead] = Field(default_factory=list)


class ConversationAnswersOut(BaseModel):
    run_id: int | None = None
    prompt_id: int
    contains_brand: bool = False
    items: list[ConversationAnswerRead] = Field(default_factory=list)
    total: int
    page: int
    page_size: int
    data_scope: AnalysisDataScopeRead | None = None


class SourceAnalysisKpiRead(BaseModel):
    citation_count: int
    site_count: int
    article_count: int
    citation_rate: str | None = None


class SourceAnalysisTypeDistributionRead(BaseModel):
    source_type: str
    source_type_label: str
    link_count: int
    citation_rate: str | None = None
    display_value: str


class SourceAnalysisPlatformColumnRead(BaseModel):
    platform_code: str
    has_citation_data: bool


class SourceAnalysisPlatformValueRead(BaseModel):
    platform_code: str
    link_count: int
    citation_rate: str | None = None
    has_citation_data: bool
    display_value: str


class SourceAnalysisSiteRead(BaseModel):
    domain: str
    source_name: str | None = None
    source_type: str
    source_type_label: str
    link_count: int
    citation_rate: str | None = None
    display_value: str
    platform_values: list[SourceAnalysisPlatformValueRead] = Field(default_factory=list)


class SourceAnalysisOut(BaseModel):
    run_id: int | None = None
    metric: str
    has_citation_data: bool
    kpi: SourceAnalysisKpiRead
    type_distribution: list[SourceAnalysisTypeDistributionRead] = Field(default_factory=list)
    platform_columns: list[SourceAnalysisPlatformColumnRead] = Field(default_factory=list)
    sites: PaginatedResponse[SourceAnalysisSiteRead]
    data_scope: AnalysisDataScopeRead | None = None



class BrandSentimentOutcomeRead(BaseModel):
    numerator: int = 0
    denominator: int = 0
    rate: str | None = None


class BrandSentimentOverviewRead(BaseModel):
    positive: BrandSentimentOutcomeRead
    neutral: BrandSentimentOutcomeRead
    negative: BrandSentimentOutcomeRead
    mixed: BrandSentimentOutcomeRead
    not_mentioned: BrandSentimentOutcomeRead
    unavailable: BrandSentimentOutcomeRead
    brand_directed_answer_count: int = 0
    sentiment_unavailable_rate: str | None = None
    sentiment_positive_presence_rate: str | None = None
    sentiment_negative_presence_rate: str | None = None
    sentiment_coverage_rate: str | None = None
    data_status: str | None = None
    data_scope: dict[str, Any] | None = None


class SourceUrlPlatformColumnRead(BaseModel):
    platform_code: str


class SourceUrlPlatformValueRead(BaseModel):
    platform_code: str
    citation_count: int


class SourceUrlItemRead(BaseModel):
    url: str
    title: str | None = None
    citation_count: int
    platform_values: list[SourceUrlPlatformValueRead] = Field(default_factory=list)


class SourceUrlPageRead(BaseModel):
    items: list[SourceUrlItemRead] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class SourceUrlAnalysisRead(BaseModel):
    run_id: int | None = None
    domain: str
    has_citation_data: bool
    platform_columns: list[SourceUrlPlatformColumnRead] = Field(default_factory=list)
    urls: SourceUrlPageRead
    data_scope: AnalysisDataScopeRead | None = None


class CompetitorAnalysisTargetBrandRead(BaseModel):
    brand_id: int
    brand_name: str


class CompetitorAnalysisKpiRead(BaseModel):
    mention_rate: str | None = None
    mention_count: int | None = None
    average_rank: str | None = None
    rank_score: str | None = None
    rank_observation_count: int = 0
    rank_coverage_rate: str | None = None
    top1_rate: str | None = None
    share_of_voice: str | None = None
    comprehensive_rank: int | None = None


class CompetitorAnalysisBoardRowRead(BaseModel):
    brand_id: int
    brand_name: str
    mention_rate: str | None = None
    mention_count: int | None = None
    average_rank: str | None = None
    rank_score: str | None = None
    rank_observation_count: int = 0
    rank_coverage_rate: str | None = None
    share_of_voice: str | None = None
    is_target: bool
    comprehensive_rank: int | None = None


class CompetitorAnalysisBoardsRead(BaseModel):
    mention_rate: list[CompetitorAnalysisBoardRowRead] = Field(default_factory=list)
    average_rank: list[CompetitorAnalysisBoardRowRead] = Field(default_factory=list)
    rank_competitiveness: list[CompetitorAnalysisBoardRowRead] = Field(
        default_factory=list
    )
    mention_count: list[CompetitorAnalysisBoardRowRead] = Field(default_factory=list)


class GlobalBrandRankingItemRead(BaseModel):
    mention_rank: int
    brand_id: int | None = None
    brand_identity_id: int | None = None
    brand_name: str
    is_target: bool
    is_followed_competitor: bool
    mention_answer_count: int = 0
    mention_rate: str | None = None
    average_rank: str | None = None
    rank_score: str | None = None
    comprehensive_rank: int | None = None


class GlobalBrandRankingPageRead(BaseModel):
    items: list[GlobalBrandRankingItemRead] = Field(default_factory=list)
    valid_answer_count: int = 0
    total: int = 0
    page: int = 1
    page_size: int = 20
    cohort_size: int = 0
    ranking_scope: Literal["all_rankings"] = "all_rankings"
    data_scope: AnalysisDataScopeRead | None = None


class CompetitorAnalysisOut(BaseModel):
    run_id: int | None = None
    brand_scope: str
    comprehensive_rank_scope: Literal["all_observed", "configured"] = "configured"
    target_brand: CompetitorAnalysisTargetBrandRead
    has_analysis_data: bool
    kpis: CompetitorAnalysisKpiRead
    boards: CompetitorAnalysisBoardsRead
    data_scope: AnalysisDataScopeRead | None = None


class CompetitorMetricBrandRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_id: int
    brand_name: str
    brand_type: Literal["target", "competitor"]
    value: str | StrictInt | None = None


class CompetitorMetricResultLevel(StrEnum):
    CORE_KEYWORD = "core_keyword"
    PROMPT = "prompt"


class CompetitorMetricCoreKeywordItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str
    valid_answer_count: int = 0
    # 请求落入该 (意图, 核心词) 组的全部 prompt_id（sort_order → id）。
    # 与自然样本池无关；仅 core_keyword 模式，prompt 模式不返回该字段。
    valid_question_list: list[int] = Field(default_factory=list)
    brands: list[CompetitorMetricBrandRead] = Field(default_factory=list)


class CompetitorMetricCoreKeywordOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_level: Literal["core_keyword"]
    items: list[CompetitorMetricCoreKeywordItemRead] = Field(default_factory=list)


class CompetitorMetricPromptItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_id: int
    prompt_text: str
    valid_answer_count: int = 0
    brands: list[CompetitorMetricBrandRead] = Field(default_factory=list)


class CompetitorMetricPromptOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_level: Literal["prompt"]
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int
    core_keyword: str
    items: list[CompetitorMetricPromptItemRead] = Field(default_factory=list)


class DashboardOverviewKpiRead(BaseModel):
    brand_mention_rate: str | None = None
    brand_top1_mention_rate: str | None = None
    brand_top3_mention_rate: str | None = None
    brand_top10_mention_rate: str | None = None
    valid_answer_count: int | None = None
    # Task 6：品牌可见度类指标的自然样本池计数与被排除的品牌导向样本计数，
    # 与 valid_answer_count 共同满足 valid = brand_metric + excluded 不变式。
    brand_metric_answer_count: int | None = None
    excluded_brand_answer_count: int | None = None
    brand_mention_count: int | None = None
    average_rank: str | None = None
    rank_score: str | None = None
    rank_observation_count: int = 0
    rank_coverage_rate: str | None = None
    share_of_voice: str | None = None
    brand_mention_total_count: int | None = None
    positive_rate: str | None = None
    neutral_rate: str | None = None
    negative_rate: str | None = None
    comprehensive_rank: int | None = None


class DashboardOverviewPlatformRead(BaseModel):
    platform_code: str
    platform_name: str
    analysis: dict[str, Any] | None = None


class DashboardOverviewCompetitorBoardsRead(BaseModel):
    """总览竞品预览专用：首屏只消费提及率榜，不返回其余三类完整榜单。"""

    mention_rate: list[CompetitorAnalysisBoardRowRead] = Field(default_factory=list)


class DashboardOverviewSourcePreviewItemRead(BaseModel):
    """总览信源预览专用：仅站点公共字段，不含平台维度 platform_values。"""

    domain: str
    source_name: str | None = None
    source_type: str
    source_type_label: str
    link_count: int
    citation_rate: str | None = None
    display_value: str


class DashboardOverviewRecentQuestionRead(BaseModel):
    """总览最近问题预览专用：仅保留五个基础字段，不含任何问题/平台指标。"""

    prompt_id: int
    prompt_text: str
    prompt_type: str
    run_id: int
    conversation_at: str | None = None


class DashboardOverviewCompetitorPreviewRead(BaseModel):
    boards: DashboardOverviewCompetitorBoardsRead


class DashboardOverviewSourcePreviewRead(BaseModel):
    items: list[DashboardOverviewSourcePreviewItemRead] = Field(default_factory=list)
    total: int = 0


class DashboardOverviewRecentQuestionsRead(BaseModel):
    items: list[DashboardOverviewRecentQuestionRead] = Field(default_factory=list)
    total: int = 0


class DashboardOverviewOut(BaseModel):
    project_id: int
    run_id: int | None = None
    kpis: DashboardOverviewKpiRead
    platforms: list[DashboardOverviewPlatformRead] = Field(default_factory=list)
    competitor_preview: DashboardOverviewCompetitorPreviewRead
    source_preview: DashboardOverviewSourcePreviewRead
    recent_questions: DashboardOverviewRecentQuestionsRead
    data_scope: AnalysisDataScopeRead | None = None


class ProjectDraftCreate(BaseModel):
    draft_key: str | None = Field(default=None, max_length=128)
    current_step: int = Field(default=1, ge=1, le=3)
    project: dict[str, Any] = Field(default_factory=dict)
    monitor_setup: dict[str, Any] = Field(default_factory=dict)

    @field_validator("draft_key")
    @classmethod
    def strip_draft_key(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class ProjectDraftUpdate(BaseModel):
    draft_key: str | None = Field(default=None, max_length=128)
    current_step: int | None = Field(default=None, ge=1, le=3)
    project: dict[str, Any] | None = None
    monitor_setup: dict[str, Any] | None = None

    @field_validator("draft_key")
    @classmethod
    def strip_draft_key(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class ProjectDraftOut(BaseModel):
    id: int
    draft_key: str | None
    current_step: int
    project: dict[str, Any] = Field(default_factory=dict)
    monitor_setup: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
