"""骨架两阶段无工具 synthesize 专项测试（SPEC §8 / PLAN Task 9）。

覆盖：0 URL 不调 LLM；JSON 阶段使用 JSON object（generate_parsed）；
prompt 含 JSON Schema；JSON 结构错误带错误摘要修正；Markdown 纯文本
不解析、内容不扫描；默认最坏 6 次实际请求；transport retry 与结构
修正共享阶段预算；sleep 注入生效；源码无 fetch_url。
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
from app.geo_generate.services.skeleton.guide_schema import (
    GuideJson,
    dump_guide_json,
)
from app.geo_generate.services.skeleton.synthesize import (
    DEFAULT_MAX_ATTEMPTS,
    synthesize_combo,
)

URL_A = "https://example.com/a"
URL_B = "https://example.com/b"


class _SleepRecorder:
    """记录 sleep 收到的每次延迟秒数，不真正等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def _valid_guide() -> GuideJson:
    return GuideJson.model_validate(
        {
            "schema_version": 2,
            "title_pattern": "{主题}+{价值}",
            "sections": [
                {
                    "heading_pattern": "为什么选择{主题}",
                    "purpose": "概括核心价值",
                    "subsections": [
                        {
                            "heading_pattern": "技术呈现：{技术}+{效果}",
                            "purpose": "说明具体技术与效果",
                        }
                    ],
                }
            ],
        }
    )


def _schema_error(detail: str) -> GenerateLlmError:
    return GenerateLlmError(
        "LLM json_object failed schema validation",
        retryable=False,
        code="parse_error",
        detail=detail,
    )


class FakeLlm:
    """Fake GenerateLlm：按脚本返回或抛异常，记录每次调用参数。"""

    def __init__(
        self,
        *,
        parsed_outcomes: list[Any] | None = None,
        text_outcomes: list[Any] | None = None,
    ) -> None:
        self.parsed_outcomes = list(parsed_outcomes or [])
        self.text_outcomes = list(text_outcomes or [])
        self.parsed_calls: list[dict[str, Any]] = []
        self.text_calls: list[dict[str, Any]] = []

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[GuideJson],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> GuideJson:
        self.parsed_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if not self.parsed_outcomes:
            return _valid_guide()
        outcome = self.parsed_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, GuideJson):
            return outcome
        return response_format.model_validate(outcome)

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        self.text_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if not self.text_outcomes:
            return "# 默认写作指导 Markdown"
        outcome = self.text_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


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
        bodies={URL_A: "这是被 AI 引用的文章正文。\n\n包含实际内容。"},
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
    assert fake.parsed_calls == []
    assert fake.text_calls == []


def test_json_stage_uses_generate_parsed_with_temperature_zero() -> None:
    fake = FakeLlm()
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert result.skip_reason is None
    assert result.markdown == "# 默认写作指导 Markdown"
    # JSON 阶段必须走 generate_parsed（JSON object 模式），Markdown 阶段走 generate_text
    assert len(fake.parsed_calls) == 1
    assert fake.parsed_calls[0]["temperature"] == 0
    assert len(fake.text_calls) == 1
    assert fake.text_calls[0]["temperature"] == 0


def test_json_prompt_embeds_schema_and_prior_roles() -> None:
    fake = FakeLlm()
    _run(llm=fake)
    system = fake.parsed_calls[0]["system_prompt"]
    # guide_json_schema_for_prompt() 的 JSON 序列化关键路径
    assert '"schema_version"' in system
    assert '"sections"' in system
    assert '"title_pattern"' in system
    # 类型先验 role 仅作为内部结构参考出现在 Prompt 中（不进 schema）
    assert '"hook"' in system or "hook" in system
    assert '"steps"' in system or "steps" in system
    # 明确只返回一个 JSON object
    assert "只输出一个 JSON object" in system or "JSON object" in system
    # 类型先验（form_howto 先验含 steps）
    assert "steps" in system


def test_json_prompt_embeds_v2_schema_and_hierarchy_rules() -> None:
    """JSON 阶段 system prompt 使用 v2 版本串、内嵌 subsections schema 与 H2/H3 层级说明。"""
    fake = FakeLlm()
    _run(llm=fake)
    system = fake.parsed_calls[0]["system_prompt"]
    assert "skeleton_synthesize_v2" in system
    assert '"subsections"' in system
    assert "H2" in system
    assert "H3" in system
    # 类型先验仅供内部结构参考，且不得要求输出 role
    assert "不输出" in system and "role" in system
    # v1 字段不得再出现在 JSON 阶段要求中
    assert '"overall_fill_guidance"' not in system
    assert '"citation_hotspot"' not in system
    assert '"source_observations"' not in system


def test_markdown_prompt_and_result_share_compact_v2_payload() -> None:
    """Markdown Prompt 注入与成功结果使用同一规范化 v2 payload。"""
    fake = FakeLlm(parsed_outcomes=[_valid_guide()])
    result = _run(llm=fake)
    markdown_user = fake.text_calls[0]["user_prompt"]
    assert '"schema_version": 2' in markdown_user
    assert '"subsections"' in markdown_user
    assert '"order"' not in markdown_user
    assert '"role"' not in markdown_user
    assert result.guide_json["schema_version"] == 2
    assert result.guide_json == dump_guide_json(_valid_guide())


def test_markdown_prompt_and_result_omit_empty_subsections() -> None:
    """无 H3 的 guide：Markdown Prompt 与成功结果都省略空 subsections。"""
    guide = GuideJson.model_validate(
        {
            "schema_version": 2,
            "title_pattern": "{主题}+{价值}",
            "sections": [
                {"heading_pattern": "为什么选择{主题}", "purpose": "概括核心价值"},
            ],
        }
    )
    fake = FakeLlm(parsed_outcomes=[guide])
    result = _run(llm=fake)
    markdown_user = fake.text_calls[0]["user_prompt"]
    assert '"subsections"' not in markdown_user
    assert result.guide_json == dump_guide_json(guide)
    assert '"subsections"' not in json.dumps(result.guide_json, ensure_ascii=False)


def test_json_schema_error_retries_with_error_summary() -> None:
    fake = FakeLlm(
        parsed_outcomes=[
            _schema_error("sections: Field required"),
            _valid_guide(),
        ]
    )
    result = _run(llm=fake)
    assert result.status == "succeeded"
    assert len(fake.parsed_calls) == 2
    # 修正 prompt 携带上一轮错误摘要
    second_user = fake.parsed_calls[1]["user_prompt"]
    assert "sections: Field required" in second_user
    # 原始输入仍保留
    assert URL_A in second_user
    # 首轮 prompt 不含修正段
    assert "校验失败原因" not in fake.parsed_calls[0]["user_prompt"]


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


def test_worst_case_six_requests_succeeds() -> None:
    """JSON 3 次（修正 2 + 成功 1）+ Markdown 3 次（空 2 + 成功 1）= 6 次实际请求。"""
    fake = FakeLlm(
        parsed_outcomes=[
            _schema_error("sections: Field required"),
            _schema_error("title_pattern.template: Field required"),
            _valid_guide(),
        ],
        text_outcomes=[
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
            "# 最终写作指导",
        ],
    )
    sleep = _SleepRecorder()
    result = _run(llm=fake, sleep=sleep)
    assert result.status == "succeeded"
    assert len(fake.parsed_calls) == 3
    assert len(fake.text_calls) == 3
    assert sleep.calls == []


def test_json_budget_exhausted_returns_skipped_invalid_output() -> None:
    fake = FakeLlm(
        parsed_outcomes=[
            _schema_error("a"),
            _schema_error("b"),
            _schema_error("c"),
        ]
    )
    result = _run(llm=fake, max_attempts=3)
    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert result.markdown is None
    assert len(fake.parsed_calls) == 3
    assert len(fake.text_calls) == 0


def test_markdown_budget_exhausted_returns_skipped_invalid_output() -> None:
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
    assert len(fake.parsed_calls) == 1
    assert len(fake.text_calls) == 3


def test_transport_retry_shares_budget_with_structure_correction() -> None:
    """retryable 消耗预算后剩余不足时不再做结构修正：2 次预算耗尽转 skipped。"""
    fake = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            _schema_error("sections: Field required"),
        ]
    )
    sleep = _SleepRecorder()
    result = _run(llm=fake, max_attempts=2, sleep=sleep)
    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert len(fake.parsed_calls) == 2
    assert len(fake.text_calls) == 0
    assert sleep.calls == [2.0]


def test_json_retryable_budget_exhausted_raises_not_invalid_output() -> None:
    """JSON 阶段 retryable（timeout）连续耗尽预算：抛 GenerateLlmError 转 failed，
    而非 invalid_output（仅结构修正失败才转 skipped）。"""
    fake = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
        ]
    )
    sleep = _SleepRecorder()
    with pytest.raises(GenerateLlmError, match="LLM timed out"):
        _run(llm=fake, max_attempts=3, sleep=sleep)
    assert len(fake.parsed_calls) == 3
    assert len(fake.text_calls) == 0
    assert sleep.calls == [2.0, 4.0]


def test_sleep_injected_for_transport_backoff() -> None:
    fake = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError("LLM timed out", retryable=True, code="timeout"),
            _valid_guide(),
        ]
    )
    sleep = _SleepRecorder()
    result = _run(llm=fake, sleep=sleep)
    assert result.status == "succeeded"
    assert sleep.calls == [2.0]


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
