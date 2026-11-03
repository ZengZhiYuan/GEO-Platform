"""guide_json 结构化契约：v3 ``GuideJson`` 与 v9 ``SkeletonGuide``。

GuideJson v3 自包含结构与节级写作要点：``title_pattern`` 对应标题模式，
``sections`` 对应正文 H2，``sections[].subsections`` 对应 H3（最大深度固定
为 H3），每个节 / 子节携带 ``guidance`` 写作要点（本节应写什么、怎么写、
用什么证据、避免什么）。详细展开仍由 guide_markdown 承载，v3 JSON 不包含
v1 的 fill / citation_hotspot / role 等字段。

服务端只做结构校验：字段类型、必填字段、非空约束、sections 至少一项、
未知字段禁止、schema_version 固定为 3。不做任何内容类业务校验。

``dump_guide_json`` 是规范化序列化的单一事实来源：Markdown 阶段 Prompt
与最终数据库持久化共用同一 helper（Pydantic JSON mode + 排除默认值，
默认空 subsections 不进入 payload）。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

# 非空字符串（去除首尾空白后长度 >= 1）
NonEmptyStr = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


class GuideSubsection(BaseModel):
    """H3 子节（SPEC §6.4）。不允许再包含 children，以固定最大深度为 H3。"""

    model_config = ConfigDict(extra="forbid")
    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr
    guidance: NonEmptyStr


class GuideSection(BaseModel):
    """正文 H2 节（SPEC §6.3）。数组顺序即 H2 顺序，不新增 order 字段。"""

    model_config = ConfigDict(extra="forbid")
    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr
    guidance: NonEmptyStr
    subsections: list[GuideSubsection] = Field(default_factory=list)


class GuideJson(BaseModel):
    """guide_json v3 结构化骨架（SPEC §6）。自包含结构与节级写作要点。"""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[3]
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


# ---------------------------------------------------------------------------
# Stage C JSON 输出契约 v9（synthesize 单阶段）
# ---------------------------------------------------------------------------


class SkeletonGuide(BaseModel):
    """骨架合成单阶段 LLM 输出契约（guide_json v9）。

    - ``title``：标题骨架文本，归纳可复用的标题结构与写法。
    - ``sections``：骨架写作大纲原文（Markdown 文本，``##``/``###`` 章节 +
      每节「要点：」行）。结构不做逐字段约束，由 LLM 按 prompt 写法产出。
    - ``buzzwords``：从样本归纳的网感词（可为空：样本无稳定网感表达）。
    - ``maxDestinationCount``：骨架允许的目的地最大数量。单一景区（单一
      目的地）为 0，多景区为不小于 2 的整数上限；目的地按景区计，同一
      景区内的多个景点或单日站点不分别计数。
    - ``perspective``：主要人称视角。``first`` 第一人称、``second`` 第二人称、
      ``third`` 客观视角。
    - ``emotion``：情绪浓度。``low`` 低、``medium`` 中、``high`` 高。
    - ``emoji``：表情符号使用密度。``none`` 无、``medium`` 中、``many`` 多。
    - ``wordCountLevel``：成稿目标字数档位（v9 起覆盖中台 6 档码表）。
      ``1`` = 100–200 字、``2`` = 200–400 字、``3`` = 400–600 字、
      ``4`` = 600–1000 字、``5`` = 1000–1400 字、``6`` = 1400–1800 字。
      由 LLM 按样本篇幅归纳，并受当前信源平台建议正文上限约束（提示词软约束，
      服务端不校验平台上限），以字数少为准。
    - ``title_pattern`` / 适用客群等字段不在本契约内。

    服务端 ``render_skeleton_markdown`` 负责把该结构确定性渲染为
    guide_markdown，供下游文章生成消费；其余结构化字段只保留在 JSON 中，
    不渲染进 Markdown。
    """

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[9]
    title: NonEmptyStr
    sections: NonEmptyStr
    buzzwords: Annotated[list[NonEmptyStr], Field(max_length=8)]
    maxDestinationCount: Annotated[int, Field(ge=0)]
    perspective: Literal["first", "second", "third"]
    emotion: Literal["low", "medium", "high"]
    emoji: Literal["none", "medium", "many"]
    wordCountLevel: Literal[1, 2, 3, 4, 5, 6]

    @field_validator("wordCountLevel", mode="before")
    @classmethod
    def _reject_bool_word_count_level(cls, value: object) -> object:
        """布尔是 int 子类，显式拒绝，避免 True 被当作第 1 档。"""
        if isinstance(value, bool):
            raise ValueError("wordCountLevel 必须是 1–6 的整数")
        return value


def render_skeleton_markdown(guide: SkeletonGuide) -> str:
    """把 v9 JSON 契约确定性渲染为 guide_markdown。

    sections 原样置于开头（不做任何改写）；buzzwords 非空时追加
    「## 网感词」小节，为空时不输出空标题。
    """
    parts = [guide.sections.strip()]
    if guide.buzzwords:
        words = "\n".join(f"- {word}" for word in guide.buzzwords)
        parts.append(f"## 网感词\n{words}")
    return "\n\n".join(parts)


def dump_skeleton_guide(guide: SkeletonGuide) -> dict[str, Any]:
    """v9 契约的持久化序列化（JSON mode）。"""
    return guide.model_dump(mode="json")


__all__ = [
    "GuideJson",
    "GuideSection",
    "GuideSubsection",
    "SkeletonGuide",
    "dump_guide_json",
    "dump_skeleton_guide",
    "guide_json_schema_for_prompt",
    "render_skeleton_markdown",
]
