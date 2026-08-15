"""Stage B：URL 文章类型 LLM 分类（async）。

覆盖：分批结果、结构修正与 transport retry 共享预算、退避 recorder、
以及「分类循环内不再调用 asyncio.run」的补丁免疫断言。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton_citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton_classification import (
    ClassificationBatchOutput,
    classify_source_urls,
)

CODE_A = SKELETON_ARTICLE_TYPES[0].code
CODE_B = SKELETON_ARTICLE_TYPES[1].code


def _classify_context() -> LLMCallContext:
    """分类调用上下文：与 pipeline 构造同源（字段按测试需要最小化）。"""
    return LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY,
        operation="classify_skeleton_urls",
    )


def _record_sleeps(sleeps: list[float]):
    """注入到分类器的异步退避 recorder（统一 transport retry 的 async sleep 语义）。"""

    async def _record(seconds: float) -> None:
        sleeps.append(seconds)

    return _record


class FakeLlm:
    """Fake async parsed LLM：按脚本返回或抛出，记录每次 prepared request 参数。"""

    def __init__(self, outputs: list[Any], *, model: str = "fake-model") -> None:
        self.model = model
        self.calls: list[dict[str, Any]] = []
        self._outputs = list(outputs)

    async def generate_parsed(
        self,
        request: Any,
        *,
        failure_context: LLMCallContext | None = None,
        **kwargs: Any,
    ) -> ClassificationBatchOutput:
        self.calls.append(
            {
                "system_prompt": request.system_prompt,
                "user_prompt": request.user_prompt,
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
                "response_format": request.response_model,
                "failure_context": failure_context,
            }
        )
        if not self._outputs:
            raise AssertionError("FakeLlm: unexpected extra call")
        item = self._outputs.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, ClassificationBatchOutput):
            return item
        if isinstance(item, dict):
            return ClassificationBatchOutput.model_validate(item)
        if isinstance(item, str):
            try:
                return ClassificationBatchOutput.model_validate(json.loads(item))
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                raise GenerateLlmError(
                    "structured output parse failed",
                    retryable=False,
                    code="parse_error",
                ) from exc
        raise AssertionError(f"FakeLlm: unsupported output type {type(item)}")


def valid_response_for(codes: list[str]) -> str:
    return json.dumps(
        {
            "classifications": [
                {"index": i, "article_type_code": code}
                for i, code in enumerate(codes)
            ]
        },
        ensure_ascii=False,
    )


def _cited(url: str, *, title: str | None = None) -> CitedUrl:
    return CitedUrl(
        url=url,
        normalized_url=url,
        title=title or f"title-{url}",
        citation_count=1,
        ai_platform_counts={"deepseek": 1},
        quoted_texts=[f"quote-a-{url}", f"quote-b-{url}", f"quote-c-{url}"],
    )


def source_with_one_url() -> SourceGroup:
    return SourceGroup(
        normalized_domain="example.com",
        site_name="Example",
        citation_count=1,
        urls=[_cited("https://example.com/a")],
    )


def source_with_three_urls() -> SourceGroup:
    return SourceGroup(
        normalized_domain="example.com",
        site_name="Example",
        citation_count=3,
        urls=[
            _cited("https://example.com/a"),
            _cited("https://example.com/b"),
            _cited("https://example.com/c"),
        ],
    )


@pytest.mark.anyio
async def test_classifies_in_batches_with_exact_indexes():
    llm = FakeLlm([valid_response_for([CODE_A, CODE_B]), valid_response_for([CODE_A])])
    result = await classify_source_urls(
        llm,
        source=source_with_three_urls(),
        batch_size=2,
        failure_context=_classify_context(),
    )
    assert len(llm.calls) == 2
    assert list(result.values()) == [CODE_A, CODE_B, CODE_A]
    assert llm.calls[0]["response_format"] is ClassificationBatchOutput
    assert llm.calls[0]["temperature"] == 0
    assert llm.calls[0]["failure_context"] is not None


@pytest.mark.anyio
async def test_invalid_output_correction_shares_budget_then_returns_none():
    """业务修正重试与 transport retry 共享预算：连续两次结构失败后第 3 次仍失败→None。"""
    llm = FakeLlm(
        [
            '{"classifications": []}',
            '{"classifications": []}',
            '{"classifications": []}',
        ]
    )
    result = await classify_source_urls(
        llm,
        source=source_with_one_url(),
        batch_size=20,
        failure_context=_classify_context(),
    )
    assert list(result.values()) == [None]
    assert len(llm.calls) == 3  # max_attempts 默认 3，修正重试不突破
    assert '"classifications":[]' in llm.calls[1]["user_prompt"].replace(" ", "")
    assert '"classifications":[]' in llm.calls[2]["user_prompt"].replace(" ", "")


@pytest.mark.anyio
async def test_retryable_transport_error_retries_with_exponential_backoff():
    llm = FakeLlm(
        [
            GenerateLlmError("rate", retryable=True),
            GenerateLlmError("rate", retryable=True),
            valid_response_for([CODE_A]),
        ]
    )
    sleeps: list[float] = []
    assert list(
        (
            await classify_source_urls(
                llm,
                source=source_with_one_url(),
                batch_size=20,
                failure_context=_classify_context(),
                sleep=_record_sleeps(sleeps),
            )
        ).values()
    ) == [CODE_A]
    assert len(llm.calls) == 3
    assert llm.calls[0]["system_prompt"] == llm.calls[2]["system_prompt"]
    assert llm.calls[0]["user_prompt"] == llm.calls[2]["user_prompt"]
    # 统一 transport retry 指数退避：第 2 次前 2s、第 3 次前 4s
    assert sleeps == [2.0, 4.0]


@pytest.mark.anyio
async def test_retryable_transport_error_retries_once():
    llm = FakeLlm([GenerateLlmError("rate", retryable=True), valid_response_for([CODE_A])])
    assert list(
        (
            await classify_source_urls(
                llm,
                source=source_with_one_url(),
                batch_size=20,
                failure_context=_classify_context(),
            )
        ).values()
    ) == [CODE_A]
    assert len(llm.calls) == 2
    assert llm.calls[0]["system_prompt"] == llm.calls[1]["system_prompt"]
    assert llm.calls[0]["user_prompt"] == llm.calls[1]["user_prompt"]


@pytest.mark.anyio
async def test_non_retryable_error_returns_none_without_sleep():
    llm = FakeLlm(
        [
            GenerateLlmError("bad request", retryable=False, code="request_error"),
            valid_response_for([CODE_A]),
        ]
    )
    sleeps: list[float] = []
    result = await classify_source_urls(
        llm,
        source=source_with_one_url(),
        batch_size=20,
        failure_context=_classify_context(),
        sleep=_record_sleeps(sleeps),
    )
    assert list(result.values()) == [None]
    assert len(llm.calls) == 1
    assert sleeps == []  # 非 retryable 不等待不重试


@pytest.mark.anyio
async def test_correction_and_transport_share_budget_without_breakthrough():
    """transport 失败 + 修正失败组合不突破 max_attempts=3。"""
    llm = FakeLlm(
        [
            GenerateLlmError("rate", retryable=True),
            '{"classifications": []}',
            '{"classifications": []}',
        ]
    )
    sleeps: list[float] = []
    result = await classify_source_urls(
        llm,
        source=source_with_one_url(),
        batch_size=20,
        failure_context=_classify_context(),
        sleep=_record_sleeps(sleeps),
    )
    assert list(result.values()) == [None]
    assert len(llm.calls) == 3  # used = 1(transport 失败) + 1(修正) + 1(修正) = 3 = 预算
    assert sleeps == [2.0]


@pytest.mark.anyio
async def test_custom_max_attempts_respected():
    """显式 max_attempts=2：两次失败即返回 None，不突破。"""
    llm = FakeLlm(
        [
            '{"classifications": []}',
            '{"classifications": []}',
        ]
    )
    sleeps: list[float] = []
    result = await classify_source_urls(
        llm,
        source=source_with_one_url(),
        batch_size=20,
        max_attempts=2,
        failure_context=_classify_context(),
        sleep=_record_sleeps(sleeps),
    )
    assert list(result.values()) == [None]
    assert len(llm.calls) == 2
    assert sleeps == []


@pytest.mark.anyio
async def test_invalid_max_attempts_fails_fast():
    """max_attempts < 1 时 fail-fast 抛出，不进入分类循环。"""
    llm = FakeLlm([valid_response_for([CODE_A])])
    with pytest.raises(ValueError, match="max_attempts 必须 >= 1"):
        await classify_source_urls(
            llm,
            source=source_with_one_url(),
            batch_size=20,
            max_attempts=0,
            failure_context=_classify_context(),
        )
    assert len(llm.calls) == 0


@pytest.mark.anyio
async def test_parse_error_returns_none_without_correction_retry():
    llm = FakeLlm(["not-a-json{{{", valid_response_for([CODE_A])])
    result = await classify_source_urls(
        llm,
        source=source_with_one_url(),
        batch_size=20,
        failure_context=_classify_context(),
    )
    assert list(result.values()) == [None]
    assert len(llm.calls) == 1


@pytest.mark.anyio
async def test_classification_loop_immune_to_asyncio_run_raising(monkeypatch):
    """分类循环内不再调用 asyncio.run：patch 其为抛错也不影响执行。

    证明内部不残留自建事件循环的同步包装；async 接线回归护栏。
    """
    import asyncio

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("classify_source_urls 内部不得调用 asyncio.run")

    monkeypatch.setattr(asyncio, "run", _boom)

    llm = FakeLlm([valid_response_for([CODE_A, CODE_B]), valid_response_for([CODE_A])])
    result = await classify_source_urls(
        llm,
        source=source_with_three_urls(),
        batch_size=2,
        failure_context=_classify_context(),
    )
    assert list(result.values()) == [CODE_A, CODE_B, CODE_A]
    assert len(llm.calls) == 2
