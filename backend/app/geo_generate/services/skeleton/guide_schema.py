"""guide_json v2 Pydantic schema 与 JSON Schema 导出（SPEC §6 / §10）。

GuideJson v2 只描述文章标题与 H2/H3 层级：``title_pattern`` 对应标题模式，
``sections`` 对应正文 H2，``sections[].subsections`` 对应 H3（最大深度固定
为 H3）。详细写作指导由 guide_markdown 承载，v2 JSON 不包含 v1 的 fill /
citation_hotspot / role 等字段。

服务端只做结构校验：字段类型、必填字段、非空约束、sections 至少一项、
未知字段禁止、schema_version 固定为 2。不做任何内容类业务校验。

``dump_guide_json`` 是规范化序列化的单一事实来源：Markdown 阶段 Prompt
与最终数据库持久化共用同一 helper（Pydantic JSON mode + 排除默认值，
默认空 subsections 不进入 payload）。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# 非空字符串（去除首尾空白后长度 >= 1）
NonEmptyStr = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


class GuideSubsection(BaseModel):
    """H3 子节（SPEC §6.4）。不允许再包含 children，以固定最大深度为 H3。"""

    model_config = ConfigDict(extra="forbid")
    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr


class GuideSection(BaseModel):
    """正文 H2 节（SPEC §6.3）。数组顺序即 H2 顺序，不新增 order 字段。"""

    model_config = ConfigDict(extra="forbid")
    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr
    subsections: list[GuideSubsection] = Field(default_factory=list)


class GuideJson(BaseModel):
    """guide_json v2 结构化骨架（SPEC §6）。只含结构，不含详细写作指导。"""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[2]
    title_pattern: NonEmptyStr
    sections: Annotated[list[GuideSection], Field(min_length=1)]


def dump_guide_json(guide: GuideJson) -> dict[str, Any]:
    """规范化序列化：JSON mode 并排除默认值，默认空 subsections 不进入 payload。

    Markdown 阶段 Prompt 注入与 ComboResult.guide_json / 数据库持久化共用
    此 helper，不得在两个调用点分别维护序列化参数（SPEC §10）。
    """
    return guide.model_dump(mode="json", exclude_defaults=True)


def guide_json_schema_for_prompt() -> dict[str, Any]:
    """导出供 prompt 内嵌的 guide_json JSON Schema。

    基于 GuideJson.model_json_schema()，与模型保持单一事实来源。
    """
    return GuideJson.model_json_schema()


__all__ = [
    "GuideJson",
    "GuideSection",
    "GuideSubsection",
    "dump_guide_json",
    "guide_json_schema_for_prompt",
]
