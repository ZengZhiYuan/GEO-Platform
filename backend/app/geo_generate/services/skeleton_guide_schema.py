"""guide_json Pydantic schema 与 JSON Schema 导出（SPEC §9 / §10）。

GuideJson 只包含结构化 JSON，服务端只做结构校验：
字段类型、必填字段、role 闭合枚举、数量边界、order 连续性。
不做任何内容类业务校验（不校验内容承诺、schema.org、因果话术）。

SECTION_ROLES 单一事实来源在 app.geo_generate.article_types，
本模块通过 Literal[*SECTION_ROLES] 引用生成 role 闭合枚举。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.geo_generate.article_types import SECTION_ROLES

# 非空字符串（去除首尾空白后长度 >= 1）
NonEmptyStr = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
# 非空字符串列表（1–n 条，每条非空）
NonEmptyStrList = Annotated[list[NonEmptyStr], Field(min_length=1)]


class TitlePattern(BaseModel):
    """标题模式（SPEC §9.2）。"""

    model_config = ConfigDict(extra="forbid")
    template: NonEmptyStr
    examples: Annotated[list[NonEmptyStr], Field(min_length=1, max_length=8)]
    notes: NonEmptyStr


class Fill(BaseModel):
    """单节填充建议（SPEC §9.3 fill）。只写信息类型 / 句式 / 证据用法，不写事实断言。"""

    model_config = ConfigDict(extra="forbid")
    information_types: NonEmptyStrList
    sentence_patterns: NonEmptyStrList
    evidence_usage: NonEmptyStrList


class CitationHotspot(BaseModel):
    """引用热点标记与观察句（SPEC §9.3 citation_hotspot）。"""

    model_config = ConfigDict(extra="forbid")
    is_hotspot: bool
    evidence: NonEmptyStr


class GuideSection(BaseModel):
    """guide_json 单节（SPEC §9.3）。"""

    model_config = ConfigDict(extra="forbid")
    order: int = Field(ge=1)
    role: Literal[*SECTION_ROLES]
    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr
    fill: Fill
    citation_hotspot: CitationHotspot
    dropped_from_prior: bool = False


class GuideJson(BaseModel):
    """guide_json 结构化骨架与骨架填充建议（SPEC §9）。只含结构化 JSON。"""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    title_pattern: TitlePattern
    sections: Annotated[list[GuideSection], Field(min_length=1)]
    overall_fill_guidance: NonEmptyStrList
    source_observations: NonEmptyStrList

    @model_validator(mode="after")
    def _check_sections_order_consecutive(self) -> "GuideJson":
        """校验 sections order 为 1..n 连续不重复（n=len(sections)）。"""
        orders = [section.order for section in self.sections]
        expected = set(range(1, len(orders) + 1))
        if set(orders) != expected:
            raise ValueError(
                f"sections order 必须为 1..n 连续不重复，当前 order={orders}"
            )
        return self


def guide_json_schema_for_prompt() -> dict[str, Any]:
    """导出供 prompt 内嵌的 guide_json JSON Schema。

    基于 GuideJson.model_json_schema()，与模型保持单一事实来源。
    """
    return GuideJson.model_json_schema()


__all__ = [
    "CitationHotspot",
    "Fill",
    "GuideJson",
    "GuideSection",
    "TitlePattern",
    "guide_json_schema_for_prompt",
]
