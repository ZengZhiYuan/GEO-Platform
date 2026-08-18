"""Stage B：信源 URL 文章类型 LLM 分类。

Prompt 文案与拼装归属本模块；分类执行逻辑见 classify_source_urls。
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.geo_generate.article_types import (
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
)
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup

__all__ = [
    "CLASSIFICATION_PROMPT_VERSION",
    "ClassificationBatchOutput",
    "ClassificationItem",
    "classify_source_urls",
]

CLASSIFICATION_PROMPT_VERSION = 1
CLASSIFICATION_QUOTED_TEXT_PROMPT_SAMPLES = 2

# system prompt 模板：完整三引号字符串一览最终形态，
# {article_type_listing} 为文章类型清单渲染结果，经 str.format 插入。
_CLASSIFICATION_SYSTEM_PROMPT_TEMPLATE = """\
你是 GEO 信源文章类型分类器。
请根据每个 URL 的 url / title / quoted_text，从下列 12 类中选择唯一 article_type_code。
必须只从清单选择 code，禁止自造类型；按约定 schema 输出结构化结果。
classifications 必须恰好覆盖 User Prompt 中全部 0-based index，且不重复。
中文输出不要使用繁体中文，使用简体中文。

文章类型清单：
{article_type_listing}"""

# user prompt 模板：一览最终结构；{url_blocks} 为本批全部 URL 块渲染结果，
# 经 str.format 插入。
_CLASSIFICATION_USER_PROMPT_TEMPLATE = """\
信源站点：{site_name}（{normalized_domain}）
本批共 {batch_size} 个 URL，请为每个 index 返回一个 article_type_code。

{url_blocks}"""

# 校验失败修正 user prompt 模板：{base_user_prompt} 为原始输入，
# {last_index} 为期望最大 index，{invalid_output} 为上次完整输出。
_CLASSIFICATION_CORRECTION_USER_PROMPT_TEMPLATE = """\
{base_user_prompt}
上次输出未通过业务校验。请重新输出完整结构化结果：classifications 必须恰好覆盖 index 0..{last_index} 且不重复，article_type_code 必须属于系统提示中的 12 类白名单。
上次完整输出：
{invalid_output}
"""


def build_classification_system_prompt() -> str:
    listing = "\n".join(
        f"- {item.code} | {item.name} | {item.description}"
        for item in SKELETON_ARTICLE_TYPES
    )
    return _CLASSIFICATION_SYSTEM_PROMPT_TEMPLATE.format(
        article_type_listing=listing
    )

def _render_classification_url_block(index: int, item: CitedUrl) -> list[str]:
    """渲染单个 URL 分类块：[index] + url/title + quoted_text 采样。"""
    quotes = item.quoted_texts[:CLASSIFICATION_QUOTED_TEXT_PROMPT_SAMPLES]
    lines = [f"[{index}]", f"url: {item.url}", f"title: {item.title or ''}"]
    if quotes:
        lines.append("quoted_text:")
        lines.extend(f"- {quote}" for quote in quotes)
    else:
        lines.append("quoted_text: (none)")
    return lines

def build_classification_user_prompt(*, source: SourceGroup, batch: list[CitedUrl]) -> str:
    block_lines: list[str] = []
    for index, item in enumerate(batch):
        block_lines.extend(_render_classification_url_block(index, item))
        block_lines.append("")
    prompt = _CLASSIFICATION_USER_PROMPT_TEMPLATE.format(
        site_name=source.site_name,
        normalized_domain=source.normalized_domain,
        batch_size=len(batch),
        url_blocks="\n".join(block_lines),
    )
    return prompt.rstrip() + "\n"

def build_classification_correction_user_prompt(
    *,
    base_user_prompt: str,
    invalid_output: str,
    expected_n: int,
) -> str:
    return _CLASSIFICATION_CORRECTION_USER_PROMPT_TEMPLATE.format(
        base_user_prompt=base_user_prompt,
        last_index=expected_n - 1,
        invalid_output=invalid_output,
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
