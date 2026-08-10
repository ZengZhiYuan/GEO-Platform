"""骨架 Agent 结构化输出 schema（严格校验，不含自报 status/coverage）。"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _non_blank(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("文本字段不得为空白")
    return cleaned


NonBlankStr = Annotated[str, AfterValidator(_non_blank)]


class WordCountRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: int = Field(ge=1, le=100_000)
    max: int = Field(ge=1, le=100_000)

    @model_validator(mode="after")
    def _min_le_max(self) -> WordCountRange:
        if self.min > self.max:
            raise ValueError("recommended_word_count.min 不得大于 max")
        return self


class SkeletonSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: int = Field(ge=1, le=100)
    heading_pattern: NonBlankStr = Field(max_length=500)
    purpose: NonBlankStr = Field(max_length=2000)
    writing_guidance: NonBlankStr = Field(max_length=4000)
    content_elements: list[NonBlankStr] = Field(min_length=1, max_length=30)
    geo_notes: NonBlankStr = Field(max_length=4000)


class WritingGuidelines(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tone: NonBlankStr = Field(max_length=500)
    formatting: NonBlankStr = Field(max_length=2000)
    keyword_strategy: NonBlankStr = Field(max_length=2000)
    entity_usage: NonBlankStr = Field(max_length=2000)
    citation_bait: NonBlankStr = Field(max_length=2000)
    avoid: list[NonBlankStr] = Field(min_length=1, max_length=30)


class SkeletonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recommended_title_pattern: NonBlankStr = Field(max_length=500)
    recommended_word_count: WordCountRange
    structure_rationale: NonBlankStr = Field(max_length=4000)
    sections: list[SkeletonSection] = Field(min_length=1, max_length=40)
    writing_guidelines: WritingGuidelines

    @model_validator(mode="after")
    def _section_orders_contiguous(self) -> SkeletonBody:
        orders = [section.order for section in self.sections]
        expected = list(range(1, len(self.sections) + 1))
        if orders != expected:
            raise ValueError("sections.order 必须为从 1 开始的连续序号且不重复")
        return self


class SkeletonAgentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skeleton: SkeletonBody
    evidence_summary: NonBlankStr = Field(max_length=8000)
