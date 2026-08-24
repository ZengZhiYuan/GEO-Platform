"""Stage B：URL 文章类型 LLM 分类。"""

from __future__ import annotations

from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton.classification import (
    ClassificationBatchOutput,
    classify_source_urls,
)
from tests.geo_generate.skeleton.conftest import (
    CODE_A,
    CODE_B,
    FakeLlm,
    valid_response_for,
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
