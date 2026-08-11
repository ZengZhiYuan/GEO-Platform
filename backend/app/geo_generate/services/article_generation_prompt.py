"""文章生成结构化输出 Schema。

Prompt 文案与拼装见 ``app.geo_generate.services.prompts``。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.geo_generate.services.prompts import (
    ARTICLE_GENERATION_PROMPT_VERSION,
    ARTICLE_GENERATION_SYSTEM_PROMPT,
    ArticleGenerationPrompts,
    build_article_generation_prompts,
)

__all__ = [
    "ARTICLE_GENERATION_PROMPT_VERSION",
    "ARTICLE_GENERATION_SYSTEM_PROMPT",
    "ArticleGenerationPrompts",
    "GeneratedArticleOutput",
    "build_article_generation_prompts",
]

class GeneratedArticleOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    content_markdown: str = Field(min_length=1)

    @field_validator("title", "content_markdown", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


