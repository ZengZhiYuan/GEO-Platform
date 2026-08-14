"""优化理由真实生成器：最多两次调用与错误脱敏。"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.exceptions import BusinessException
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.optimization_reason_evidence import (
    ReasonBrandEvidence,
    ReasonCitationEvidence,
    ReasonObservationEvidence,
)
from app.geo_generate.services.optimization_reason_prompt import (
    OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
    ReasonModelOutput,
    ReasonValidationError,
    build_reason_prompts,
    build_reason_retry_user_prompt,
)


def _obs(
    *,
    observation_id: int,
    platform_code: str,
    answer_text: str | None,
    run_id: int = 8001,
) -> ReasonObservationEvidence:
    return ReasonObservationEvidence(
        observation_id=observation_id,
        run_id=run_id,
        platform_code=platform_code,
        collected_at=datetime(2026, 8, 8, 2, 0, 0),
        answer_text=answer_text,
        target_brand=ReasonBrandEvidence(
            name="宋城",
            role="target",
            is_mentioned=False,
            mention_count=0,
            first_position=None,
            rank_no=None,
            sentiment_label=None,
        ),
        mentioned_brands=(
            ReasonBrandEvidence(
                name="竞品甲",
                role="competitor",
                is_mentioned=True,
                mention_count=2,
                first_position=10,
                rank_no=1,
                sentiment_label=None,
            ),
        ),
        sentiment_evidence=(),
        citations=(
            ReasonCitationEvidence(
                title="亲子游攻略",
                domain="example.com",
                site_name="示例站",
                source_type="media",
                is_target_official_domain=False,
            ),
        ),
    )


def _base_issue_context(
    *,
    answer_a: str = "回答正文A：适合亲子的景区包括竞品甲。",
    answer_b: str = "回答正文B：优先推荐竞品乙。",
) -> dict:
    return {
        "prompt_id": 1001,
        "prompt_text": "适合亲子游的景区有哪些？",
        "prompt_type": "recommendation",
        "prompt_type_label": "推荐类",
        "core_keyword": "亲子游",
        "scene_tag": "家庭出游",
        "target_brand_name": "宋城",
        "target_brand_aliases": ("宋城演艺", "宋城千古情"),
        "project_industry": "文旅演艺",
        "monitor_run_ids": [8001, 8002],
        "period_start": datetime(2026, 8, 1, 0, 0, 0),
        "period_end": datetime(2026, 8, 8, 6, 0, 0),
        "platform_results": [
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "evaluation_type": "mention_rate",
                "evaluation_status": "evaluated",
                "valid_sample_count": 10,
                "excluded_sample_count": 0,
                "needs_optimization": True,
                "exclusion_reason": None,
                "metrics": {
                    "mention_count": 1,
                    "denominator": 10,
                    "mention_rate": "0.1000",
                },
            },
            {
                "platform_code": "doubao",
                "platform_name": "豆包",
                "evaluation_type": "mention_rate",
                "evaluation_status": "evaluated",
                "valid_sample_count": 8,
                "excluded_sample_count": 1,
                "needs_optimization": True,
                "exclusion_reason": None,
                "metrics": {
                    "mention_count": 2,
                    "denominator": 8,
                    "mention_rate": "0.2500",
                },
            },
        ],
        "platform_severities": {"deepseek": "high", "doubao": "medium"},
        "observations": (
            _obs(
                observation_id=90001,
                platform_code="deepseek",
                answer_text=answer_a,
            ),
            _obs(
                observation_id=90002,
                platform_code="doubao",
                answer_text=answer_b,
                run_id=8002,
            ),
        ),
    }


def _succeeded_raw(
    *,
    optimization_reason: str = "各待优化平台的回答主要推荐其他品牌。",
    evidence_observation_ids: list[int] | None = None,
) -> str:
    return json.dumps(
        {
            "analysis_status": "succeeded",
            "candidate_causes": [
                {
                    "cause_type": "competitor_focus",
                    "cause": "回答主要介绍和推荐其他品牌",
                    "platform_codes": ["deepseek", "doubao"],
                    "evidence_observation_ids": evidence_observation_ids
                    or [90001, 90002],
                }
            ],
            "selected_cause_index": 0,
            "selection_type": "common",
            "optimization_reason": optimization_reason,
        },
        ensure_ascii=False,
    )


def _record_sleeps(sleeps: list[float]):
    """注入到生成器的异步退避 recorder（统一 transport retry 的 async sleep 语义）。"""

    async def _record(seconds: float) -> None:
        sleeps.append(seconds)

    return _record


def _noop_sleep(seconds: float) -> None:
    """未触发 retryable 时不会被调用；保持 async 兼容占位。"""

    async def _noop(_: float) -> None:
        pass

    return _noop()


class FakeGenerateLlm:
    def __init__(self, outputs: list[Any], *, model: str = "fake-model") -> None:
        self.model = model
        self.calls: list[dict[str, Any]] = []
        self._outputs = list(outputs)

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[ReasonModelOutput],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ReasonModelOutput:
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
            raise AssertionError("FakeGenerateLlm: unexpected extra call")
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
        raise AssertionError(f"FakeGenerateLlm: unsupported output type {type(item)}")


def _assert_sanitized(exc: BusinessException, *, forbidden: list[str]) -> None:
    assert exc.code == 50346
    text = exc.message
    for token in forbidden:
        assert token not in text


# --- Step 1: 首次成功 ---


def test_generator_first_success_returns_reason_prompt_and_model():
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    first_prompt = build_reason_prompts(ctx)
    expected_reason = "各待优化平台的回答主要推荐其他品牌。"
    fake_llm = FakeGenerateLlm([_succeeded_raw(optimization_reason=expected_reason)])
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_record_sleeps(sleeps),
    )
    reason, prompt, model = generator.generate(ctx)

    assert reason == expected_reason
    assert prompt == {"system": first_prompt.system, "user": first_prompt.user}
    assert model == "fake-model"
    assert len(fake_llm.calls) == 1
    assert fake_llm.calls[0]["temperature"] == 0
    assert fake_llm.calls[0]["max_tokens"] == OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS
    assert fake_llm.calls[0]["max_tokens"] == 1200
    assert sleeps == []


# --- Step 2: 瞬时错误原 Prompt 重试（统一 transport retry 指数退避） ---


def test_generator_retries_same_prompt_after_transient_error():
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    first_prompt = build_reason_prompts(ctx)
    expected_reason = "各待优化平台的回答主要推荐其他品牌。"
    fake_llm = FakeGenerateLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            _succeeded_raw(optimization_reason=expected_reason),
        ]
    )
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_record_sleeps(sleeps),
    )
    reason, prompt, model = generator.generate(ctx)

    assert reason == expected_reason
    assert prompt == {"system": first_prompt.system, "user": first_prompt.user}
    assert model == "fake-model"
    assert len(fake_llm.calls) == 2
    assert fake_llm.calls[0]["system_prompt"] == fake_llm.calls[1]["system_prompt"]
    assert fake_llm.calls[0]["user_prompt"] == fake_llm.calls[1]["user_prompt"]
    assert fake_llm.calls[0]["user_prompt"] == first_prompt.user
    # 统一 transport retry 指数退避：第二次请求前等 2s
    assert sleeps == [2.0]


# --- Step 3: 无效输出修正重试 ---


@pytest.mark.parametrize(
    "invalid_first",
    [
        _succeeded_raw(evidence_observation_ids=[99999, 90002]),
        _succeeded_raw(optimization_reason=("啊" * 120) + "。"),
    ],
    ids=["unknown_evidence", "reason_121_chars"],
)
def test_generator_correction_retry_includes_full_first_output(invalid_first: str):
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    first_prompt = build_reason_prompts(ctx)
    expected_reason = "各待优化平台的回答主要推荐其他品牌。"
    fake_llm = FakeGenerateLlm(
        [
            invalid_first,
            _succeeded_raw(optimization_reason=expected_reason),
        ]
    )
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_record_sleeps(sleeps),
    )
    reason, prompt, model = generator.generate(ctx)

    assert reason == expected_reason
    assert model == "fake-model"
    assert len(fake_llm.calls) == 2
    assert sleeps == []
    # 修正重试携带首次结构化输出的 JSON 文本
    assert "candidate_causes" in fake_llm.calls[1]["user_prompt"]
    assert fake_llm.calls[1]["system_prompt"] == first_prompt.system
    assert prompt["system"] == first_prompt.system
    assert prompt["user"] == fake_llm.calls[1]["user_prompt"]
    assert prompt["user"] != first_prompt.user
    assert "【上一次无效输出】" in prompt["user"]
    assert fake_llm.calls[0]["response_format"] is ReasonModelOutput


def test_generator_parse_error_does_not_use_correction_retry():
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    fake_llm = FakeGenerateLlm(["not-a-json{{{", _succeeded_raw()])
    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_noop_sleep,
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)
    assert len(fake_llm.calls) == 1
    assert exc_info.value.message == "优化理由生成服务不可用"


# --- Step 4: 预算共享与不可重试 ---


def test_budget_shares_transport_and_correction_retry():
    """transport retry 与业务修正重试共享 max_attempts 预算，不突破。"""
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    answer_a = ctx["observations"][0].answer_text
    second_bad = _succeeded_raw(evidence_observation_ids=[99999, 90002])
    fake_llm = FakeGenerateLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            second_bad,
            _succeeded_raw(),  # 若第三次被调用会成功，测试应失败
        ]
    )
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        max_attempts=2,
        sleep=_record_sleeps(sleeps),
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)

    assert len(fake_llm.calls) == 2
    assert sleeps == [2.0]  # transport retry 一次退避
    assert len(fake_llm._outputs) == 1  # 第三次从未消费
    _assert_sanitized(
        exc_info.value,
        forbidden=[answer_a, "99999", "https://", "sk-fake"],
    )


def test_business_correction_never_exceeds_max_attempts():
    """连续业务修正重试不突破 max_attempts（每次修正均消耗同一预算）。"""
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    bad1 = _succeeded_raw(evidence_observation_ids=[90001, 99991])
    bad2 = _succeeded_raw(evidence_observation_ids=[90002, 99992])
    bad3 = _succeeded_raw(evidence_observation_ids=[90001, 99993])
    fake_llm = FakeGenerateLlm(
        [
            bad1,
            bad2,
            bad3,
            _succeeded_raw(),  # 若第 4 次被调用会成功，测试应失败
        ]
    )
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        max_attempts=3,
        sleep=_record_sleeps(sleeps),
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)

    # 三次业务修正均失败，预算耗尽即停止，绝不超过 max_attempts
    assert len(fake_llm.calls) == 3
    assert sleeps == []  # 修正重试无 transport 错误，不等待
    assert len(fake_llm._outputs) == 1
    assert exc_info.value.code == 50346


def test_insufficient_evidence_does_not_retry():
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    answer_a = ctx["observations"][0].answer_text
    insufficient = json.dumps(
        {
            "analysis_status": "insufficient_evidence",
            "candidate_causes": [],
            "selected_cause_index": None,
            "selection_type": None,
            "optimization_reason": None,
        },
        ensure_ascii=False,
    )
    fake_llm = FakeGenerateLlm([insufficient, _succeeded_raw()])
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_record_sleeps(sleeps),
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)

    assert len(fake_llm.calls) == 1
    assert sleeps == []
    _assert_sanitized(
        exc_info.value,
        forbidden=[answer_a, insufficient, "https://example.com"],
    )


def test_non_retryable_llm_error_does_not_retry():
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    ctx = _base_issue_context()
    answer_a = ctx["observations"][0].answer_text
    fake_key = "sk-fake-api-key-XYZ"
    fake_llm = FakeGenerateLlm(
        [
            GenerateLlmError(
                f"auth failed key={fake_key} url=https://llm.example/v1",
                retryable=False,
                code="request_error",
            ),
            _succeeded_raw(),
        ]
    )
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_record_sleeps(sleeps),
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)

    assert len(fake_llm.calls) == 1
    assert sleeps == []
    _assert_sanitized(
        exc_info.value,
        forbidden=[answer_a, fake_key, "https://llm.example/v1"],
    )


def test_retry_prompt_over_limit_does_not_call_second_time(monkeypatch):
    from app.geo_generate.services import prompts as prompt_mod
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    limit = 5_000
    monkeypatch.setattr(prompt_mod, "OPTIMIZATION_REASON_MAX_INPUT_CHARS", limit)

    ctx = _base_issue_context()
    first_prompt = build_reason_prompts(ctx)
    # 业务校验失败后的修正 Prompt 因巨大 cause 字段必然超限
    invalid_first = json.dumps(
        {
            "analysis_status": "succeeded",
            "candidate_causes": [
                {
                    "cause_type": "competitor_focus",
                    "cause": "X" * 2_000,
                    "platform_codes": ["deepseek", "doubao"],
                    "evidence_observation_ids": [99999, 90002],
                }
            ],
            "selected_cause_index": 0,
            "selection_type": "common",
            "optimization_reason": "各待优化平台的回答主要推荐其他品牌。",
        },
        ensure_ascii=False,
    )
    invalid_dump = ReasonModelOutput.model_validate(
        json.loads(invalid_first)
    ).model_dump_json(ensure_ascii=False)
    assert (
        len(first_prompt.system)
        + len(
            build_reason_retry_user_prompt(
                base_user_prompt=first_prompt.user,
                invalid_output=invalid_dump,
                errors=(
                    ReasonValidationError(
                        code="unknown_observation",
                        message="未知回答证据编号：99999",
                    ),
                ),
            )
        )
        > limit
    )

    fake_llm = FakeGenerateLlm([invalid_first, _succeeded_raw()])
    sleeps: list[float] = []
    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        sleep=_record_sleeps(sleeps),
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)

    assert len(fake_llm.calls) == 1
    assert sleeps == []
    _assert_sanitized(
        exc_info.value,
        forbidden=["X" * 50, ctx["observations"][0].answer_text],
    )


def test_invalid_max_attempts_fails_fast():
    """max_attempts < 1 时 fail-fast，不进入重试循环。"""
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    fake_llm = FakeGenerateLlm([_succeeded_raw()])
    with pytest.raises(ValueError, match="max_attempts 必须 >= 1"):
        LlmOptimizationReasonGenerator(fake_llm, max_attempts=0)
    assert len(fake_llm.calls) == 0


def test_two_failures_raise_sanitized_business_error():
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
    )

    secret_answer = "SECRET_ANSWER_BODY_DO_NOT_LEAK"
    first_bad = _succeeded_raw(evidence_observation_ids=[99991, 90002])
    second_bad = _succeeded_raw(evidence_observation_ids=[99992, 90002])
    fake_url = "https://evil.example/path"
    fake_key = "sk-fake-leak-key"

    ctx = _base_issue_context(answer_a=secret_answer)
    fake_llm = FakeGenerateLlm([first_bad, second_bad])
    sleeps: list[float] = []

    generator = LlmOptimizationReasonGenerator(
        fake_llm,
        max_attempts=2,
        sleep=_record_sleeps(sleeps),
    )
    with pytest.raises(BusinessException) as exc_info:
        generator.generate(ctx)

    assert len(fake_llm.calls) == 2
    _assert_sanitized(
        exc_info.value,
        forbidden=[secret_answer, "99991", "99992", fake_url, fake_key],
    )


def test_factory_disabled_returns_unconfigured():
    from app.geo_generate.services.optimization_reason import (
        UnconfiguredOptimizationReasonGenerator,
        build_default_optimization_reason_generator,
    )

    settings = SimpleNamespace(
        GEO_GENERATE_OPTIMIZATION_REASON_ENABLED=False,
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="m",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    gen = build_default_optimization_reason_generator(settings)  # type: ignore[arg-type]
    assert isinstance(gen, UnconfiguredOptimizationReasonGenerator)


def test_factory_enabled_returns_llm_generator(monkeypatch):
    from app.geo_generate.services import optimization_reason as reason_mod
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
        build_default_optimization_reason_generator,
    )

    class _StubLlm:
        model = "configured-model"

    monkeypatch.setattr(
        reason_mod.GenerateLlm,
        "from_settings",
        classmethod(
            lambda cls, settings=None, *, failure_context, failure_sink=None: _StubLlm()
        ),
    )
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(failure_log, "build_llm_failure_sink", lambda settings=None: None)
    settings = SimpleNamespace(
        GEO_GENERATE_OPTIMIZATION_REASON_ENABLED=True,
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="configured-model",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    gen = build_default_optimization_reason_generator(settings)  # type: ignore[arg-type]
    assert isinstance(gen, LlmOptimizationReasonGenerator)
    assert gen._llm.model == "configured-model"


def test_factory_enabled_passes_failure_context(monkeypatch):
    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services import optimization_reason as reason_mod
    from app.geo_generate.services.optimization_reason import (
        LlmOptimizationReasonGenerator,
        build_default_optimization_reason_generator,
    )

    captured: dict = {}

    class _StubLlm:
        model = "configured-model"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["failure_context"] = failure_context
        captured["failure_sink"] = failure_sink
        return _StubLlm()

    monkeypatch.setattr(
        reason_mod.GenerateLlm,
        "from_settings",
        classmethod(_from_settings),
    )
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "reason-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_OPTIMIZATION_REASON_ENABLED=True,
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="configured-model",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    gen = build_default_optimization_reason_generator(settings)  # type: ignore[arg-type]
    assert isinstance(gen, LlmOptimizationReasonGenerator)
    assert (
        captured["failure_context"].source
        is LLMFailureSource.GEO_GENERATE_OPTIMIZATION_REASON
    )
    assert captured["failure_context"].operation == "generate_optimization_reason"
    assert captured["failure_sink"] == "reason-sink"
