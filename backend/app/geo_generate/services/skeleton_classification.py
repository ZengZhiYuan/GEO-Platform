"""Stage B：信源 URL 文章类型 LLM 分类（async）。

分类 LLM 走 prepared parsed request + 显式 ``failure_context``（与合成
阶段同一异步核心约定）；transport retry 与业务修正重试共享请求预算，
循环内不再调用 ``asyncio.run``（由 Actor/CLI 同步边界统一进入事件循环）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.core.llm_failure_log import LLMCallContext
from app.geo_generate.article_types import SKELETON_ARTICLE_TYPE_CODES
from app.geo_generate.services.llm import (
    GenerateLlmError,
    PreparedLlmRequest,
    prepare_parsed_request,
)
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.prompts import (
    CLASSIFICATION_PROMPT_VERSION,
    build_classification_correction_user_prompt,
    build_classification_system_prompt,
    build_classification_user_prompt,
)
from app.geo_generate.services.skeleton_citations import CitedUrl, SourceGroup

__all__ = [
    "CLASSIFICATION_PROMPT_VERSION",
    "ClassificationBatchOutput",
    "ClassificationItem",
    "classify_source_urls",
]

TModel = TypeVar("TModel", bound=BaseModel)

# Stage B transport retry 与业务修正重试共享的请求预算，默认取 GEO_GENERATE_LLM_MAX_ATTEMPTS
DEFAULT_MAX_ATTEMPTS = 3


class ClassificationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0)
    article_type_code: str


class ClassificationBatchOutput(BaseModel):
    """骨架 URL 分类批次结构化输出（OpenAI parse 目标）。"""

    model_config = ConfigDict(extra="forbid")
    classifications: list[ClassificationItem]


class _GenerateParsedLlm(Protocol):
    """与 ``AsyncGenerateLlm.generate_parsed`` 相同的异步调用协议。"""

    async def generate_parsed(
        self,
        request: PreparedLlmRequest,
        *,
        failure_context: LLMCallContext,
    ) -> TModel: ...


async def classify_source_urls(
    llm: _GenerateParsedLlm,
    *,
    source: SourceGroup,
    batch_size: int,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    failure_context: LLMCallContext,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, str | None]:
    """按 URL 顺序分批分类；失败 URL 值为 None，不伪造类型。

    ``max_attempts`` 为 transport retry 与业务修正重试共享的请求预算；
    ``failure_context`` 显式传入每次 LLM 调用（异步核心不保留跨调用上下文）；
    ``sleep`` 供测试注入退避 recorder，生产保持 asyncio.sleep。
    """
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    if max_attempts < 1:
        raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")

    result: dict[str, str | None] = {}
    urls = list(source.urls)
    for start in range(0, len(urls), batch_size):
        batch = urls[start : start + batch_size]
        codes = await _classify_batch(
            llm,
            source=source,
            batch=batch,
            max_attempts=max_attempts,
            failure_context=failure_context,
            sleep=sleep,
        )
        for item, code in zip(batch, codes, strict=True):
            result[item.url] = code
    return result


async def _classify_batch(
    llm: _GenerateParsedLlm,
    *,
    source: SourceGroup,
    batch: list[CitedUrl],
    max_attempts: int,
    failure_context: LLMCallContext,
    sleep: Callable[[float], Awaitable[None]],
) -> list[str | None]:
    # prepared request 只构造一次；修正重试仅追加修正段，不重选批次。
    base_user_prompt = build_classification_user_prompt(source=source, batch=batch)
    base_request = prepare_parsed_request(
        system_prompt=build_classification_system_prompt(),
        user_prompt=base_user_prompt,
        response_model=ClassificationBatchOutput,
        temperature=0,
    )
    request = base_request
    expected_n = len(batch)

    # transport retry 与业务修正重试共享 max_attempts 预算：
    # 瞬时错误走统一指数退避（2/4s）；结构失败携带首次输出修正，均不突破预算。
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            return [None] * expected_n

        async def operation() -> ClassificationBatchOutput:
            nonlocal used
            used += 1
            return await llm.generate_parsed(
                request=request,
                failure_context=failure_context,
            )

        try:
            model = await run_llm_with_transport_retry(
                operation,
                max_attempts=budget,
                sleep=sleep,
            )
        except GenerateLlmError:
            return [None] * expected_n

        parsed = _validate_classification_model(model, expected_n=expected_n)
        if parsed is not None:
            return parsed

        if used < max_attempts:
            # build_classification_correction_user_prompt 头部已内嵌 base_user_prompt，
            # 直接以 builder 输出作为修正 user_prompt，避免基础提示词重复出现。
            request = replace(
                base_request,
                user_prompt=build_classification_correction_user_prompt(
                    base_user_prompt=base_user_prompt,
                    invalid_output=model.model_dump_json(ensure_ascii=False),
                    expected_n=expected_n,
                ),
            )
            continue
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
