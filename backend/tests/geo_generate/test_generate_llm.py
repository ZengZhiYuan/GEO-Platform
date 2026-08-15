"""生成域 LLM 封装与 AI 归纳提示词单测。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIConnectionError, APIError, APITimeoutError, RateLimitError
from pydantic import BaseModel, ConfigDict

from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_generate.services import llm as llm_module
from app.geo_generate.services.llm import (
    AsyncGenerateLlm,
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
    PreparedLlmRequest,
    prepare_parsed_request,
    prepare_text_request,
)
from app.geo_generate.services.prompts import (
    AI_SUMMARIZE_MAX_USER_PROMPT_CHARS,
    AI_SUMMARIZE_SYSTEM_PROMPT,
    build_ai_summarize_user_prompt,
)
from tests.test_config import make_settings


BASE_URL = "https://geo-generate-llm.test/v1"
API_KEY = "geo-generate-test-key"
MODEL = "geo-generate-model"


class _ProbeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ok"]
    value: int


class OutputModel(BaseModel):
    """用于锁定 parsed request 的 schema 注入与解析行为。"""

    value: str


def _async_client_returning(text: str) -> AsyncMock:
    """构造 chat.completions.create 返回指定文本的 AsyncMock 客户端。"""
    client = AsyncMock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )
    return client


def _async_client_raising(error: Exception) -> AsyncMock:
    """构造 chat.completions.create 抛指定异常的 AsyncMock 客户端。"""
    client = AsyncMock()
    client.chat.completions.create.side_effect = error
    return client


def _async_llm(client: Any, **overrides: Any) -> AsyncGenerateLlm:
    """构造 AsyncGenerateLlm 测试实例（默认 base_url / api_key / model）。"""
    values = dict(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )
    values.update(overrides)
    return AsyncGenerateLlm(client=client, **values)


def test_prepare_text_request_keeps_plain_fields() -> None:
    request = prepare_text_request(
        system_prompt="system",
        user_prompt="user",
        temperature=0,
        max_tokens=300,
    )
    assert isinstance(request, PreparedLlmRequest)
    assert request.system_prompt == "system"
    assert request.user_prompt == "user"
    assert request.response_format is None
    assert request.response_model is None
    assert request.temperature == 0
    assert request.max_tokens == 300
    assert request.prompt_chars == len("system") + len("user")


@pytest.mark.anyio
async def test_prepare_parsed_request_injects_schema_once_and_executes_same_request() -> None:
    request = prepare_parsed_request(
        system_prompt="system-marker",
        user_prompt="user-marker",
        response_model=OutputModel,
        temperature=0,
    )
    assert request.system_prompt.count("JSON Schema") == 1
    assert request.prompt_chars == len(request.system_prompt) + len(request.user_prompt)

    client = _async_client_returning('{"value":"ok"}')
    llm = _async_llm(client=client, timeout_seconds=1)
    result = await llm.generate_parsed(request, failure_context=_llm_context())
    assert result == OutputModel(value="ok")
    kwargs = client.chat.completions.create.await_args.kwargs
    assert kwargs["messages"][0]["content"] == request.system_prompt
    assert kwargs["messages"][1]["content"] == request.user_prompt
    assert kwargs["response_format"] == {"type": "json_object"}


@pytest.mark.anyio
async def test_generate_text_rejects_parsed_request() -> None:
    llm = _async_llm(client=_async_client_returning("ok"))
    request = prepare_parsed_request(
        system_prompt="s",
        user_prompt="u",
        response_model=OutputModel,
    )
    with pytest.raises(ValueError, match="text"):
        await llm.generate_text(request, failure_context=_llm_context())


@pytest.mark.anyio
async def test_generate_parsed_rejects_text_request() -> None:
    llm = _async_llm(client=_async_client_returning('{"value":"ok"}'))
    request = prepare_text_request(system_prompt="s", user_prompt="u")
    with pytest.raises(ValueError, match="parsed"):
        await llm.generate_parsed(request, failure_context=_llm_context())


@pytest.mark.anyio
async def test_async_llm_uses_explicit_context_for_business_failure() -> None:
    """report_business_failure 必须用显式 context，不串写最近一次调用 context。"""
    captured = []
    llm = _async_llm(
        client=_async_client_returning("ok"),
        failure_sink=captured.append,
    )
    call_ctx = _llm_context(operation="generate_competitor_aliases")
    failure_ctx = _llm_context(operation="parse_aliases_after_call")
    await llm.generate_text(
        prepare_text_request(system_prompt="s", user_prompt="u"),
        failure_context=call_ctx,
    )
    await llm.report_business_failure(
        failure_context=failure_ctx,
        error_category="parse",
        code="invalid_json",
        message="LLM alias output is not valid JSON",
        raw_response="not-json",
    )
    assert len(captured) == 1
    assert captured[0].call_id == failure_ctx.call_id
    assert captured[0].operation == "parse_aliases_after_call"


@pytest.mark.anyio
async def test_async_llm_runs_sync_sink_in_worker_thread() -> None:
    import threading

    thread_ids: list[int] = []
    llm = _async_llm(
        client=_async_client_raising(
            APITimeoutError(httpx.Request("POST", f"{BASE_URL}/chat/completions"))
        ),
        failure_sink=lambda record: thread_ids.append(threading.get_ident()),
    )
    with pytest.raises(GenerateLlmError, match="timed out"):
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )
    assert len(thread_ids) == 1
    assert thread_ids[0] != threading.get_ident()


@pytest.mark.anyio
async def test_async_sink_failure_does_not_affect_business() -> None:
    def _broken_sink(record: Any) -> None:
        raise RuntimeError("sink down")

    llm = _async_llm(
        client=_async_client_raising(
            APITimeoutError(httpx.Request("POST", f"{BASE_URL}/chat/completions"))
        ),
        failure_sink=_broken_sink,
    )
    # sink 抛错只记 warning，业务异常仍按既有映射抛出
    with pytest.raises(GenerateLlmError, match="timed out") as exc_info:
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )
    assert exc_info.value.code == "timeout"


@pytest.mark.anyio
async def test_async_llm_aclose_awaits_client_close_protocol() -> None:
    client = _async_client_returning("ok")
    llm = _async_llm(client=client)
    await llm.aclose()
    client.aclose.assert_awaited_once()


@pytest.mark.anyio
async def test_async_llm_context_manager_closes_client() -> None:
    client = _async_client_returning("ok")
    llm = _async_llm(client=client)
    async with llm:
        pass
    client.aclose.assert_awaited_once()


@pytest.mark.anyio
async def test_async_from_settings_records_missing_configuration() -> None:
    captured = []
    with pytest.raises(GenerateLlmNotConfiguredError):
        await AsyncGenerateLlm.from_settings(
            make_settings(GEO_GENERATE_LLM_MODEL=""),
            failure_context=_llm_context(),
            failure_sink=captured.append,
        )
    assert len(captured) == 1
    assert captured[0].failure_stage == "setup"
    assert captured[0].error_category == "config"
    assert captured[0].attempts == 0
    assert captured[0].source == LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS.value


@pytest.mark.anyio
async def test_async_from_settings_records_construction_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(**kwargs: Any) -> None:
        raise RuntimeError("async openai init failed")

    monkeypatch.setattr(llm_module, "AsyncOpenAI", _boom)
    captured = []
    with pytest.raises(GenerateLlmError):
        await AsyncGenerateLlm.from_settings(
            make_settings(
                GEO_GENERATE_LLM_BASE_URL=BASE_URL,
                GEO_GENERATE_LLM_API_KEY=API_KEY,
                GEO_GENERATE_LLM_MODEL=MODEL,
            ),
            failure_context=_llm_context(),
            failure_sink=captured.append,
        )
    assert len(captured) == 1
    assert captured[0].failure_stage == "setup"
    assert captured[0].error_category == "initialization"
    assert captured[0].attempts == 0
    assert "async openai init failed" in captured[0].error_message


@pytest.mark.anyio
async def test_async_from_settings_builds_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[tuple[Any, dict[str, Any]]] = []

    def _factory(**kwargs: Any) -> Any:
        client = _async_client_returning("# 品牌知识\n\n内容")
        created.append((client, kwargs))
        return client

    monkeypatch.setattr(llm_module, "AsyncOpenAI", _factory)
    llm = await AsyncGenerateLlm.from_settings(
        make_settings(
            GEO_GENERATE_LLM_BASE_URL=BASE_URL,
            GEO_GENERATE_LLM_API_KEY=API_KEY,
            GEO_GENERATE_LLM_MODEL=MODEL,
            GEO_GENERATE_LLM_TIMEOUT_SECONDS=45,
        ),
        failure_context=_llm_context(),
    )
    text = await llm.generate_text(
        prepare_text_request(system_prompt="s", user_prompt="u"),
        failure_context=_llm_context(),
    )
    assert text == "# 品牌知识\n\n内容"
    assert created[0][1]["timeout"] == 45.0


@pytest.mark.anyio
async def test_async_generate_text_classifies_and_records_sdk_failure() -> None:
    captured = []
    llm = _async_llm(
        client=_async_client_raising(
            APITimeoutError(httpx.Request("POST", f"{BASE_URL}/chat/completions"))
        ),
        failure_sink=captured.append,
    )
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )
    assert exc_info.value.retryable is True
    assert exc_info.value.code == "timeout"
    assert len(captured) == 1
    assert captured[0].failure_stage == "invoke"
    assert captured[0].error_category == "timeout"
    assert captured[0].attempts == 1
    assert captured[0].provider == "openai_compatible"
    assert captured[0].model == MODEL
    assert captured[0].started_at is not None
    assert captured[0].finished_at is not None
    assert captured[0].started_at <= captured[0].finished_at


@pytest.mark.anyio
async def test_async_generate_text_records_empty_content_as_parse() -> None:
    captured = []
    llm = _async_llm(
        client=_async_client_returning("   "),
        failure_sink=captured.append,
    )
    with pytest.raises(GenerateLlmError, match="empty"):
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )
    assert len(captured) == 1
    assert captured[0].failure_stage == "parse"
    assert captured[0].error_category == "parse"
    assert captured[0].attempts == 1


@pytest.mark.anyio
async def test_async_generate_parsed_schema_failure_records_raw_response() -> None:
    captured = []
    llm = _async_llm(
        client=_async_client_returning("not-json"),
        failure_sink=captured.append,
    )
    request = prepare_parsed_request(
        system_prompt="s",
        user_prompt="u",
        response_model=_ProbeOutput,
    )
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_parsed(request, failure_context=_llm_context())
    assert exc_info.value.retryable is False
    assert exc_info.value.code == "parse_error"
    assert exc_info.value.detail is not None
    assert "not-json" not in exc_info.value.detail
    assert len(captured) == 1
    assert captured[0].failure_stage == "parse"
    assert captured[0].error_category == "parse"
    assert captured[0].raw_response == "not-json"


@pytest.mark.anyio
async def test_generate_text_sends_system_user_and_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[tuple[Any, dict[str, Any]]] = []

    def _factory(**kwargs: Any) -> Any:
        client = _async_client_returning("# 品牌知识\n\n内容")
        created.append((client, kwargs))
        return client

    monkeypatch.setattr(llm_module, "AsyncOpenAI", _factory)

    llm = AsyncGenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )
    result = await llm.generate_text(
        prepare_text_request(system_prompt="system-rules", user_prompt="user-payload"),
        failure_context=_llm_context(),
    )

    assert result == "# 品牌知识\n\n内容"
    assert len(created) == 1
    assert created[0][1]["base_url"] == BASE_URL
    assert created[0][1]["api_key"] == API_KEY
    assert created[0][1]["timeout"] == 30.0
    assert created[0][1]["max_retries"] == 0
    client = created[0][0]
    assert client.chat.completions.create.await_count == 1
    kwargs = client.chat.completions.create.await_args.kwargs
    assert kwargs["model"] == MODEL
    assert kwargs["messages"] == [
        {"role": "system", "content": "system-rules"},
        {"role": "user", "content": "user-payload"},
    ]
    assert "temperature" not in kwargs
    assert "max_tokens" not in kwargs


@pytest.mark.anyio
async def test_generate_text_supports_reason_generation_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = []

    def _factory(**kwargs: Any) -> Any:
        client = _async_client_returning("ok")
        created.append((client, kwargs))
        return client

    monkeypatch.setattr(llm_module, "AsyncOpenAI", _factory)
    llm = AsyncGenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )

    await llm.generate_text(
        prepare_text_request(
            system_prompt="s",
            user_prompt="u",
            temperature=0,
            max_tokens=1200,
        ),
        failure_context=_llm_context(),
    )

    assert llm.model == MODEL
    kwargs = created[0][0].chat.completions.create.await_args.kwargs
    assert kwargs["temperature"] == 0
    assert kwargs["max_tokens"] == 1200


@pytest.mark.anyio
async def test_generate_parsed_uses_json_object_and_returns_pydantic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[tuple[Any, dict[str, Any]]] = []

    def _factory(**kwargs: Any) -> Any:
        client = _async_client_returning(
            _ProbeOutput(status="ok", value=7).model_dump_json()
        )
        created.append((client, kwargs))
        return client

    monkeypatch.setattr(llm_module, "AsyncOpenAI", _factory)
    llm = AsyncGenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )

    request = prepare_parsed_request(
        system_prompt="system-rules",
        user_prompt="user-payload",
        response_model=_ProbeOutput,
        temperature=0,
        max_tokens=300,
    )
    result = await llm.generate_parsed(request, failure_context=_llm_context())

    assert isinstance(result, _ProbeOutput)
    assert result.status == "ok"
    assert result.value == 7
    kwargs = created[0][0].chat.completions.create.await_args.kwargs
    assert kwargs["model"] == MODEL
    assert kwargs["response_format"] == {"type": "json_object"}
    system_content = kwargs["messages"][0]["content"]
    assert system_content.startswith("system-rules")
    assert "json" in system_content.lower()
    assert '"status"' in system_content
    assert '"value"' in system_content
    assert kwargs["messages"][1] == {"role": "user", "content": "user-payload"}
    assert kwargs["temperature"] == 0
    assert kwargs["max_tokens"] == 300


@pytest.mark.anyio
async def test_generate_parsed_invalid_json_raises_non_retryable() -> None:
    llm = _async_llm(client=_async_client_returning("not-json"))
    request = prepare_parsed_request(
        system_prompt="s",
        user_prompt="u",
        response_model=_ProbeOutput,
    )
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_parsed(request, failure_context=_llm_context())
    assert exc_info.value.retryable is False
    assert exc_info.value.code == "parse_error"
    # detail 保留可读摘要供调用方做 JSON 修正重试，且不含完整原文
    assert exc_info.value.detail is not None
    assert "not-json" not in exc_info.value.detail
    assert "Invalid JSON" in exc_info.value.detail


@pytest.mark.anyio
async def test_generate_parsed_schema_mismatch_raises_non_retryable() -> None:
    llm = _async_llm(client=_async_client_returning('{"status":"ok"}'))
    request = prepare_parsed_request(
        system_prompt="s",
        user_prompt="u",
        response_model=_ProbeOutput,
    )
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_parsed(request, failure_context=_llm_context())
    assert exc_info.value.retryable is False
    assert exc_info.value.code == "parse_error"
    # detail 含字段路径与错误类型，供 JSON 修正 prompt 使用
    assert exc_info.value.detail is not None
    assert "value" in exc_info.value.detail
    assert "Field required" in exc_info.value.detail


def test_generate_error_detail_defaults_none() -> None:
    err = GenerateLlmError("boom")
    assert err.detail is None
    err = GenerateLlmError("boom", retryable=True, code="timeout")
    assert err.detail is None


class _FakeStatusError(Exception):
    """具备 status_code 的上游异常，用于锁定 HTTP 状态分类。"""

    def __init__(self, status_code: int, body: str = "SENSITIVE_UPSTREAM_BODY") -> None:
        self.status_code = status_code
        self.body = body
        super().__init__(f"status={status_code} body={body}")


@pytest.mark.anyio
@pytest.mark.parametrize("status_code", [429, 500, 502, 503])
async def test_generate_llm_marks_transient_status_retryable(
    status_code: int,
) -> None:
    llm = _async_llm(client=_async_client_raising(_FakeStatusError(status_code)))
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )

    expected_retryable = True
    assert exc_info.value.retryable is expected_retryable
    assert exc_info.value.code in {
        "connection_error",
        "timeout",
        "rate_limit",
        "upstream_5xx",
        "request_error",
    }
    if status_code == 429:
        assert exc_info.value.code == "rate_limit"
    else:
        assert exc_info.value.code == "upstream_5xx"
    assert "SENSITIVE_UPSTREAM_BODY" not in str(exc_info.value)


@pytest.mark.anyio
@pytest.mark.parametrize("status_code", [400, 401, 403, 404])
async def test_generate_llm_marks_regular_4xx_non_retryable(
    status_code: int,
) -> None:
    llm = _async_llm(client=_async_client_raising(_FakeStatusError(status_code)))
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )

    expected_retryable = False
    assert exc_info.value.retryable is expected_retryable
    assert exc_info.value.code in {
        "connection_error",
        "timeout",
        "rate_limit",
        "upstream_5xx",
        "request_error",
    }
    assert exc_info.value.code == "request_error"
    assert "SENSITIVE_UPSTREAM_BODY" not in str(exc_info.value)


@pytest.mark.anyio
@pytest.mark.parametrize("error_kind", ["timeout", "connection"])
async def test_generate_llm_marks_timeout_and_connection_retryable(
    error_kind: str,
) -> None:
    from openai import APIConnectionError, APITimeoutError

    if error_kind == "timeout":
        error: Exception = APITimeoutError(request=object())  # type: ignore[arg-type]
        expected_code = "timeout"
    else:
        error = APIConnectionError(message="conn failed", request=object())  # type: ignore[arg-type]
        expected_code = "connection_error"

    llm = _async_llm(client=_async_client_raising(error))
    with pytest.raises(GenerateLlmError) as exc_info:
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )

    expected_retryable = True
    assert exc_info.value.retryable is expected_retryable
    assert exc_info.value.code in {
        "connection_error",
        "timeout",
        "rate_limit",
        "upstream_5xx",
        "request_error",
    }
    assert exc_info.value.code == expected_code


@pytest.mark.anyio
async def test_generate_text_wraps_sdk_failure() -> None:
    llm = _async_llm(client=_async_client_raising(RuntimeError("upstream down")))
    with pytest.raises(GenerateLlmError, match="upstream down"):
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )


def _llm_context(**overrides: Any) -> LLMCallContext:
    values = dict(
        source=LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS,
        operation="generate_competitor_aliases",
        biz_type="project",
        biz_id="5",
        project_id=5,
    )
    values.update(overrides)
    return LLMCallContext.new(**values)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "expected_category"),
    [
        (
            APITimeoutError(httpx.Request("POST", f"{BASE_URL}/chat/completions")),
            "timeout",
        ),
        (
            RateLimitError(
                "rate limited",
                response=httpx.Response(
                    429, request=httpx.Request("POST", f"{BASE_URL}/chat/completions")
                ),
                body=None,
            ),
            "rate_limited",
        ),
        (
            APIConnectionError(
                message="conn", request=httpx.Request("POST", f"{BASE_URL}/chat/completions")
            ),
            "network",
        ),
        (
            APIError(
                message="provider error",
                request=httpx.Request("POST", f"{BASE_URL}/chat/completions"),
                body=None,
            ),
            "provider",
        ),
        (RuntimeError("boom"), "unknown"),
    ],
    ids=["timeout", "rate_limited", "network", "provider", "unknown"],
)
async def test_generate_text_classifies_and_records_sdk_failures(
    error: Exception,
    expected_category: str,
) -> None:
    captured = []
    llm = _async_llm(
        client=_async_client_raising(error),
        failure_sink=captured.append,
    )
    with pytest.raises(GenerateLlmError):
        await llm.generate_text(
            prepare_text_request(system_prompt="s", user_prompt="u"),
            failure_context=_llm_context(),
        )
    assert len(captured) == 1
    assert captured[0].failure_stage == "invoke"
    assert captured[0].error_category == expected_category
    assert captured[0].attempts == 1
    # Codex P2：记录 provider / model 与调用起止时间
    assert captured[0].provider == "openai_compatible"
    assert captured[0].model == MODEL
    assert captured[0].started_at is not None
    assert captured[0].finished_at is not None
    assert captured[0].started_at <= captured[0].finished_at


def test_system_prompt_requires_template_md_only_no_fabrication() -> None:
    assert "markdown" in AI_SUMMARIZE_SYSTEM_PROMPT.lower() or "md" in AI_SUMMARIZE_SYSTEM_PROMPT.lower()
    assert "不编造" in AI_SUMMARIZE_SYSTEM_PROMPT or "不得编造" in AI_SUMMARIZE_SYSTEM_PROMPT
    assert "模板" in AI_SUMMARIZE_SYSTEM_PROMPT


def test_build_user_prompt_includes_template_and_materials() -> None:
    prompt = build_ai_summarize_user_prompt(
        template_md="# 品牌简介\n\n现有简介",
        material_texts=["素材甲全文", "素材乙全文"],
    )
    assert "# 品牌简介" in prompt
    assert "现有简介" in prompt
    assert "素材甲全文" in prompt
    assert "素材乙全文" in prompt
    assert "全量覆盖" in prompt or "覆盖" in prompt


def test_build_user_prompt_truncates_when_oversized() -> None:
    template = "# 模板\n\n短模板"
    huge = "X" * (AI_SUMMARIZE_MAX_USER_PROMPT_CHARS + 1000)
    prompt = build_ai_summarize_user_prompt(
        template_md=template,
        material_texts=[huge],
    )
    assert len(prompt) <= AI_SUMMARIZE_MAX_USER_PROMPT_CHARS
    assert "# 模板" in prompt
    assert "短模板" in prompt
