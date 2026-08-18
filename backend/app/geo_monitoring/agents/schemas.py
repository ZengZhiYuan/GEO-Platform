"""Agent 结构化输出 Schema。"""

from __future__ import annotations

from enum import StrEnum

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


SCHEMA_VERSION = "1.0"


class RecommendationIntent(StrEnum):
    STRONG_RECOMMEND = "strong_recommend"
    RECOMMEND = "recommend"
    NEUTRAL = "neutral"
    NOT_RECOMMEND = "not_recommend"
    UNCLEAR = "unclear"


class RecommendationIntentOutput(BaseModel):
    intent: RecommendationIntent
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str = Field(min_length=1)


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RiskAssessmentOutput(BaseModel):
    level: RiskLevel
    topics: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=1)


class InsightPriority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"


class ImprovementSuggestion(BaseModel):
    priority: InsightPriority
    title: str = Field(min_length=1)
    detail: str = Field(min_length=1)


class InsightSummaryOutput(BaseModel):
    platform_summary: str = Field(min_length=1)
    key_gaps: list[str] = Field(default_factory=list)
    suggestions: list[ImprovementSuggestion] = Field(default_factory=list)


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


OUTPUT_SCHEMAS: dict[str, type[BaseModel]] = {
    "classify_recommendation": RecommendationIntentOutput,
    "assess_risk": RiskAssessmentOutput,
    "generate_insights": InsightSummaryOutput,
    "generate_brand_words": AiBrandWordsLLMOutput,
    "generate_competitors": AiCompetitorsLLMOutput,
    "generate_questions": AiQuestionsLLMOutput,
    "cluster_evaluation_tags": EvaluationTagsLLMOutput,
    "classify_domain_source_types": DomainSourceTypeLLMOutput,
    "extract_brand_sentiment_phrases": BrandSentimentPhrasesLLMOutput,
}
