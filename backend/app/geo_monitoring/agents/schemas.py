"""Agent 结构化输出 Schema。"""

from __future__ import annotations

from enum import StrEnum

from typing import Annotated, Any

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, field_validator, model_validator


SCHEMA_VERSION = "1.0"


class AiGenerationCompetitorItem(BaseModel):
    brand_name: str = Field(min_length=1, max_length=255)
    competitor_words: list[str] = Field(default_factory=list, max_length=20)
    official_domain: str | None = None


class AiBrandWordsLLMOutput(BaseModel):
    brand_words: list[str] = Field(min_length=1, max_length=50)


class AiCompetitorsLLMOutput(BaseModel):
    competitors: list[AiGenerationCompetitorItem] = Field(default_factory=list, max_length=20)


VALID_AI_QUESTION_PROMPT_TYPES = frozenset(
    {
        "brand_sentiment",
        "brand_info",
        "category_sentiment",
        "competitor_comparison",
        "category_recommendation",
    }
)


class AiGeneratedQuestionLLMItem(BaseModel):
    prompt_text: str = Field(min_length=1, max_length=500)
    prompt_type: str = Field(min_length=1, max_length=64)

    @field_validator("prompt_type")
    @classmethod
    def validate_prompt_type(cls, value: str) -> str:
        normalized = value.strip()
        if normalized not in VALID_AI_QUESTION_PROMPT_TYPES:
            raise ValueError(f"unsupported prompt_type: {normalized}")
        return normalized


class AiQuestionsGroupLLMItem(BaseModel):
    core_keyword: str = Field(min_length=1, max_length=100)
    questions: list[AiGeneratedQuestionLLMItem] = Field(default_factory=list, max_length=20)


class AiQuestionsLLMOutput(BaseModel):
    groups: list[AiQuestionsGroupLLMItem] = Field(default_factory=list, max_length=10)


class EvaluationTagLLMItem(BaseModel):
    tag: str = Field(min_length=1, max_length=50)
    answer_indexes: list[int] = Field(default_factory=list, max_length=100)


class EvaluationTagsLLMOutput(BaseModel):
    items: list[EvaluationTagLLMItem] = Field(default_factory=list, max_length=50)


class DomainSourceTypeLLMItem(BaseModel):
    domain: str = Field(min_length=1, max_length=255)
    source_type: str = Field(min_length=1, max_length=50)


class DomainSourceTypeLLMOutput(BaseModel):
    items: list[DomainSourceTypeLLMItem] = Field(default_factory=list, max_length=200)

    @model_validator(mode="before")
    @classmethod
    def _wrap_root_list(cls, value: Any) -> Any:
        # 兼容历史上合法的裸数组响应：仅包装为 items 后继续现有条目校验
        if isinstance(value, list):
            return {"items": value}
        return value


class BrandSentimentLabel(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"


class BrandSentimentPhraseLLMItem(BaseModel):
    sentiment: BrandSentimentLabel
    raw_phrase: str = Field(min_length=2, max_length=100)
    normalized_phrase: str = Field(min_length=2, max_length=100)
    evidence_text: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0.0, le=1.0)


class BrandSentimentPhrasesLLMOutput(BaseModel):
    items: list[BrandSentimentPhraseLLMItem] = Field(default_factory=list, max_length=50)


class ReportSourceOptimizationPriority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"


class ReportSourceOptimizationPriorityRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=255)
    priority: ReportSourceOptimizationPriority
    core_problem: str = Field(min_length=1, max_length=1000)
    expected_platforms: list[str] = Field(default_factory=list, max_length=20)
    expected_metric: str = Field(min_length=1, max_length=1000)


class ReportSourceOptimizationStrategy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=255)
    source_problem: str = Field(min_length=1, max_length=1000)
    how_to_optimize: str = Field(min_length=1, max_length=1000)
    article_plan: list[str] = Field(min_length=1, max_length=10)
    expected_platforms: list[str] = Field(default_factory=list, max_length=20)
    expected_metric: str = Field(min_length=1, max_length=1000)


class ReportSourceOptimizationOutput(BaseModel):
    """v1 整章输出：仅供历史 Schema 1.0 持久化结果只读适配，不再发起调用。"""

    model_config = ConfigDict(extra="forbid")

    overall_analysis: str = Field(min_length=1, max_length=2000)
    priority_rows: list[ReportSourceOptimizationPriorityRow] = Field(
        default_factory=list, max_length=20
    )
    source_strategies: list[ReportSourceOptimizationStrategy] = Field(
        default_factory=list, max_length=20
    )


class ReportSourceOptimizationPlanItem(BaseModel):
    """规划输出项：只确定信源与优先级，不含任何 detail 文案。"""

    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=255)
    priority: ReportSourceOptimizationPriority


class ReportSourceOptimizationPlanOutput(BaseModel):
    """一次规划调用输出：总体分析 + 问题清单（1～20 条）。"""

    model_config = ConfigDict(extra="forbid")

    overall_analysis: str = Field(min_length=1, max_length=2000)
    issue_plan: list[ReportSourceOptimizationPlanItem] = Field(
        min_length=1, max_length=20
    )


class ReportSourceOptimizationIssueOutput(BaseModel):
    """单问题 detail 调用输出：五项业务内容（不含 source_key / priority）。"""

    model_config = ConfigDict(extra="forbid")

    problem: str = Field(min_length=8, max_length=1000)
    how_to_optimize: str = Field(min_length=8, max_length=1000)
    article_plan: list[str] = Field(min_length=1, max_length=3)
    expected_platforms: list[str] = Field(min_length=1, max_length=20)
    recommendation: str = Field(min_length=8, max_length=1000)


class ReportSourceOptimizationIssueItem(ReportSourceOptimizationIssueOutput):
    """检查点中已保存的问题：在 detail 输出基础上带 source_key 与 priority。"""

    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=255)
    priority: ReportSourceOptimizationPriority


class ReportSourceOptimizationCheckpoint(BaseModel):
    """v2 JSON 检查点：in_progress 期间逐问题追加，全部完成后置 complete。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["2.0"]
    status: Literal["in_progress", "complete"]
    overall_analysis: str = Field(min_length=1, max_length=2000)
    issue_plan: list[ReportSourceOptimizationPlanItem] = Field(
        min_length=1, max_length=20
    )
    issues: list[ReportSourceOptimizationIssueItem] = Field(
        default_factory=list, max_length=20
    )


VALID_WEEKLY_OPERATIONS_OWNER_ROLES = frozenset(
    {"brand_side", "optimization_team", "monitoring_team"}
)
VALID_WEEKLY_OPERATIONS_TAGS = frozenset(
    {
        "distance",
        "route",
        "age",
        "budget",
        "season",
        "weather",
        "activity",
        "ticket",
        "poi_card",
        "other",
    }
)


class WeeklyOperationsNarrativeItem(BaseModel):
    """单条回答证据的受控标签；evidence_key 必须来自事实包。"""

    model_config = ConfigDict(extra="forbid")

    evidence_key: str = Field(min_length=1, max_length=64)
    tags: list[str] = Field(default_factory=list, max_length=10)


class WeeklyOperationsNarrativeGroup(BaseModel):
    """单个平台 × 核心词组的受控归纳。"""

    model_config = ConfigDict(extra="forbid")

    group_key: str = Field(min_length=1, max_length=128)
    visible_change: str = Field(min_length=1, max_length=1000)
    possible_explanation: str = Field(default="", max_length=1000)
    verification_note: str = Field(default="", max_length=1000)
    items: list[WeeklyOperationsNarrativeItem] = Field(
        default_factory=list, max_length=24
    )


class WeeklyOperationsNarrativeSuggestion(BaseModel):
    """自动建议：只允许受控角色，不得携带真实人员或承诺日期。"""

    model_config = ConfigDict(extra="forbid")

    finding_key: str | None = Field(default=None, max_length=255)
    owner_role: Literal["brand_side", "optimization_team", "monitoring_team"]
    deliverable: str = Field(min_length=1, max_length=500)
    retest_metric: str = Field(min_length=1, max_length=500)


_WeeklySummaryPoint = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]


class WeeklyWorkInsight(BaseModel):
    """重点结论的事实定位；数值与方向由服务端填入。"""

    model_config = ConfigDict(extra="forbid")
    fact_keys: list[Annotated[str, StringConstraints(min_length=1, max_length=255)]] = Field(
        min_length=1, max_length=2,
    )
    metric: Literal["mention_rate", "top3_rate"]
    explanation: str = Field(min_length=1, max_length=120)


class WeeklyWorkNarrativeOutput(BaseModel):
    """工作说明独立输出。"""
    model_config = ConfigDict(extra="forbid")
    chapter4_summary: str = Field(default="", max_length=2000)
    chapter4_points: list[_WeeklySummaryPoint] = Field(default_factory=list, max_length=8)
    chapter4_insights: list[WeeklyWorkInsight] = Field(default_factory=list, max_length=3)
    publication_significance: str = Field(default="", max_length=300)


class WeeklyContentFocusChange(BaseModel):
    """单个核心词的引用文章内容侧重变化；关键词必须来自事实包。"""

    model_config = ConfigDict(extra="forbid")
    core_keyword: str = Field(min_length=1, max_length=100)
    focus_change: str = Field(min_length=1, max_length=500)


class WeeklyChangesNarrativeOutput(BaseModel):
    """大模型变化情况独立输出。"""
    model_config = ConfigDict(extra="forbid")
    chapter5_points: list[_WeeklySummaryPoint] = Field(default_factory=list, max_length=8)
    groups: list[WeeklyOperationsNarrativeGroup] = Field(
        default_factory=list, max_length=6
    )
    source_analysis: str = Field(default="", max_length=600)
    content_focus_changes: list[WeeklyContentFocusChange] = Field(
        default_factory=list, max_length=12
    )
    publication_reinforcement: str = Field(default="", max_length=400)


class WeeklyPlatformAction(BaseModel):
    """单个平台的文章内容问题与对应营销策略；不携带责任方。"""

    model_config = ConfigDict(extra="forbid")
    platform_code: str = Field(min_length=1, max_length=64)
    problems: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    ] = Field(default_factory=list, max_length=3)
    strategies: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    ] = Field(default_factory=list, max_length=3)


class WeeklyActionsNarrativeOutput(BaseModel):
    """下周工作重点独立输出。"""

    model_config = ConfigDict(extra="forbid")
    suggestions: list[WeeklyOperationsNarrativeSuggestion] = Field(
        default_factory=list, max_length=10
    )
    platform_actions: list[WeeklyPlatformAction] = Field(
        default_factory=list, max_length=12
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_platform_actions(cls, value: Any) -> Any:
        """容忍模型把平台行动写成对象或夹带缺少 code 的项，避免整模块降级。"""
        if not isinstance(value, dict):
            return value
        items = value.get("platform_actions")
        if isinstance(items, dict):
            items = [
                {"platform_code": code, **payload}
                for code, payload in items.items()
                if isinstance(payload, dict)
            ]
        if isinstance(items, list):
            value = {
                **value,
                "platform_actions": [
                    item
                    for item in items
                    if isinstance(item, dict) and item.get("platform_code")
                ],
            }
        return value


class WeeklyOperationsNarrativeOutput(WeeklyWorkNarrativeOutput, WeeklyChangesNarrativeOutput, WeeklyActionsNarrativeOutput):
    """合并三个已校验结果，旧字段及旧快照保持兼容。"""
    _module_statuses: dict[str, str] = PrivateAttr(default_factory=dict)
    _module_models: dict[str, str | None] = PrivateAttr(default_factory=dict)


OUTPUT_SCHEMAS: dict[str, type[BaseModel]] = {
    "generate_brand_words": AiBrandWordsLLMOutput,
    "generate_competitors": AiCompetitorsLLMOutput,
    "generate_questions": AiQuestionsLLMOutput,
    "cluster_evaluation_tags": EvaluationTagsLLMOutput,
    "classify_domain_source_types": DomainSourceTypeLLMOutput,
    "extract_brand_sentiment_phrases": BrandSentimentPhrasesLLMOutput,
    "report_source_optimization_plan": ReportSourceOptimizationPlanOutput,
    "report_source_optimization_issue": ReportSourceOptimizationIssueOutput,
    "weekly_operations_narrative": WeeklyOperationsNarrativeOutput,
    "weekly_operations_work": WeeklyWorkNarrativeOutput,
    "weekly_operations_changes": WeeklyChangesNarrativeOutput,
    "weekly_operations_actions": WeeklyActionsNarrativeOutput,
}
