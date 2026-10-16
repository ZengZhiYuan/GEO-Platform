"""统一 Agent LLM 客户端测试。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest
from openai import APITimeoutError, RateLimitError

from app.geo_monitoring.agents.llm import (
    AgentLLMClient,
    AgentLLMConfig,
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
    TransportNetworkError,
    TransportRateLimitError,
    TransportTimeoutError,
    create_agent_llm_client,
)
from app.geo_monitoring.agents import llm as llm_module
from app.geo_monitoring.agents.schemas import (
    DomainSourceTypeLLMOutput,
)
from app.core.exceptions import BusinessException
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_monitoring.services.analysis import build_agent_llm_config, run_analysis
from tests.test_config import make_settings


API_KEY = "sk-agent-test-secret"
BASE_URL = "https://agent-llm.test/v1"
MODEL = "agent-model"


def _config(**overrides: Any) -> AgentLLMConfig:
    defaults = {
        "base_url": BASE_URL,
        "api_key": API_KEY,
        "model": MODEL,
        "timeout_seconds": 5.0,
        "max_attempts": 3,
        "retry_base_seconds": 0.5,
        "retry_max_delay_seconds": 2.0,
        "retry_jitter_seconds": 0.25,
        "max_input_chars": 200,
    }
    defaults.update(overrides)
    return AgentLLMConfig(**defaults)


def _recommendation_payload(**overrides: Any) -> dict[str, Any]:
    payload = {"items": []}
    payload.update(overrides)
    return payload


def _completion(content: str, *, usage: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test-1",
        "model": MODEL,
        "choices": [{"message": {"content": content}}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _timeout_error() -> APITimeoutError:
    request = httpx.Request("POST", f"{BASE_URL}/chat/completions")
    return APITimeoutError(request)


def _rate_limit_error(retry_after: str | None = None) -> RateLimitError:
    request = httpx.Request("POST", f"{BASE_URL}/chat/completions")
    headers = {} if retry_after is None else {"retry-after": retry_after}
    response = httpx.Response(429, request=request, headers=headers)
    return RateLimitError("rate limited", response=response, body=None)


class FakeTransport:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if not self._responses:
            raise RuntimeError("no more fake responses")
        result = self._responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _request(**overrides: Any) -> AgentLLMRequest:
    defaults = {
        "template_key": "classify_domain_source_types",
        "variables": {"items_json": "[]"},
        "output_schema": DomainSourceTypeLLMOutput,
        "agent_code": "classify_domain_source_types",
        "request_id": "req-agent-1",
        "run_id": 1,
        "platform_code": "qwen",
        "failure_context": LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
            operation="classify_domain_source_types",
            request_id="req-agent-1",
            biz_type="monitor_run",
            biz_id="1",
            project_id=3,
            run_id=1,
            platform_code="qwen",
        ),
    }
    defaults.update(overrides)
    return AgentLLMRequest(**defaults)


async def _no_sleep(_delay_seconds: float) -> None:
    return None


def _zero_jitter(_lower: float, _upper: float) -> float:
    return 0.0


def _client(transport: FakeTransport, **config_overrides: Any) -> AgentLLMClient:
    return create_agent_llm_client(
        _config(**config_overrides),
        transport=transport,
        sleep=_no_sleep,
        random_uniform=_zero_jitter,
    )


def test_openai_chat_transport_disables_sdk_retries(monkeypatch):
    captured: dict[str, Any] = {}

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(llm_module, "AsyncOpenAI", FakeAsyncOpenAI)

    llm_module.OpenAIChatTransport(
        base_url=BASE_URL,
        api_key=API_KEY,
        timeout_seconds=5.0,
    )

    assert captured["max_retries"] == 0


def test_agent_llm_client_aclose_closes_transport():
    closed: list[bool] = []

    class _ClosingTransport(FakeTransport):
        async def aclose(self) -> None:
            closed.append(True)

    client = _client(_ClosingTransport(responses=[]))

    asyncio.run(client.aclose())

    assert closed == [True]


def test_agent_llm_client_aclose_noop_when_transport_has_no_aclose():
    # DashScope 传输层无异步 HTTP 客户端；close 应为空操作且不抛错
    client = _client(FakeTransport(responses=[]))

    asyncio.run(client.aclose())


def test_openai_chat_transport_aclose_closes_sdk_client(monkeypatch):
    closed: list[bool] = []

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(llm_module, "AsyncOpenAI", FakeAsyncOpenAI)
    transport = llm_module.OpenAIChatTransport(
        base_url=BASE_URL,
        api_key=API_KEY,
        timeout_seconds=5.0,
    )

    asyncio.run(transport.aclose())

    assert closed == [True]


def test_openai_chat_transport_aclose_falls_back_to_coroutine_close_when_sdk_lacks_aclose(
    monkeypatch,
):
    # openai 1.109.x 移除 AsyncOpenAI.aclose，且 close() 本身返回协程，必须被等待
    closed: list[bool] = []

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(llm_module, "AsyncOpenAI", FakeAsyncOpenAI)
    transport = llm_module.OpenAIChatTransport(
        base_url=BASE_URL,
        api_key=API_KEY,
        timeout_seconds=5.0,
    )

    asyncio.run(transport.aclose())

    assert closed == [True]


def test_openai_chat_transport_aclose_tolerates_sync_close_returning_none(monkeypatch):
    # 兼容 close() 为普通同步函数、返回 None 的 SDK 变体
    closed: list[bool] = []

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(llm_module, "AsyncOpenAI", FakeAsyncOpenAI)
    transport = llm_module.OpenAIChatTransport(
        base_url=BASE_URL,
        api_key=API_KEY,
        timeout_seconds=5.0,
    )

    asyncio.run(transport.aclose())

    assert closed == [True]


def test_success_structured_output():
    transport = FakeTransport(
        [_completion(json.dumps(_recommendation_payload(), ensure_ascii=False))]
    )
    client = _client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert isinstance(result.parsed, DomainSourceTypeLLMOutput)
    assert result.parsed.items == []
    assert result.prompt_version == "1.2.0"
    assert result.input_metadata["prompt_version"] == "1.2.0"
    assert result.input_metadata["agent_code"] == "classify_domain_source_types"
    assert result.input_metadata["template_key"] == "classify_domain_source_types"
    assert result.model == MODEL
    assert result.prompt_tokens == 10
    assert result.completion_tokens == 5
    assert len(transport.calls) == 1
    assert transport.calls[0]["model"] == MODEL
    assert transport.calls[0]["temperature"] == 0


def test_timeout_retries_then_fails():
    transport = FakeTransport([_timeout_error(), _timeout_error(), _timeout_error()])
    client = _client(transport)

    with pytest.raises(AgentLLMError) as exc_info:
        asyncio.run(client.generate_structured(_request()))

    assert exc_info.value.category == AgentLLMErrorCategory.TIMEOUT
    assert exc_info.value.attempts == 3
    assert len(transport.calls) == 3


def test_rate_limit_retry_then_success():
    transport = FakeTransport(
        [
            _rate_limit_error(),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = _client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 2


def test_retry_waits_with_exponential_backoff_before_next_call():
    transport = FakeTransport(
        [
            TransportTimeoutError("connection reset"),
            TransportNetworkError("network reset"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    sleeps: list[float] = []
    calls_at_sleep: list[int] = []
    jitters = iter([0.1, 0.2])

    async def record_sleep(delay_seconds: float) -> None:
        calls_at_sleep.append(len(transport.calls))
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(max_attempts=3),
        transport=transport,
        sleep=record_sleep,
        random_uniform=lambda _lower, _upper: next(jitters),
    )

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 3
    assert calls_at_sleep == [1, 2]
    assert sleeps == pytest.approx([0.6, 1.2])


@pytest.mark.parametrize(
    ("retry_after", "expected_delay"),
    [("3", 3.1), (None, 0.6), ("invalid", 0.6)],
)
def test_rate_limit_uses_usable_retry_after_then_jitter(retry_after, expected_delay):
    transport = FakeTransport(
        [
            _rate_limit_error(retry_after),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(max_attempts=2),
        transport=transport,
        sleep=record_sleep,
        random_uniform=lambda _lower, _upper: 0.1,
    )

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert sleeps == pytest.approx([expected_delay])


def test_provider_error_is_not_retried():
    transport = FakeTransport([RuntimeError("provider rejected request")])
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(),
        transport=transport,
        sleep=record_sleep,
        random_uniform=_zero_jitter,
    )

    with pytest.raises(AgentLLMError) as exc_info:
        asyncio.run(client.generate_structured(_request()))

    assert exc_info.value.category == AgentLLMErrorCategory.PROVIDER
    assert exc_info.value.attempts == 1
    assert len(transport.calls) == 1
    assert sleeps == []


def test_network_retry_exhaustion_preserves_category_and_actual_attempts():
    transport = FakeTransport([TransportNetworkError("reset")] * 3)
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(),
        transport=transport,
        sleep=record_sleep,
        random_uniform=_zero_jitter,
    )

    with pytest.raises(AgentLLMError) as exc_info:
        asyncio.run(client.generate_structured(_request()))

    assert exc_info.value.category == AgentLLMErrorCategory.NETWORK
    assert exc_info.value.attempts == 3
    assert len(transport.calls) == 3
    assert sleeps == pytest.approx([0.5, 1.0])


def test_retry_warning_records_delay_and_exception_type_without_secret(caplog):
    transport = FakeTransport(
        [
            TransportNetworkError(f"connection failed for {API_KEY}"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = create_agent_llm_client(
        _config(max_attempts=2),
        transport=transport,
        sleep=_no_sleep,
        random_uniform=lambda _lower, _upper: 0.125,
    )

    with caplog.at_level(logging.WARNING, logger="app.geo_monitoring.agents.llm"):
        asyncio.run(client.generate_structured(_request()))

    retries = [
        record
        for record in caplog.records
        if record.getMessage().startswith("agent llm retry scheduled")
    ]
    assert len(retries) == 1
    assert retries[0].attempt == 1
    assert retries[0].next_delay_ms == 625
    assert retries[0].exception_type == "TransportNetworkError"
    assert retries[0].exc_info is None
    assert API_KEY not in caplog.text


def test_transport_rate_limit_uses_retry_after_seconds():
    transport = FakeTransport(
        [
            TransportRateLimitError("rate limited", retry_after_seconds=4),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(max_attempts=2),
        transport=transport,
        sleep=record_sleep,
        random_uniform=lambda _lower, _upper: 0.2,
    )

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert sleeps == pytest.approx([4.2])


@pytest.mark.parametrize(
    "retry_after",
    ["-1", "nan", "inf", "Infinity", "-Infinity"],
)
def test_rate_limit_invalid_retry_after_falls_back_to_backoff(retry_after):
    transport = FakeTransport(
        [
            _rate_limit_error(retry_after),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    sleeps: list[float] = []

    async def record_sleep(delay_seconds: float) -> None:
        sleeps.append(delay_seconds)

    client = create_agent_llm_client(
        _config(max_attempts=2),
        transport=transport,
        sleep=record_sleep,
        random_uniform=_zero_jitter,
    )

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert sleeps == pytest.approx([0.5])


def test_parse_failure_after_retried_main_call_counts_all_transport_calls():
    # 主调用 network 失败 1 次后成功返回非法 JSON，repair 内 timeout 重试耗尽：
    # 实际 transport 调用 = 主 2 + repair 2 = 4；审计 attempts 必须反映真实总数
    transport = FakeTransport(
        [
            TransportNetworkError("reset"),
            _completion("not-json"),
            _timeout_error(),
            _timeout_error(),
        ]
    )
    client, sink = _failure_sink_client(transport, max_attempts=2)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMFailure)
    assert result.error_code == "parse_failed"
    assert len(sink) == 1
    record = sink[0]
    assert record.error_category == "timeout"
    assert record.repair_attempted is True
    assert record.attempts == 4


def test_invalid_json_repair_once_success():
    transport = FakeTransport(
        [
            _completion("not-json"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = _client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 2
    assert transport.calls[1]["messages"][-1]["role"] == "user"
    assert "修正" in transport.calls[1]["messages"][-1]["content"]


def test_invalid_json_repair_still_fails():
    transport = FakeTransport(
        [
            _completion("still-not-json"),
            _completion("{bad json"),
        ]
    )
    client = _client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMFailure)
    assert result.repair_attempted is True
    assert result.error_code == "parse_failed"
    assert result.raw_text is not None
    assert result.prompt_version == "1.2.0"
    assert "parse" in result.error_message.lower() or "json" in result.error_message.lower()


def test_missing_fields_repair_once_success():
    transport = FakeTransport(
        [
            _completion(json.dumps({"items": [{"domain": "", "source_type": "x"}]}, ensure_ascii=False)),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = _client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 2


def test_missing_fields_repair_still_fails():
    transport = FakeTransport(
        [
            _completion(json.dumps({"items": [{"domain": "", "source_type": "x"}]}, ensure_ascii=False)),
            _completion(json.dumps({"items": [{"domain": "", "source_type": "x"}]}, ensure_ascii=False)),
        ]
    )
    client, sink = _failure_sink_client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMFailure)
    assert result.repair_attempted is True
    assert result.error_code == "validation_failed"
    # Schema 校验失败：首次与 repair 的校验错误必须分别记录在诊断字段
    assert len(sink) == 1
    record = sink[0]
    assert "validation" in record.initial_parse_error.lower()
    assert record.repair_raw_response is not None
    assert "validation" in record.repair_parse_error.lower()


def test_logs_redact_api_key_and_truncates_input(caplog: pytest.LogCaptureFixture):
    long_answer = "A" * 500
    transport = FakeTransport(
        [_completion(json.dumps(_recommendation_payload(), ensure_ascii=False))]
    )
    client = _client(transport, max_input_chars=50)

    with caplog.at_level(logging.INFO, logger="app.geo_monitoring.agents.llm"):
        asyncio.run(
            client.generate_structured(
                _request(variables={"items_json": long_answer})
            )
        )

    log_text = caplog.text
    assert API_KEY not in log_text
    assert long_answer not in log_text
    assert "truncated" in log_text.lower() or "..." in log_text


def test_input_metadata_records_truncation():
    long_answer = "B" * 300
    transport = FakeTransport(
        [_completion(json.dumps(_recommendation_payload(), ensure_ascii=False))]
    )
    client = _client(transport, max_input_chars=80)

    result = asyncio.run(
        client.generate_structured(_request(variables={"items_json": long_answer}))
    )

    assert isinstance(result, AgentLLMResult)
    assert result.input_metadata["input_truncated"] is True
    assert result.input_metadata["original_input_chars"] == len(long_answer)


def test_domain_source_type_output_schema():
    transport = FakeTransport(
        [
            _completion(
                json.dumps(
                    {"items": [{"domain": "example.com", "source_type": "news_media"}]},
                    ensure_ascii=False,
                )
            )
        ]
    )
    client = _client(transport)

    result = asyncio.run(
        client.generate_structured(
            _request(
                variables={"items_json": '[{"domain": "example.com"}]'},
            )
        )
    )

    assert isinstance(result.parsed, DomainSourceTypeLLMOutput)
    assert result.parsed.items[0].domain == "example.com"


def test_build_agent_llm_config_raises_when_settings_incomplete(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_BASE_URL="",
        AGENT_LLM_API_KEY="",
        AGENT_LLM_MODEL="",
    )

    with pytest.raises(BusinessException, match="AGENT_LLM_BASE_URL") as exc_info:
        build_agent_llm_config(settings)

    assert exc_info.value.code == 50301
    assert "test-agent-key" not in exc_info.value.message
    assert "sk-" not in exc_info.value.message


def test_build_agent_llm_config_does_not_leak_api_key_in_error_message(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_BASE_URL="https://agent.example.test/v1",
        AGENT_LLM_API_KEY="sk-leaked-should-not-appear",
        AGENT_LLM_MODEL="",
    )

    with pytest.raises(BusinessException, match="AGENT_LLM_MODEL") as exc_info:
        build_agent_llm_config(settings)

    assert "sk-leaked-should-not-appear" not in exc_info.value.message


def test_build_agent_llm_config_returns_explicit_settings(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_BASE_URL="https://agent.example.test/v1",
        AGENT_LLM_API_KEY=API_KEY,
        AGENT_LLM_MODEL=MODEL,
        AGENT_LLM_PROVIDER="openai_compatible",
        AGENT_LLM_MAX_ATTEMPTS=4,
        AGENT_LLM_RETRY_BASE_SECONDS=0.25,
        AGENT_LLM_RETRY_MAX_DELAY_SECONDS=1.5,
        AGENT_LLM_RETRY_JITTER_SECONDS=0.1,
    )

    config = build_agent_llm_config(settings)

    assert config.base_url == "https://agent.example.test/v1"
    assert config.api_key == API_KEY
    assert config.model == MODEL
    assert config.provider == "openai_compatible"
    assert config.max_attempts == 4
    assert config.retry_base_seconds == pytest.approx(0.25)
    assert config.retry_max_delay_seconds == pytest.approx(1.5)
    assert config.retry_jitter_seconds == pytest.approx(0.1)


def test_run_analysis_accepts_explicit_fake_llm_client(session_factory, monkeypatch):
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        llm = FakeLLMClient()
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))

        with session_factory() as db:
            result = run_analysis(db, seeded["run_id"], llm_client=llm)

        assert result["analysis_status"] in {"completed", "partial_success", "failed", "skipped"}
    finally:
        shutdown_id_generator()


def test_extra_body_passed_on_main_call():
    transport = FakeTransport(
        [_completion(json.dumps(_recommendation_payload(), ensure_ascii=False))]
    )
    client = _client(transport)

    result = asyncio.run(
        client.generate_structured(
            _request(extra_body={"enable_thinking": True})
        )
    )

    assert isinstance(result, AgentLLMResult)
    assert transport.calls[0]["extra_body"] == {"enable_thinking": True}


def test_extra_body_absent_when_not_provided():
    transport = FakeTransport(
        [_completion(json.dumps(_recommendation_payload(), ensure_ascii=False))]
    )
    client = _client(transport)

    asyncio.run(client.generate_structured(_request()))

    assert "extra_body" not in transport.calls[0]


def test_agent_llm_config_defaults_domain_classifier_json_mode_off():
    assert _config().domain_classifier_json_mode_enabled is False


def test_build_agent_llm_config_reads_json_mode_switch(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_BASE_URL=BASE_URL,
        AGENT_LLM_API_KEY=API_KEY,
        AGENT_LLM_MODEL=MODEL,
        AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED=True,
    )

    config = build_agent_llm_config(settings)

    assert config.domain_classifier_json_mode_enabled is True


@pytest.mark.parametrize(
    ("global_enabled", "request_enabled", "expected"),
    [
        (False, False, {"enable_thinking": False}),
        (True, False, {"enable_thinking": False}),
        (False, True, {"enable_thinking": False}),
        (
            True,
            True,
            {
                "enable_thinking": False,
                "response_format": {"type": "json_object"},
            },
        ),
    ],
)
def test_json_mode_requires_global_and_request_switches(
    global_enabled, request_enabled, expected
):
    transport = FakeTransport([_completion(json.dumps(_recommendation_payload()))])
    client = _client(
        transport, domain_classifier_json_mode_enabled=global_enabled
    )
    original = {"enable_thinking": False}
    asyncio.run(
        client.generate_structured(
            _request(extra_body=original, enable_json_mode=request_enabled)
        )
    )
    assert transport.calls[0]["extra_body"] == expected
    assert original == {"enable_thinking": False}


def test_extra_body_inherited_on_repair_call_with_json_mode():
    # 双开关开启时：repair 调用必须携带与主调用相同的有效 extra_body
    transport = FakeTransport(
        [
            _completion("not-json"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = _client(transport, domain_classifier_json_mode_enabled=True)

    result = asyncio.run(
        client.generate_structured(
            _request(
                extra_body={"enable_thinking": False},
                enable_json_mode=True,
            )
        )
    )

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 2
    assert transport.calls[0]["extra_body"] == {
        "enable_thinking": False,
        "response_format": {"type": "json_object"},
    }
    assert transport.calls[1]["extra_body"] == transport.calls[0]["extra_body"]


def test_extra_body_absent_on_repair_when_plain_request():
    # 普通请求没有 extra_body：主调用与 repair 调用都不携带该参数
    transport = FakeTransport(
        [
            _completion("not-json"),
            _completion(json.dumps(_recommendation_payload(), ensure_ascii=False)),
        ]
    )
    client = _client(transport)

    result = asyncio.run(client.generate_structured(_request()))

    assert isinstance(result, AgentLLMResult)
    assert len(transport.calls) == 2
    assert "extra_body" not in transport.calls[0]
    assert "extra_body" not in transport.calls[1]


def _failure_sink_client(
    transport: FakeTransport, **config_overrides: Any
) -> tuple[AgentLLMClient, list[Any]]:
    sink: list[Any] = []

    class CapturingSink:
        def __init__(self, store: list[Any]) -> None:
            self._store = store

        def __call__(self, record: Any) -> None:
            self._store.append(record)

    client = create_agent_llm_client(
        _config(**config_overrides),
        transport=transport,
        failure_sink=CapturingSink(sink),
        sleep=_no_sleep,
        random_uniform=_zero_jitter,
    )
    return client, sink


def test_unconfigured_client_emits_config_failure_with_zero_attempts():
    from app.geo_monitoring.agents.llm import UnconfiguredAgentLLMClient

    captured = []
    client = UnconfiguredAgentLLMClient(
        missing_fields=("AGENT_LLM_MODEL",), failure_sink=captured.append
    )
    result = asyncio.run(
        client.generate_structured(
            _request(
                failure_context=LLMCallContext.new(
                    source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
                    operation="classify_domain_source_types",
                    biz_type="monitor_run",
                    biz_id="7",
                    run_id=7,
                )
            )
        )
    )
    assert result.error_code == "agent_llm_not_configured"
    assert len(captured) == 1
    record = captured[0]
    assert record.error_category == "config"
    assert record.failure_stage == "setup"
    assert record.error_code == "agent_llm_not_configured"
    assert record.attempts == 0
    assert record.run_id == 7
    assert record.operation == "classify_domain_source_types"


def test_success_call_does_not_emit_failure_sink():
    transport = FakeTransport([_completion('{"items": []}')])
    client, sink = _failure_sink_client(transport)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMResult)
    assert sink == []


def test_parse_failure_emits_record_with_raw_response_and_repair():
    # 非法 JSON：首次解析失败，repair 调用自身遇传输失败（transport 只有一条响应，
    # 第二次调用抛 provider 错误）——落库分类按真实传输分类，error_code 仍为 parse_failed
    transport = FakeTransport([_completion("not-json-at-all")])
    client, sink = _failure_sink_client(transport)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)
    assert result.error_code == "parse_failed"
    assert len(sink) == 1
    record = sink[0]
    assert record.run_id == 1
    assert record.platform_code == "qwen"
    assert record.operation == "classify_domain_source_types"
    assert record.request_id == "req-agent-1"
    # Codex P1：解析/修复最终失败属 parse 阶段，非传输 invoke
    assert record.failure_stage == "parse"
    assert record.error_category == "provider"
    assert record.raw_response == "not-json-at-all"
    assert record.repair_attempted is True
    assert record.rendered_prompt is not None
    assert "items" in record.rendered_prompt
    # 首次解析错误必须记录；repair 未得到响应时对应字段保持 NULL
    assert record.initial_parse_error is not None
    assert "json" in record.initial_parse_error.lower()
    assert record.repair_raw_response is None
    assert record.repair_parse_error is None


def test_provider_error_emits_record_with_category_provider():
    transport = FakeTransport([RuntimeError("boom")])
    client, sink = _failure_sink_client(transport)

    import asyncio

    with pytest.raises(AgentLLMError):
        asyncio.run(client.generate_structured(_request()))
    assert len(sink) == 1
    record = sink[0]
    assert record.failure_stage == "invoke"
    assert record.error_category == "provider"
    assert record.attempts == 1
    assert record.raw_response is None
    assert record.repair_attempted is False


def test_timeout_after_retries_emits_record_with_attempts():
    transport = FakeTransport([_timeout_error(), _timeout_error()])
    client, sink = _failure_sink_client(transport, max_attempts=2)

    import asyncio

    with pytest.raises(AgentLLMError):
        asyncio.run(client.generate_structured(_request()))
    assert len(sink) == 1
    assert sink[0].error_category == "timeout"
    assert sink[0].attempts == 2


def test_rendered_prompt_truncated_to_max_failure_log_chars():
    transport = FakeTransport([_completion("not-json")])
    client, sink = _failure_sink_client(transport, max_failure_log_chars=50)

    import asyncio

    asyncio.run(client.generate_structured(_request(variables={"items_json": "长" * 500})))
    assert len(sink) == 1
    assert len(sink[0].rendered_prompt) <= 50


class _RepairFailingTransport:
    """首个调用返回非法 JSON completion；后续调用抛传输异常（模拟 repair 阶段失败）。"""

    def __init__(self, error: Exception) -> None:
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return _completion("not-json")
        raise self._error


def test_repair_transport_failure_emits_real_category():
    # 首次解析失败触发 repair，repair 调用本身遇到传输层失败（timeout 重试耗尽）
    transport = _RepairFailingTransport(_timeout_error())
    client, sink = _failure_sink_client(transport, max_attempts=2)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)
    # 调用点语义不变：error_code 仍按初始解析错误归类
    assert result.error_code == "parse_failed"
    assert len(sink) == 1
    record = sink[0]
    # 落库分类按真实传输分类，而不是 parse
    assert record.error_category == "timeout"
    assert record.repair_attempted is True
    # attempts 反映失败链路总传输尝试次数：主调用 1 次 + repair 内 timeout 重试 2 次
    assert record.attempts == 3
    # repair 未得到任何响应：repair 诊断字段保持 NULL，只有首次解析错误被记录
    assert record.initial_parse_error is not None
    assert record.repair_raw_response is None
    assert record.repair_parse_error is None


def test_repair_output_still_invalid_counts_attempts():
    # repair 调用本身成功但输出仍非法：attempts = 主调用 1 + repair 1 = 2
    transport = FakeTransport(
        [_completion("not-json"), _completion("still-not-json")]
    )
    client, sink = _failure_sink_client(transport)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)
    assert len(sink) == 1
    record = sink[0]
    assert record.repair_attempted is True
    assert record.attempts == 2
    # 初始解析错误与 repair 原文/解析错误逐条可区分
    assert record.raw_response == "not-json"
    assert "json" in record.initial_parse_error.lower()
    assert record.repair_raw_response == "still-not-json"
    assert "json" in record.repair_parse_error.lower()
    assert record.error_message == record.repair_parse_error


def test_empty_main_response_keeps_raw_response_empty():
    # 主调用成功取得响应但内容为空字符串（HTTP 200 空内容），repair 也失败：
    # raw_response 必须保留 ""（主调用有响应），与传输层失败无响应（NULL）区分
    transport = FakeTransport([_completion(""), _completion("")])
    client, sink = _failure_sink_client(transport)

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)
    assert len(sink) == 1
    record = sink[0]
    assert record.raw_response == ""
    assert record.initial_parse_error is not None
    assert record.repair_raw_response == ""
    assert record.repair_parse_error is not None


def test_failure_log_redacts_api_key_across_truncation_boundary():
    # 脱敏必须先于截断：key 跨截断边界时不得以明文片段入库。
    # items_json 位于 user prompt 中部（模板其后还有规则后缀），因此直接用同一
    # 渲染函数算出 key 在原始 prompt 中的位置，把截断窗口精确落在 key 内部
    # （旧顺序「先截断后脱敏」会残留 key 头部明文片段）。
    import asyncio

    from app.geo_monitoring.agents.prompts import render_prompt

    items_json = API_KEY + "x" * 100  # 119 字符 < max_input_chars=200，不会被输入截断
    system_prompt, user_prompt, _ = render_prompt(
        "classify_domain_source_types", {"items_json": items_json}
    )
    raw = system_prompt + "\n\n" + user_prompt
    key_pos = raw.index(API_KEY)

    # _truncate_text 截断时尾部替换为 "..."（窗口实际覆盖 max_chars-3 个字符），
    # 取 max_chars = key_pos + 10 使窗口覆盖 key 前 7 个字符：
    # 旧顺序残留明文片段 "sk-agen"；新顺序先整体脱敏，截断点落在 [REDACTED] 内。
    key_head = API_KEY[:7]

    transport = FakeTransport([_completion("not-json")])
    client, sink = _failure_sink_client(
        transport, max_failure_log_chars=key_pos + 10, api_key=API_KEY
    )
    asyncio.run(
        client.generate_structured(
            _request(variables={"items_json": items_json})
        )
    )
    record_prompt = sink[0].rendered_prompt
    assert "..." in record_prompt  # 确认截断确实发生，边界测试非空转
    assert key_head not in record_prompt


def test_sink_exception_is_swallowed():
    def _broken_sink(_record: Any) -> None:
        raise RuntimeError("sink down")

    client = create_agent_llm_client(
        _config(),
        transport=FakeTransport([_completion("not-json")]),
        failure_sink=_broken_sink,
    )

    import asyncio

    result = asyncio.run(client.generate_structured(_request()))
    assert isinstance(result, AgentLLMFailure)  # 日志故障不影响调用方结果
