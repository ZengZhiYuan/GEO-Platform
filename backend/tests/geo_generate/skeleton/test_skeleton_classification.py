"""Stage B：URL 文章类型两级 LLM 分类（version 3，正文输入 + 动态分批）。"""

from __future__ import annotations

import pytest

from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup
from app.geo_generate.services.skeleton.classification import (
    CLASSIFICATION_PROMPT_VERSION,
    ClassificationBatchOutput,
    classify_source_urls,
    plan_classification_batches,
)
from tests.geo_generate.skeleton.conftest import (
    CODE_A,
    CODE_B,
    FakeLlm,
    valid_response_for,
)

SUBTYPE_HOWTO_1 = "guide_single_day"
SUBTYPE_HOWTO_2 = "guide_multi_day"


def _cited(url: str, *, title: str | None = None) -> CitedUrl:
    return CitedUrl(
        url=url,
        normalized_url=url,
        title=title or f"title-{url}",
        citation_count=1,
        ai_platform_counts={"deepseek": 1},
        quoted_texts=[],
    )


def _source(urls: list[CitedUrl]) -> SourceGroup:
    return SourceGroup(
        normalized_domain="example.com",
        site_name="Example",
        citation_count=len(urls),
        urls=urls,
    )


def _bodies(urls: list[CitedUrl]) -> dict[str, str]:
    return {u.url: f"正文-{u.url}" for u in urls}


def test_classifies_with_subtypes_in_batches():
    urls = [_cited("https://example.com/a"), _cited("https://example.com/b")]
    llm = FakeLlm(
        [
            valid_response_for(
                [CODE_A, CODE_A],
                subtypes=[SUBTYPE_HOWTO_1, SUBTYPE_HOWTO_2],
            )
        ]
    )
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert len(llm.calls) == 1
    assert result["https://example.com/a"] == (CODE_A, SUBTYPE_HOWTO_1)
    assert result["https://example.com/b"] == (CODE_A, SUBTYPE_HOWTO_2)
    assert llm.calls[0]["response_format"] is ClassificationBatchOutput
    assert llm.calls[0]["temperature"] == 0
    assert "content:" in llm.calls[0]["user_prompt"]
    assert "正文-https://example.com/a" in llm.calls[0]["user_prompt"]


def test_null_subtype_allowed_as_explicit_exit():
    """二级判不出输出 null 合法（D5 显式出口），一级仍须输出。"""
    urls = [_cited("https://example.com/a")]
    llm = FakeLlm([valid_response_for([CODE_A])])
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert result["https://example.com/a"] == (CODE_A, None)


def test_no_subtype_parent_rejects_subtype_corrects_once():
    """无子类一级（form_review）输出二级 → 校验失败 → 修正 → 再次失败归 None。"""
    urls = [_cited("https://example.com/a")]
    bad = valid_response_for([CODE_B], subtypes=[SUBTYPE_HOWTO_1])
    llm = FakeLlm([bad, bad])
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert result["https://example.com/a"] is None
    assert len(llm.calls) == 2
    assert "article_subtype_code" in llm.calls[1]["user_prompt"]


def test_subtype_wrong_parent_corrects_once_then_none():
    """二级挂错一级 → 修正重试 → 放弃归 None。"""
    urls = [_cited("https://example.com/a")]
    # CODE_A=form_howto 下输出 news_city（挂在 form_news 下）
    bad = valid_response_for([CODE_A], subtypes=["news_city"])
    llm = FakeLlm([bad, bad])
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert result["https://example.com/a"] is None
    assert len(llm.calls) == 2


def test_invalid_output_corrects_once_then_returns_none():
    llm = FakeLlm(['{"classifications": []}', '{"classifications": []}'])
    urls = [_cited("https://example.com/a")]
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert result["https://example.com/a"] is None
    assert len(llm.calls) == 2
    assert '"classifications":[]' in llm.calls[1]["user_prompt"].replace(" ", "")


def test_retryable_transport_error_retries_once():
    urls = [_cited("https://example.com/a")]
    llm = FakeLlm(
        [GenerateLlmError("rate", retryable=True), valid_response_for([CODE_A])]
    )
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert result["https://example.com/a"] == (CODE_A, None)
    assert len(llm.calls) == 2
    assert llm.calls[0]["system_prompt"] == llm.calls[1]["system_prompt"]
    assert llm.calls[0]["user_prompt"] == llm.calls[1]["user_prompt"]


def test_parse_error_returns_none_without_correction_retry():
    urls = [_cited("https://example.com/a")]
    llm = FakeLlm(["not-a-json{{{", valid_response_for([CODE_A])])
    result = classify_source_urls(
        llm,
        source=_source(urls),
        bodies=_bodies(urls),
        token_budget=1_000_000,
        max_batch_size=100,
    )
    assert result["https://example.com/a"] is None
    assert len(llm.calls) == 1


def test_classification_prompt_version_is_three():
    assert CLASSIFICATION_PROMPT_VERSION == 3


def _urls(n: int) -> list[CitedUrl]:
    return [_cited(f"https://example.com/{i}") for i in range(n)]


def test_plan_batches_budget_boundary():
    """累加超预算封批；恰好到预算不封。"""
    urls = _urls(3)
    # 每块正文 100 字符 → 约 1.5×300=450 token；预算 900 恰好装 2 块
    bodies = {u.url: "x" * 100 for u in urls}
    batches = plan_classification_batches(
        urls, bodies=bodies, token_budget=900, max_batch_size=100
    )
    assert [len(b) for b in batches] == [2, 1]


def test_plan_batches_single_block_over_budget_alone():
    """单块超预算独占一批，不强行截断正文。"""
    urls = _urls(3)
    bodies = {urls[0].url: "y" * 10_000, urls[1].url: "z" * 10, urls[2].url: "w" * 10}
    batches = plan_classification_batches(
        urls, bodies=bodies, token_budget=1_000, max_batch_size=100
    )
    assert [len(b) for b in batches] == [1, 2]


def test_plan_batches_max_batch_size_gate():
    """max_batch_size 为 token 预算之外的第二道闸门。"""
    urls = _urls(5)
    bodies = {u.url: "a" for u in urls}
    batches = plan_classification_batches(
        urls, bodies=bodies, token_budget=1_000_000, max_batch_size=2
    )
    assert [len(b) for b in batches] == [2, 2, 1]


def test_plan_batches_rejects_invalid_arguments():
    urls = _urls(1)
    with pytest.raises(ValueError):
        plan_classification_batches(
            urls, bodies={}, token_budget=0, max_batch_size=10
        )
    with pytest.raises(ValueError):
        plan_classification_batches(
            urls, bodies={}, token_budget=1000, max_batch_size=0
        )
