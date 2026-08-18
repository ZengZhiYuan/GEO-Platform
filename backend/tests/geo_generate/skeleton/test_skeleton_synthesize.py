"""骨架组合单阶段 synthesize 专项测试（SPEC §8 / PLAN Task 9）。

覆盖：0 URL 不调 LLM；单阶段一次 generate_text 直接产出简短 Markdown 骨架；
prompt 含正文与骨架输出要求；Markdown 纯文本不解析、内容不扫描；guide_json
不再产出；transport retry 与空文本重试共享阶段预算；sleep 注入生效；
源码无 fetch_url。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
)
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.synthesize import (
    DEFAULT_MAX_ATTEMPTS,
    synthesize_combo,
)
from tests.geo_generate.skeleton.conftest import FakeLlm

URL_A = "https://example.com/a"
URL_B = "https://example.com/b"
_BODY_A = "这是被 AI 引用的文章正文。\n\n包含实际内容。"


class _SleepRecorder:
    """记录 sleep 收到的每次延迟秒数，不真正等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def _url_item(url: str = URL_A) -> ComboUrlInput:
    return ComboUrlInput(
        url=url,
        title=f"标题-{url.rsplit('/', 1)[-1]}",
        citation_count=2,
        ai_platform_counts={"deepseek": 1, "doubao": 1},
        quoted_texts=["被引片段"],
    )


def _combo(*urls: str) -> ComboInput:
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    return ComboInput(
        normalized_domain="example.com",
        site_name="示例站",
        article_type=article_type,
        urls=[_url_item(url) for url in urls],
    )


def _run(**kwargs: Any) -> ComboResult:
    """默认成功输入：单 URL 有正文；可按需覆盖。"""
    defaults = dict(
        combo=_combo(URL_A),
        final_urls=[_url_item(URL_A)],
        bodies={URL_A: _BODY_A},
        llm=FakeLlm(),
        max_attempts=DEFAULT_MAX_ATTEMPTS,
    )
    defaults.update(kwargs)
    return asyncio.run(synthesize_combo(**defaults))


def test_zero_final_urls_skips_without_calling_llm() -> None:
    fake = FakeLlm()
    result = _run(final_urls=[], bodies={}, llm=fake)
    assert result.status == "skipped"
    assert result.skip_reason == "all_urls_fetch_failed"
    assert result.markdown is None
    assert fake.text_calls == []


def test_all_urls_without_body_skips_without_calling_llm() -> None:
    fake = FakeLlm()
    result = _run(
        final_urls=[_url_item(URL_A)],
        bodies={URL_A: "   "},
        llm=fake,
    )
    assert result.status == "skipped"
    assert result.skip_reason == "all_urls_fetch_failed"
    assert fake.text_calls == []


def test_single_call_generates_markdown_with_temperature_zero() -> None:
    """单阶段：一次 generate_text 调用产出 Markdown 骨架，guide_json 不再生成。"""
    fake = FakeLlm()
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert result.skip_reason is None
    assert result.markdown == "# 默认写作指导 Markdown"
    assert len(fake.text_calls) == 1
    assert fake.text_calls[0]["temperature"] == 0
    assert result.guide_json is None


def test_markdown_prompt_includes_bodies_and_skeleton_instructions() -> None:
    """单阶段 prompt 注入正文与 URL 清单；system 要求输出简短骨架，不输出 JSON。"""
    fake = FakeLlm()
    result = _run(llm=fake)
    assert result.status == "succeeded"
    user_prompt = fake.text_calls[0]["user_prompt"]
    system_prompt = fake.text_calls[0]["system_prompt"]
    # 组合上下文与正文进入 user prompt
    assert "示例站" in user_prompt
    assert URL_A in user_prompt
    assert _BODY_A in user_prompt
    # system：版本串、简短骨架输出要求、不输出 JSON
    assert "Prompt-Version: skeleton_synthesize_v4" in system_prompt
    assert "简短" in system_prompt and "骨架" in system_prompt
    assert "标题模式" in system_prompt
    assert "不输出 JSON" in system_prompt


def test_markdown_returns_pure_text_unparsed() -> None:
    markdown = "# 标题\n\n- 列表项\n\n**加粗**\n\n> 引用"
    fake = FakeLlm(text_outcomes=[markdown])
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert result.markdown == markdown


def test_markdown_content_is_not_scanned() -> None:
    markdown = "本文保证排名提升到前三名，采用 schema.org 标记后效果最佳"
    fake = FakeLlm(text_outcomes=[markdown])
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert result.markdown == markdown


def test_budget_exhausted_returns_skipped_invalid_output() -> None:
    """空文本连续耗尽预算：skipped/invalid_output。"""
    fake = FakeLlm(
        text_outcomes=[
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
        ]
    )
    result = _run(llm=fake, max_attempts=3)
    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert result.markdown is None
    assert len(fake.text_calls) == 3


def test_transport_retry_then_success_with_backoff() -> None:
    fake = FakeLlm(
        text_outcomes=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            "# 最终写作指导",
        ]
    )
    sleep = _SleepRecorder()
    result = _run(llm=fake, sleep=sleep)
    assert result.status == "succeeded"
    assert result.markdown == "# 最终写作指导"
    assert sleep.calls == [2.0]


def test_transport_retry_budget_exhausted_raises() -> None:
    """retryable（timeout）连续耗尽预算：抛 GenerateLlmError 转 failed。"""
    fake = FakeLlm(
        text_outcomes=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
        ]
    )
    sleep = _SleepRecorder()
    with pytest.raises(GenerateLlmError, match="LLM timed out"):
        _run(llm=fake, max_attempts=3, sleep=sleep)
    assert len(fake.text_calls) == 3
    assert sleep.calls == [2.0, 4.0]


def test_success_fetch_summary_derived_from_bodies() -> None:
    result = _run(
        final_urls=[_url_item(URL_A), _url_item(URL_B)],
        bodies={URL_A: "有正文", URL_B: "也有正文"},
    )
    assert result.status == "succeeded"
    assert result.fetch_summary.attempted == 2
    assert result.fetch_summary.succeeded == 2
    assert result.fetch_summary.total == 2


def test_skipped_uses_passed_fetch_summary() -> None:
    summary = FetchSummary(
        total=3,
        attempted=3,
        succeeded=0,
        skipped=3,
        method_counts={},
    )
    result = _run(final_urls=[], bodies={}, fetch_summary=summary)
    assert result.status == "skipped"
    assert result.fetch_summary is summary


def test_synthesize_source_has_no_fetch_url() -> None:
    source = (
        Path(__file__).resolve().parents[3]
        / "app"
        / "geo_generate"
        / "services"
        / "skeleton"
        / "synthesize.py"
    ).read_text(encoding="utf-8")
    assert "fetch_url" not in source
    assert "fetch_once" not in source
    assert "tool" not in source.lower()
