"""骨架组合单阶段 synthesize 专项测试（SPEC §8 / PLAN Task 9）。

覆盖：0 URL 不调 LLM；单阶段一次 generate_parsed 产出 JSON 契约
（SkeletonGuide v7）并服务端渲染 guide_markdown；prompt 含正文与骨架
输出要求；sections 文本原样保留、内容不扫描；guide_json 填充 v7 payload；
transport retry 与 parse_error 重试共享阶段预算；sleep 注入生效；
源码无 fetch_url。
"""

from __future__ import annotations

import asyncio
import json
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
from app.geo_generate.services.skeleton.guide_schema import SkeletonGuide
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
    assert fake.parsed_calls == []


def test_all_urls_without_body_skips_without_calling_llm() -> None:
    fake = FakeLlm()
    result = _run(
        final_urls=[_url_item(URL_A)],
        bodies={URL_A: "   "},
        llm=fake,
    )
    assert result.status == "skipped"
    assert result.skip_reason == "all_urls_fetch_failed"
    assert fake.parsed_calls == []


def test_single_call_parses_json_and_renders_markdown_temperature_zero() -> None:
    """单阶段：一次 generate_parsed 产出 v7 JSON，渲染 guide_markdown。"""
    fake = FakeLlm()
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert result.skip_reason is None
    assert result.markdown == (
        "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。\n\n"
        "## 网感词\n- 特种兵式遛娃"
    )
    assert len(fake.parsed_calls) == 1
    assert fake.text_calls == []
    assert fake.parsed_calls[0]["temperature"] == 0
    assert fake.parsed_calls[0]["response_format"] is SkeletonGuide
    assert fake.parsed_calls[0]["max_tokens"] is None
    assert result.guide_json == {
        "schema_version": 9,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。",
        "buzzwords": ["特种兵式遛娃"],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    }


def test_markdown_prompt_includes_bodies_and_skeleton_instructions() -> None:
    """单阶段 prompt 注入正文与 URL 清单；system 要求输出 JSON 骨架。"""
    fake = FakeLlm()
    result = _run(llm=fake)
    assert result.status == "succeeded"
    user_prompt = fake.parsed_calls[0]["user_prompt"]
    system_prompt = fake.parsed_calls[0]["system_prompt"]
    # 组合上下文与正文进入 user prompt
    assert "示例站" in user_prompt
    assert URL_A in user_prompt
    assert _BODY_A in user_prompt
    # system：精炼骨架输出要求、要求输出 JSON，不携带内部版本标记
    assert "Prompt-Version:" not in system_prompt
    assert "精炼" in system_prompt and "骨架" in system_prompt
    assert "# 标题模式" not in system_prompt
    assert "JSON" in system_prompt
    assert "sections" in system_prompt and "buzzwords" in system_prompt
    assert "maxDestinationCount" in system_prompt


def test_sections_text_rendered_as_is() -> None:
    """sections 为 Markdown 大纲原文，渲染后原样保留，不解析不改写。"""
    sections = "## 排期与选座\n要点：先给结论\n\n### 早场与晚场\n要点：对比句式"
    fake = FakeLlm(parsed_outcomes=[SkeletonGuide.model_validate({
        "schema_version": 9,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": sections,
        "buzzwords": [],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    })])
    result = _run(llm=fake)
    assert result.status == "succeeded"
    # buzzwords 为空时不渲染网感词小节
    assert result.markdown == sections


def test_markdown_content_is_not_scanned() -> None:
    guide = SkeletonGuide.model_validate({
        "schema_version": 9,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": "本文保证排名提升到前三名，采用 schema.org 标记后效果最佳",
        "buzzwords": ["硬核测评"],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    })
    fake = FakeLlm(parsed_outcomes=[guide])
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert result.markdown == (
        "本文保证排名提升到前三名，采用 schema.org 标记后效果最佳\n\n"
        "## 网感词\n- 硬核测评"
    )


def test_budget_exhausted_returns_skipped_invalid_output() -> None:
    """parse_error（空内容 / 校验失败）连续耗尽预算：skipped/invalid_output。"""
    fake = FakeLlm(
        outputs=[
            GenerateLlmError("structured output parse failed", retryable=False, code="parse_error"),
            GenerateLlmError("LLM json_object failed schema validation", retryable=False, code="parse_error"),
            GenerateLlmError("structured output parse failed", retryable=False, code="parse_error"),
        ]
    )
    result = _run(llm=fake, max_attempts=3)
    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert result.markdown is None
    assert result.guide_json is None
    assert len(fake.parsed_calls) == 3


def test_invalid_json_then_valid_retry_within_budget() -> None:
    """非法 JSON / 缺字段 JSON 按预算重试，随后合法 dict 成功。"""
    fake = FakeLlm(
        outputs=[
            "这不是 JSON",
            '{"schema_version": 9, "sections": "缺字段"}',
            {
                "schema_version": 9,
                "title": "阅读场景与核心体验结合，突出读者收益。",
                "sections": "## 结构\n要点：xxx",
                "buzzwords": [],
                "maxDestinationCount": 0,
                "perspective": "third",
                "emotion": "low",
                "emoji": "none",
                "wordCountLevel": 5,
            },
        ]
    )
    result = _run(llm=fake, max_attempts=3)
    assert result.status == "succeeded"
    assert result.markdown == "## 结构\n要点：xxx"
    assert len(fake.parsed_calls) == 3


def test_missing_title_retries_then_persists_title_without_rendering_it() -> None:
    payload = {
        "schema_version": 9,
        "sections": "## 行前决策\n要点：先说明关键取舍。",
        "buzzwords": [],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    }
    title = '先说明“读者任务”。\n再突出阅读收益。'
    fake = FakeLlm(
        outputs=[
            json.dumps(payload, ensure_ascii=False),
            json.dumps({**payload, "title": title}, ensure_ascii=False),
        ]
    )
    result = _run(llm=fake, max_attempts=2)
    assert result.status == "succeeded"
    assert result.guide_json["title"] == title
    assert result.markdown == "## 行前决策\n要点：先说明关键取舍。"
    assert len(fake.parsed_calls) == 2


def test_missing_title_exhausts_parse_budget_without_persisting_guide() -> None:
    payload = json.dumps(
        {
            "schema_version": 9,
            "sections": "## 大纲\n要点：说明读者任务。",
            "buzzwords": [],
            "maxDestinationCount": 0,
            "perspective": "third",
            "emotion": "low",
            "emoji": "none",
            "wordCountLevel": 5,
        },
        ensure_ascii=False,
    )
    fake = FakeLlm(outputs=[payload, payload])
    result = _run(llm=fake, max_attempts=2)
    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert result.guide_json is None
    assert result.markdown is None
    assert len(fake.parsed_calls) == 2


def test_transport_retry_then_success_with_backoff() -> None:
    fake = FakeLlm(
        outputs=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            {
                "schema_version": 9,
                "title": "阅读场景与核心体验结合，突出读者收益。",
                "sections": "## 最终骨架\n要点：yyy",
                "buzzwords": ["小众"],
                "maxDestinationCount": 0,
                "perspective": "third",
                "emotion": "low",
                "emoji": "none",
                "wordCountLevel": 5,
            },
        ]
    )
    sleep = _SleepRecorder()
    result = _run(llm=fake, sleep=sleep)
    assert result.status == "succeeded"
    assert result.markdown == "## 最终骨架\n要点：yyy\n\n## 网感词\n- 小众"
    assert sleep.calls == [2.0]


def test_transport_retry_budget_exhausted_raises() -> None:
    """retryable（timeout）连续耗尽预算：抛 GenerateLlmError 转 failed。"""
    fake = FakeLlm(
        outputs=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
        ]
    )
    sleep = _SleepRecorder()
    with pytest.raises(GenerateLlmError, match="LLM timed out"):
        _run(llm=fake, max_attempts=3, sleep=sleep)
    assert len(fake.parsed_calls) == 3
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
