"""生成域自有 LLM 封装（openai-compatible 同步 chat completion）。

不依赖 geo_monitoring.agents.llm。
"""

from __future__ import annotations

import json
from typing import Any, TypeVar

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings

TModel = TypeVar("TModel", bound=BaseModel)


class GenerateLlmError(Exception):
    """生成域 LLM 调用失败。"""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        code: str = "llm_error",
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code


class GenerateLlmNotConfiguredError(GenerateLlmError):
    """生成域 LLM 配置缺失（base_url / api_key / model）。"""


def _map_status_error(status_code: int) -> GenerateLlmError:
    """按 HTTP 状态码映射受控错误；消息不含上游响应正文。"""
    if status_code == 429:
        return GenerateLlmError(
            "LLM rate limited",
            retryable=True,
            code="rate_limit",
        )
    if status_code >= 500:
        return GenerateLlmError(
            f"LLM upstream error status={status_code}",
            retryable=True,
            code="upstream_5xx",
        )
    return GenerateLlmError(
        f"LLM request error status={status_code}",
        retryable=False,
        code="request_error",
    )


def _wrap_sdk_exception(exc: Exception) -> GenerateLlmError:
    """将 OpenAI SDK / 具备 status_code 的异常映射为 GenerateLlmError。"""
    if isinstance(exc, APITimeoutError):
        return GenerateLlmError("LLM request timed out", retryable=True, code="timeout")
    if isinstance(exc, APIConnectionError):
        return GenerateLlmError(
            "LLM connection failed",
            retryable=True,
            code="connection_error",
        )
    if isinstance(exc, RateLimitError):
        return GenerateLlmError("LLM rate limited", retryable=True, code="rate_limit")
    if isinstance(exc, APIStatusError):
        return _map_status_error(int(exc.status_code))

    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return _map_status_error(status_code)

    return GenerateLlmError(str(exc) or exc.__class__.__name__)


class GenerateLlm:
    """OpenAI-compatible 同步文本生成客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        client: Any | None = None,
    ) -> None:
        self._model = model
        self._client = client or OpenAI(
            base_url=base_url.rstrip("/"),
            api_key=api_key,
            timeout=timeout_seconds,
            max_retries=0,
        )

    @property
    def model(self) -> str:
        return self._model

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> GenerateLlm:
        cfg = settings or get_settings()
        base_url = (cfg.GEO_GENERATE_LLM_BASE_URL or "").strip()
        api_key = (cfg.GEO_GENERATE_LLM_API_KEY or "").strip()
        model = (cfg.GEO_GENERATE_LLM_MODEL or "").strip()
        if not base_url or not api_key or not model:
            raise GenerateLlmNotConfiguredError(
                "GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
                "GEO_GENERATE_LLM_MODEL must be configured"
            )
        return cls(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_seconds=float(cfg.GEO_GENERATE_LLM_TIMEOUT_SECONDS),
        )

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        try:
            response = self._client.chat.completions.create(**kwargs)
        except GenerateLlmError:
            raise
        except Exception as exc:
            raise _wrap_sdk_exception(exc) from exc

        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise GenerateLlmError("LLM response missing message content") from exc

        if content is None:
            raise GenerateLlmError("LLM response content is empty")
        return str(content)

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[TModel],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> TModel:
        """json_object + 系统提示注入 JSON Schema，再用 Pydantic 校验。

        兼容不支持 json_schema / ``chat.completions.parse`` 的模型；
        messages 中保证含 ``json``，满足部分网关对 json_object 的硬性要求。
        """
        system_with_schema = _system_prompt_with_json_schema(
            system_prompt, response_format
        )
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_with_schema},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        try:
            completion = self._client.chat.completions.create(**kwargs)
        except GenerateLlmError:
            raise
        except Exception as exc:
            raise _wrap_sdk_exception(exc) from exc

        try:
            content = completion.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise GenerateLlmError(
                "LLM response missing message content",
                retryable=False,
                code="parse_error",
            ) from exc

        if content is None or not str(content).strip():
            raise GenerateLlmError(
                "LLM response content is empty",
                retryable=False,
                code="parse_error",
            )

        try:
            return response_format.model_validate_json(str(content))
        except (ValidationError, ValueError, TypeError) as exc:
            raise GenerateLlmError(
                "LLM json_object failed schema validation",
                retryable=False,
                code="parse_error",
            ) from exc


def _system_prompt_with_json_schema(
    system_prompt: str,
    response_format: type[BaseModel],
) -> str:
    """在系统提示词末尾附加 JSON Schema，并要求仅输出符合该 schema 的 JSON 对象。"""
    schema_text = json.dumps(
        response_format.model_json_schema(),
        ensure_ascii=False,
        indent=2,
    )
    return (
        f"{system_prompt.rstrip()}\n\n"
        "必须只输出一个 JSON 对象（不要 Markdown 代码块或其他文字）。\n"
        "JSON 对象必须符合以下 JSON Schema：\n"
        f"{schema_text}"
    )
