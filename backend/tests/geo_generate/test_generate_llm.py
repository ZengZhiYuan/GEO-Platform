"""生成域 LLM 封装与 AI 归纳提示词单测。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal

import httpx
import pytest
from openai import APIConnectionError, APIError, APITimeoutError, RateLimitError
from pydantic import BaseModel, ConfigDict

from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_generate.services import llm as llm_module
from app.geo_generate.services.llm import (
    GenerateLlm,
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
)
from app.geo_generate.services.knowledge.prompts import (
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


class FakeCompletions:
    def __init__(self, owner: "FakeOpenAI") -> None:
        self._owner = owner

    def create(self, **kwargs: Any) -> Any:
        self._owner.calls.append(kwargs)
        if self._owner.error is not None:
            raise self._owner.error
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=self._owner.response_text)
                )
            ]
        )


class FakeChat:
    def __init__(self, owner: "FakeOpenAI") -> None:
        self.completions = FakeCompletions(owner)


class FakeOpenAI:
    def __init__(self, **kwargs: Any) -> None:
        self.init_kwargs = kwargs
        self.calls: list[dict[str, Any]] = []
        self.response_text = "# 品牌知识\n\n内容"
        self.error: Exception | None = None
        self.chat = FakeChat(self)


def test_generate_text_sends_system_user_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[FakeOpenAI] = []

    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)

    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )
    result = llm.generate_text(
        system_prompt="system-rules",
        user_prompt="user-payload",
    )

    assert result == "# 品牌知识\n\n内容"
    assert len(created) == 1
    assert created[0].init_kwargs["base_url"] == BASE_URL
    assert created[0].init_kwargs["api_key"] == API_KEY
    assert created[0].init_kwargs["timeout"] == 30.0
    assert created[0].init_kwargs["max_retries"] == 0
    assert len(created[0].calls) == 1
    call = created[0].calls[0]
    assert call["model"] == MODEL
    assert call["messages"] == [
        {"role": "system", "content": "system-rules"},
        {"role": "user", "content": "user-payload"},
    ]
    assert "temperature" not in call
    assert "max_tokens" not in call


def test_generate_text_supports_reason_generation_options(monkeypatch):
    created = []

    def _factory(**kwargs):
        client = FakeOpenAI(**kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )

    llm.generate_text(
        system_prompt="s",
        user_prompt="u",
        temperature=0,
        max_tokens=1200,
    )

    assert llm.model == MODEL
    assert created[0].calls[0]["temperature"] == 0
    assert created[0].calls[0]["max_tokens"] == 1200


def test_generate_parsed_uses_json_object_and_returns_pydantic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[FakeOpenAI] = []

    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.response_text = _ProbeOutput(status="ok", value=7).model_dump_json()
        created.append(client)
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )

    result = llm.generate_parsed(
        system_prompt="system-rules",
        user_prompt="user-payload",
        response_format=_ProbeOutput,
        temperature=0,
        max_tokens=300,
    )

    assert isinstance(result, _ProbeOutput)
    assert result.status == "ok"
    assert result.value == 7
    call = created[0].calls[0]
    assert call["model"] == MODEL
    assert call["response_format"] == {"type": "json_object"}
    system_content = call["messages"][0]["content"]
    assert system_content.startswith("system-rules")
    assert "json" in system_content.lower()
    assert '"status"' in system_content
    assert '"value"' in system_content
    assert call["messages"][1] == {"role": "user", "content": "user-payload"}
    assert call["temperature"] == 0
    assert call["max_tokens"] == 300


def test_generate_parsed_invalid_json_raises_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.response_text = "not-json"
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )
    with pytest.raises(GenerateLlmError) as exc_info:
        llm.generate_parsed(
            system_prompt="s",
            user_prompt="u",
            response_format=_ProbeOutput,
        )
    assert exc_info.value.retryable is False
    assert exc_info.value.code == "parse_error"
    # detail 保留可读摘要供调用方做 JSON 修正重试，且不含完整原文
    assert exc_info.value.detail is not None
    assert "not-json" not in exc_info.value.detail
    assert "Invalid JSON" in exc_info.value.detail


def test_generate_parsed_schema_mismatch_raises_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.response_text = '{"status":"ok"}'
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )
    with pytest.raises(GenerateLlmError) as exc_info:
        llm.generate_parsed(
            system_prompt="s",
            user_prompt="u",
            response_format=_ProbeOutput,
        )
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


def _llm_raising(monkeypatch: pytest.MonkeyPatch, error: Exception) -> GenerateLlm:
    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.error = error
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    return GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )


@pytest.mark.parametrize("status_code", [429, 500, 502, 503])
def test_generate_llm_marks_transient_status_retryable(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    llm = _llm_raising(monkeypatch, _FakeStatusError(status_code))
    with pytest.raises(GenerateLlmError) as exc_info:
        llm.generate_text(system_prompt="s", user_prompt="u")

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


@pytest.mark.parametrize("status_code", [400, 401, 403, 404])
def test_generate_llm_marks_regular_4xx_non_retryable(
    monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    llm = _llm_raising(monkeypatch, _FakeStatusError(status_code))
    with pytest.raises(GenerateLlmError) as exc_info:
        llm.generate_text(system_prompt="s", user_prompt="u")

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


@pytest.mark.parametrize("error_kind", ["timeout", "connection"])
def test_generate_llm_marks_timeout_and_connection_retryable(
    monkeypatch: pytest.MonkeyPatch, error_kind: str
) -> None:
    from openai import APIConnectionError, APITimeoutError

    if error_kind == "timeout":
        error: Exception = APITimeoutError(request=object())  # type: ignore[arg-type]
        expected_code = "timeout"
    else:
        error = APIConnectionError(message="conn failed", request=object())  # type: ignore[arg-type]
        expected_code = "connection_error"

    llm = _llm_raising(monkeypatch, error)
    with pytest.raises(GenerateLlmError) as exc_info:
        llm.generate_text(system_prompt="s", user_prompt="u")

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


def test_generate_text_wraps_sdk_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.error = RuntimeError("upstream down")
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)

    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
    )
    with pytest.raises(GenerateLlmError, match="upstream down"):
        llm.generate_text(system_prompt="s", user_prompt="u")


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


def test_from_settings_records_missing_configuration() -> None:
    captured = []
    with pytest.raises(GenerateLlmNotConfiguredError):
        GenerateLlm.from_settings(
            make_settings(GEO_GENERATE_LLM_MODEL=""),
            failure_context=_llm_context(),
            failure_sink=captured.append,
        )
    assert len(captured) == 1
    assert captured[0].failure_stage == "setup"
    assert captured[0].error_category == "config"
    assert captured[0].attempts == 0
    assert captured[0].source == LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS.value


def test_from_settings_records_openai_construction_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(**kwargs: Any) -> None:
        raise RuntimeError("openai init failed")

    monkeypatch.setattr(llm_module, "OpenAI", _boom)
    captured = []
    with pytest.raises(GenerateLlmError):
        GenerateLlm.from_settings(
            make_settings(
                GEO_GENERATE_LLM_BASE_URL=BASE_URL,
                GEO_GENERATE_LLM_API_KEY=API_KEY,
                GEO_GENERATE_LLM_MODEL=MODEL,
            ),
            failure_context=_llm_context(),
            failure_sink=captured.append,
        )
    assert len(captured) == 1
    # DB CheckConstraint 只允许 setup / invoke / parse；category 保留 initialization
    assert captured[0].failure_stage == "setup"
    assert captured[0].error_category == "initialization"
    assert captured[0].attempts == 0
    assert "openai init failed" in captured[0].error_message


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
def test_generate_text_classifies_and_records_sdk_failures(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected_category: str,
) -> None:
    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.error = error
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    captured = []
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
        failure_context=_llm_context(),
        failure_sink=captured.append,
    )
    with pytest.raises(GenerateLlmError):
        llm.generate_text(system_prompt="s", user_prompt="u")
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


def test_generate_text_records_empty_content_as_parse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        client.response_text = "   "
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)
    captured = []
    llm = GenerateLlm(
        base_url=BASE_URL,
        api_key=API_KEY,
        model=MODEL,
        timeout_seconds=30.0,
        failure_context=_llm_context(),
        failure_sink=captured.append,
    )
    with pytest.raises(GenerateLlmError, match="empty"):
        llm.generate_text(system_prompt="s", user_prompt="u")
    assert len(captured) == 1
    assert captured[0].failure_stage == "parse"
    assert captured[0].error_category == "parse"
    assert captured[0].attempts == 1
    assert captured[0].provider == "openai_compatible"
    assert captured[0].model == MODEL
    assert captured[0].started_at is not None
    assert captured[0].finished_at is not None


def test_from_settings_raises_when_unconfigured() -> None:
    settings = make_settings(
        GEO_GENERATE_LLM_BASE_URL="",
        GEO_GENERATE_LLM_API_KEY="",
        GEO_GENERATE_LLM_MODEL="",
    )
    with pytest.raises(GenerateLlmNotConfiguredError):
        GenerateLlm.from_settings(settings, failure_context=_llm_context())


def test_from_settings_builds_client(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[FakeOpenAI] = []

    def _factory(**kwargs: Any) -> FakeOpenAI:
        client = FakeOpenAI(**kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(llm_module, "OpenAI", _factory)

    settings = make_settings(
        GEO_GENERATE_LLM_BASE_URL=BASE_URL,
        GEO_GENERATE_LLM_API_KEY=API_KEY,
        GEO_GENERATE_LLM_MODEL=MODEL,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=45,
    )
    llm = GenerateLlm.from_settings(settings, failure_context=_llm_context())
    text = llm.generate_text(system_prompt="s", user_prompt="u")

    assert text == "# 品牌知识\n\n内容"
    assert created[0].init_kwargs["timeout"] == 45.0
    assert created[0].calls[0]["model"] == MODEL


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
