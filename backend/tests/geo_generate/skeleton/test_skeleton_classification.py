"""Stage B：URL 文章类型 LLM 分类。"""

from __future__ import annotations

import json
from typing import Any

from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton.classification import (
    ClassificationBatchOutput,
    classify_source_urls,
)

CODE_A = SKELETON_ARTICLE_TYPES[0].code
CODE_B = SKELETON_ARTICLE_TYPES[1].code


class FakeLlm:
    def __init__(self, outputs: list[Any], *, model: str = "fake-model") -> None:
        self.model = model
        self.calls: list[dict[str, Any]] = []
        self._outputs = list(outputs)

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[ClassificationBatchOutput],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ClassificationBatchOutput:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_format": response_format,
            }
        )
        if not self._outputs:
            raise AssertionError("FakeLlm: unexpected extra call")
        item = self._outputs.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, response_format):
            return item
        if isinstance(item, dict):
            return response_format.model_validate(item)
        if isinstance(item, str):
            try:
                return response_format.model_validate(json.loads(item))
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


def test_classifies_in_batches_with_exact_indexes():
    llm = FakeLlm([valid_response_for([CODE_A, CODE_B]), valid_response_for([CODE_A])])
    result = classify_source_urls(llm, source=source_with_three_urls(), batch_size=2)
    assert len(llm.calls) == 2
    assert list(result.values()) == [CODE_A, CODE_B, CODE_A]
    assert llm.calls[0]["response_format"] is ClassificationBatchOutput
    assert llm.calls[0]["temperature"] == 0


def test_invalid_output_corrects_once_then_returns_none():
    llm = FakeLlm(['{"classifications": []}', '{"classifications": []}'])
    result = classify_source_urls(llm, source=source_with_one_url(), batch_size=20)
    assert list(result.values()) == [None]
    assert len(llm.calls) == 2
    assert '"classifications":[]' in llm.calls[1]["user_prompt"].replace(" ", "")


def test_retryable_transport_error_retries_once():
    llm = FakeLlm([GenerateLlmError("rate", retryable=True), valid_response_for([CODE_A])])
    assert list(
        classify_source_urls(llm, source=source_with_one_url(), batch_size=20).values()
    ) == [CODE_A]
    assert len(llm.calls) == 2
    assert llm.calls[0]["system_prompt"] == llm.calls[1]["system_prompt"]
    assert llm.calls[0]["user_prompt"] == llm.calls[1]["user_prompt"]


def test_parse_error_returns_none_without_correction_retry():
    llm = FakeLlm(["not-a-json{{{", valid_response_for([CODE_A])])
    result = classify_source_urls(llm, source=source_with_one_url(), batch_size=20)
    assert list(result.values()) == [None]
    assert len(llm.calls) == 1
