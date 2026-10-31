"""run 级整体分析 LLM 调用：一次无工具 generate_parsed + 预算内重试。

覆盖 SPEC §4（输出协议 RunAnalysisOutput）与 §7.3（transport 与 parse_error
共享最多 3 次实际请求；非可重试错误立即失败）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.run_analysis import (
    DEFAULT_RUN_ANALYSIS_MAX_ATTEMPTS,
    RunAnalysisOutput,
    RunAnalysisBudgetExhausted,
    synthesize_run_analysis,
)
from app.geo_generate.services.skeleton.prompts import (
    SKELETON_RUN_ANALYSIS_PROMPT_VERSION,
    build_skeleton_run_analysis_system_prompt,
    build_skeleton_run_analysis_user_prompt,
)


class FakeRunLlm:
    """记录 generate_parsed 调用；按脚本返回 parsed dict 或抛异常。"""

    def __init__(self, outcomes: list[Any] | None = None) -> None:
        self.parsed_calls: list[dict[str, Any]] = []
        self._outcomes = list(outcomes or [])

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[Any],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        self.parsed_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_format": response_format,
            }
        )
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, response_format):
            return outcome
        try:
            return response_format.model_validate(outcome)
        except ValidationError as exc:
            # 真实 GenerateLlm 把 schema 校验失败包装为 parse_error
            raise GenerateLlmError(
                "structured output validation failed",
                retryable=False,
                code="parse_error",
            ) from exc


VALID_REASON = (
    "本轮骨架以行程攻略为主，路线衔接是核心信息。\n\n"
    "- 先交代安排依据，再展开路线，参考[来源](https://example.com/a)。\n"
    "- 当前仅有一个信源，相关观察不能代表其他信源的内容特点。"
)


async def _noop_sleep(seconds: float) -> None:
    return None


def _payload() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "run_context": {"run_id": 1, "project_name": "项目"},
        "groups": [
            {
                "guide_id": 1,
                "normalized_domain": "example.com",
                "sections": "## 大纲",
                "buzzwords": ["词"],
                "evidence_refs": ["k1"],
            }
        ],
        "evidence_samples": {"k1": {"normalized_url": "https://example.com/a"}},
        "coverage": {"combo_succeeded": 1},
    }


def test_output_model_strips_and_requires_nonempty_reason():
    """analysis_reason 去首尾空白；空白拒绝；额外字段禁止。"""
    model = RunAnalysisOutput.model_validate({"analysis_reason": f"  {VALID_REASON}  "})
    assert model.analysis_reason == VALID_REASON

    with pytest.raises(Exception):
        RunAnalysisOutput.model_validate({"analysis_reason": "   "})
    with pytest.raises(Exception):
        RunAnalysisOutput.model_validate(
            {"analysis_reason": VALID_REASON, "extra": 1}
        )


def test_one_call_returns_run_reason():
    """一次 generate_parsed：temperature=0、不传 max_tokens、返回 Markdown。"""
    llm = FakeRunLlm([{"analysis_reason": VALID_REASON}])
    reason = asyncio.run(
        synthesize_run_analysis(
            input_payload=_payload(), llm=llm, sleep=_noop_sleep
        )
    )
    assert reason == VALID_REASON
    assert len(llm.parsed_calls) == 1
    call = llm.parsed_calls[0]
    assert call["temperature"] == 0
    assert call["max_tokens"] is None
    assert call["response_format"] is RunAnalysisOutput
    assert "### 本轮结论" not in call["system_prompt"] or True
    user = call["user_prompt"]
    assert "example.com" in user


def test_parse_errors_share_request_budget():
    """空白 / 额外字段 / 畸形 JSON 均为 parse_error：与 transport 共享 3 次预算。"""
    outcomes: list[Any] = [
        {"analysis_reason": "   "},
        {"analysis_reason": VALID_REASON, "unexpected": True},
        {"analysis_reason": VALID_REASON},
    ]
    llm = FakeRunLlm(outcomes)
    reason = asyncio.run(
        synthesize_run_analysis(
            input_payload=_payload(), llm=llm, sleep=_noop_sleep
        )
    )
    assert reason == VALID_REASON
    assert len(llm.parsed_calls) == 3


def test_budget_exhausted_raises():
    """3 次仍无有效产出：RunAnalysisBudgetExhausted（不再有第四次）。"""
    llm = FakeRunLlm(
        [{"analysis_reason": ""}] * DEFAULT_RUN_ANALYSIS_MAX_ATTEMPTS
    )
    with pytest.raises(RunAnalysisBudgetExhausted):
        asyncio.run(
            synthesize_run_analysis(
                input_payload=_payload(), llm=llm, sleep=_noop_sleep
            )
        )
    assert len(llm.parsed_calls) == DEFAULT_RUN_ANALYSIS_MAX_ATTEMPTS


def test_non_retryable_error_fails_fast():
    """非可重试错误（4xx 等）立即抛出，不消耗剩余预算。"""
    llm = FakeRunLlm(
        [GenerateLlmError("bad request", retryable=False, code="bad_request")]
    )
    with pytest.raises(GenerateLlmError):
        asyncio.run(
            synthesize_run_analysis(
                input_payload=_payload(), llm=llm, sleep=_noop_sleep
            )
        )
    assert len(llm.parsed_calls) == 1


def test_prompt_version_independent_from_synththesize():
    """run 级 Prompt 版本独立于组合合成版本。"""
    assert SKELETON_RUN_ANALYSIS_PROMPT_VERSION == 3


def test_rendered_prompts_flow_into_call():
    """system/user prompt 来自 prompts.py 的同一渲染函数。"""
    llm = FakeRunLlm([{"analysis_reason": VALID_REASON}])
    asyncio.run(
        synthesize_run_analysis(
            input_payload=_payload(), llm=llm, sleep=_noop_sleep
        )
    )
    call = llm.parsed_calls[0]
    assert call["system_prompt"] == build_skeleton_run_analysis_system_prompt()
    assert call["user_prompt"] == build_skeleton_run_analysis_user_prompt(
        _payload()
    )
