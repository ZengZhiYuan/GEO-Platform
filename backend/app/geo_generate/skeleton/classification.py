"""Stage B：信源 URL 文章类型 LLM 分类。

Prompt 文案与拼装归属本模块；分类执行逻辑见 classify_source_urls。
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.geo_generate.skeleton.article_types import (
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
)
from app.geo_generate.core.llm import GenerateLlmError
from app.geo_generate.skeleton.citations import (
    CitedUrl,
    SourceGroup,
)

__all__ = [
    "CLASSIFICATION_PROMPT_VERSION",
    "ClassificationBatchOutput",
    "ClassificationItem",
    "classify_source_urls",
]

CLASSIFICATION_PROMPT_VERSION = 1
CLASSIFICATION_QUOTED_TEXT_PROMPT_SAMPLES = 2


def build_classification_system_prompt() -> str:
    lines = [
        "你是 GEO 信源文章类型分类器。",
        "请根据每个 URL 的 url / title / quoted_text，从下列 12 类中选择唯一 article_type_code。",
        "必须只从清单选择 code，禁止自造类型；按约定 schema 输出结构化结果。",
        "classifications 必须恰好覆盖 User Prompt 中全部 0-based index，且不重复。",
        "中文输出不要使用繁体中文，使用简体中文。",
        "",
        "文章类型清单：",
    ]
    for item in SKELETON_ARTICLE_TYPES:
        lines.append(f"- {item.code} | {item.name} | {item.description}")
    return "\n".join(lines)

def build_classification_user_prompt(*, source: SourceGroup, batch: list[CitedUrl]) -> str:
    lines = [
        f"信源站点：{source.site_name}（{source.normalized_domain}）",
        f"本批共 {len(batch)} 个 URL，请为每个 index 返回一个 article_type_code。",
        "",
    ]
    for index, item in enumerate(batch):
        quotes = item.quoted_texts[:CLASSIFICATION_QUOTED_TEXT_PROMPT_SAMPLES]
        lines.append(f"[{index}]")
        lines.append(f"url: {item.url}")
        lines.append(f"title: {item.title or ''}")
        if quotes:
            lines.append("quoted_text:")
            for quote in quotes:
                lines.append(f"- {quote}")
        else:
            lines.append("quoted_text: (none)")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

def build_classification_correction_user_prompt(
    *,
    base_user_prompt: str,
    invalid_output: str,
    expected_n: int,
) -> str:
    return (
        f"{base_user_prompt}\n"
        "上次输出未通过业务校验。请重新输出完整结构化结果："
        f"classifications 必须恰好覆盖 index 0..{expected_n - 1} 且不重复，"
        "article_type_code 必须属于系统提示中的 12 类白名单。\n"
        "上次完整输出：\n"
        f"{invalid_output}\n"
    )

TModel = TypeVar("TModel", bound=BaseModel)


class ClassificationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0)
    article_type_code: str


class ClassificationBatchOutput(BaseModel):
    """骨架 URL 分类批次结构化输出（OpenAI parse 目标）。"""

    model_config = ConfigDict(extra="forbid")
    classifications: list[ClassificationItem]


class _GenerateParsedLlm(Protocol):
    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[TModel],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> TModel: ...


def classify_source_urls(
    llm: _GenerateParsedLlm,
    *,
    source: SourceGroup,
    batch_size: int,
) -> dict[str, str | None]:
    """按 URL 顺序分批分类；失败 URL 值为 None，不伪造类型。"""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    result: dict[str, str | None] = {}
    urls = list(source.urls)
    for start in range(0, len(urls), batch_size):
        batch = urls[start : start + batch_size]
        codes = _classify_batch(llm, source=source, batch=batch)
        for item, code in zip(batch, codes, strict=True):
            result[item.url] = code
    return result


def _classify_batch(
    llm: _GenerateParsedLlm,
    *,
    source: SourceGroup,
    batch: list[CitedUrl],
) -> list[str | None]:
    system_prompt = build_classification_system_prompt()
    user_prompt = build_classification_user_prompt(source=source, batch=batch)
    expected_n = len(batch)

    # 最多两次：retryable 同 Prompt；业务校验失败携带首次结构化输出修正；互不叠加第三次。
    for attempt in range(2):
        try:
            model = llm.generate_parsed(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_format=ClassificationBatchOutput,
                temperature=0,
            )
        except GenerateLlmError as exc:
            if attempt == 0 and exc.retryable:
                continue
            return [None] * expected_n

        parsed = _validate_classification_model(model, expected_n=expected_n)
        if parsed is not None:
            return parsed

        if attempt == 0:
            user_prompt = build_classification_correction_user_prompt(
                base_user_prompt=build_classification_user_prompt(
                    source=source, batch=batch
                ),
                invalid_output=model.model_dump_json(ensure_ascii=False),
                expected_n=expected_n,
            )
            continue
        return [None] * expected_n

    return [None] * expected_n


def _validate_classification_model(
    model: ClassificationBatchOutput,
    *,
    expected_n: int,
) -> list[str | None] | None:
    items = model.classifications
    if len(items) != expected_n:
        return None

    by_index: dict[int, str] = {}
    for item in items:
        if item.article_type_code not in SKELETON_ARTICLE_TYPE_CODES:
            return None
        if item.index in by_index:
            return None
        by_index[item.index] = item.article_type_code

    expected_indexes = set(range(expected_n))
    if set(by_index) != expected_indexes:
        return None
    return [by_index[i] for i in range(expected_n)]
