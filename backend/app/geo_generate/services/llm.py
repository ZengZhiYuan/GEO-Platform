"""生成域自有 LLM 封装（openai-compatible 同步 chat completion）。

不依赖 geo_monitoring.agents.llm。配置 / 初始化 / 调用 / 空内容 / 解析失败
统一写入共享 LLM 失败审计日志（先脱敏后截断，写入失败不影响业务）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any, TypeVar

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.core.llm_failure_log import LLMCallContext, LLMCallFailureRecord
from app.core.timezone import now_store

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)


# error_code -> 失败审计 error_category（必须落在 ck_geo_llm_call_log_category
# 集合内）；未命中兜底 unknown。code 是开放错误标识，category 是封闭审计分类。
_CATEGORY_BY_CODE = {
    "parse_error": "parse",
    "empty_content": "parse",
    "missing_message_content": "parse",
    "schema_validation_failed": "validation",
    "timeout": "timeout",
    "rate_limit": "rate_limited",
    "upstream_5xx": "provider",
    "request_error": "provider",
    "connection_error": "network",
    "budget_exceeded": "unknown",
}


class GenerateLlmError(Exception):
    """生成域 LLM 调用失败。"""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        code: str = "llm_error",
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code
        # 可选错误摘要：供调用方做 JSON 结构修正重试；不含超长原始内容
        self.detail = detail

    @property
    def category(self) -> str:
        """失败审计 error_category（ck_geo_llm_call_log_category 允许集合）。"""
        return _CATEGORY_BY_CODE.get(self.code, "unknown")


class GenerateLlmNotConfiguredError(GenerateLlmError):
    """生成域 LLM 配置缺失（base_url / api_key / model）。"""


def _error_summary_for_retry(exc: Exception, max_chars: int = 2000) -> str:
    """生成可放入修正 prompt 的 parse/schema 错误摘要。

    只提取字段路径与错误消息，不包含模型输出的完整原文；
    超长内容截断到 ``max_chars`` 字符内。
    """
    if isinstance(exc, ValidationError):
        try:
            parts: list[str] = []
            for err in exc.errors():
                loc = ".".join(str(p) for p in err.get("loc") or ())
                msg = str(err.get("msg") or "")
                parts.append(f"{loc}: {msg}" if loc else msg)
            summary = "; ".join(parts) or str(exc)
        except Exception:  # noqa: BLE001 — 摘要兜底，不影响业务
            summary = str(exc)
    else:
        summary = str(exc) or exc.__class__.__name__
    return summary[:max_chars]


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
        failure_context: LLMCallContext | None = None,
        failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    ) -> None:
        self._model = model
        self._failure_context = failure_context
        self._last_context: LLMCallContext | None = None
        self._failure_sink = failure_sink
        if client is None:
            try:
                client = OpenAI(
                    base_url=base_url.rstrip("/"),
                    api_key=api_key,
                    timeout=timeout_seconds,
                    max_retries=0,
                )
            except Exception as exc:  # noqa: BLE001 — 初始化失败分类上报后转业务异常
                self._emit(
                    stage="setup",
                    category="initialization",
                    code=type(exc).__name__,
                    message=str(exc) or type(exc).__name__,
                    attempts=0,
                )
                raise GenerateLlmError("初始化生成 LLM 客户端失败") from exc
        self._client = client

    @property
    def model(self) -> str:
        return self._model

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        failure_context: LLMCallContext,
        failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    ) -> GenerateLlm:
        cfg = settings or get_settings()
        base_url = (cfg.GEO_GENERATE_LLM_BASE_URL or "").strip()
        api_key = (cfg.GEO_GENERATE_LLM_API_KEY or "").strip()
        model = (cfg.GEO_GENERATE_LLM_MODEL or "").strip()
        if not base_url or not api_key or not model:
            message = (
                "GEO_GENERATE_LLM_BASE_URL / GEO_GENERATE_LLM_API_KEY / "
                "GEO_GENERATE_LLM_MODEL must be configured"
            )
            if failure_sink is not None:
                failure_sink(
                    LLMCallFailureRecord.from_context(
                        failure_context,
                        failure_stage="setup",
                        error_category="config",
                        error_code="missing_configuration",
                        error_message=message,
                        attempts=0,
                    )
                )
            raise GenerateLlmNotConfiguredError(message)
        return cls(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_seconds=float(cfg.GEO_GENERATE_LLM_TIMEOUT_SECONDS),
            failure_context=failure_context,
            failure_sink=failure_sink,
        )

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        failure_context: LLMCallContext | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        context = failure_context or self._failure_context
        # 记住本次调用上下文：供调用方在 generate_text 成功后补记业务解析失败（同 call_id）
        self._last_context = context
        started_at = now_store()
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
        except Exception as exc:  # noqa: BLE001 — SDK 异常统一分类上报
            self._emit(
                stage="invoke",
                category=self._classify_exception(exc),
                code=type(exc).__name__,
                message=str(exc) or type(exc).__name__,
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise _wrap_sdk_exception(exc) from exc

        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            self._emit(
                stage="parse",
                category="parse",
                code="missing_message_content",
                message="LLM response missing message content",
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise GenerateLlmError(
                "LLM response missing message content",
                retryable=False,
                code="empty_content",
            ) from exc

        if content is None or not str(content).strip():
            self._emit(
                stage="parse",
                category="parse",
                code="empty_content",
                message="LLM response content is empty",
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise GenerateLlmError(
                "LLM response content is empty",
                retryable=False,
                code="empty_content",
            )
        return str(content)

    def report_business_failure(
        self,
        *,
        error_category: str,
        code: str,
        message: str,
        raw_response: str | None = None,
        attempts: int = 1,
    ) -> None:
        """LLM 调用成功后、调用方业务解析/校验失败时同 call_id 补记 parse 失败。"""
        self._emit(
            stage="parse",
            category=error_category,
            code=code,
            message=message,
            attempts=attempts,
            raw_response=raw_response,
            context=self._last_context or self._failure_context,
        )

    @staticmethod
    def _classify_exception(exc: Exception) -> str:
        """SDK 异常分类：timeout / rate_limited / network / provider / unknown。"""
        if isinstance(exc, APITimeoutError):
            return "timeout"
        if isinstance(exc, RateLimitError):
            return "rate_limited"
        if isinstance(exc, APIConnectionError):
            return "network"
        if isinstance(exc, APIError):
            return "provider"
        return "unknown"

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
        context = self._last_context or self._failure_context
        started_at = now_store()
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
            self._emit(
                stage="invoke",
                category=self._classify_exception(exc),
                code=type(exc).__name__,
                message=str(exc) or type(exc).__name__,
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise _wrap_sdk_exception(exc) from exc

        try:
            content = completion.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            self._emit(
                stage="parse",
                category="parse",
                code="missing_message_content",
                message="LLM response missing message content",
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
            )
            # 注：generate_parsed 的缺失/空内容路径保留 code="parse_error"，
            # 不带 detail 因而调用方不可做 JSON 结构修正，与 generate_text
            # 的 empty_content 语义一致（均非 retryable、业务方按预算处理）。
            raise GenerateLlmError(
                "LLM response missing message content",
                retryable=False,
                code="parse_error",
            ) from exc

        if content is None or not str(content).strip():
            self._emit(
                stage="parse",
                category="parse",
                code="empty_content",
                message="LLM response content is empty",
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
            )
            # 同上注释：空内容保留 parse_error（无 detail 不可修正），
            # 语义与 generate_text 的 empty_content 一致。
            raise GenerateLlmError(
                "LLM response content is empty",
                retryable=False,
                code="parse_error",
            )

        try:
            return response_format.model_validate_json(str(content))
        except (ValidationError, ValueError, TypeError) as exc:
            self._emit(
                stage="parse",
                category="parse",
                code="schema_validation_failed",
                message="LLM json_object failed schema validation",
                attempts=1,
                context=context,
                started_at=started_at,
                finished_at=now_store(),
                raw_response=str(content),
            )
            raise GenerateLlmError(
                "LLM json_object failed schema validation",
                retryable=False,
                code="parse_error",
                detail=_error_summary_for_retry(exc),
            ) from exc

    def _emit(
        self,
        *,
        stage: str,
        category: str,
        code: str,
        message: str,
        attempts: int,
        context: LLMCallContext | None = None,
        raw_response: str | None = None,
        started_at: Any = None,
        finished_at: Any = None,
    ) -> None:
        ctx = context or self._failure_context
        if ctx is None or self._failure_sink is None:
            return
        try:
            self._failure_sink(
                LLMCallFailureRecord.from_context(
                    ctx,
                    failure_stage=stage,
                    error_category=category,
                    error_code=code,
                    error_message=message,
                    raw_response=raw_response,
                    attempts=attempts,
                    provider="openai_compatible",
                    model=self._model,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )
        except Exception:  # noqa: BLE001 — 日志写入失败不得影响业务
            logger.warning(
                "[LLM] 失败审计写入失败 source=%s operation=%s",
                ctx.source,
                ctx.operation,
                exc_info=True,
            )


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
