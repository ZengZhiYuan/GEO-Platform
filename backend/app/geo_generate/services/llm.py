"""生成域 LLM 封装（openai-compatible 异步 chat completion 核心，无同步兼容客户端）。

配置 / 初始化 / 调用 / 空内容 / 解析失败统一写入共享 LLM 失败审计日志
（先脱敏后截断，写入失败不影响业务）。

- ``AsyncGenerateLlm`` 是生成域唯一 LLM 核心：请求经 ``PreparedLlmRequest``
  准备，每次执行必须显式传入 ``failure_context``。
- 同步调用方（API / Actor / CLI）经 ``async_boundary.run_async_from_sync``
  一次性进入事件循环，生成域内不保留同步 LLM 调用路径。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Any, TypeVar

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.core.llm_failure_log import LLMCallContext, LLMCallFailureRecord
from app.core.timezone import now_store

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class PreparedLlmRequest:
    """一次 LLM 请求的全部入参（不可变），由 prepare_* 工厂构造。"""

    system_prompt: str
    user_prompt: str
    response_format: dict[str, str] | None
    response_model: type[BaseModel] | None
    temperature: float | None
    max_tokens: int | None

    @property
    def prompt_chars(self) -> int:
        """按字符估算的提示词长度（system + user），供上下文预算使用。"""
        return len(self.system_prompt) + len(self.user_prompt)


def prepare_text_request(
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> PreparedLlmRequest:
    """构造纯文本请求：不注入 JSON Schema，不要求 json_object。"""
    return PreparedLlmRequest(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_format=None,
        response_model=None,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def prepare_parsed_request(
    *,
    system_prompt: str,
    user_prompt: str,
    response_model: type[TModel],
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> PreparedLlmRequest:
    """构造结构化解析请求：系统提示注入 JSON Schema 并启用 json_object。"""
    return PreparedLlmRequest(
        system_prompt=_system_prompt_with_json_schema(system_prompt, response_model),
        user_prompt=user_prompt,
        response_format={"type": "json_object"},
        response_model=response_model,
        temperature=temperature,
        max_tokens=max_tokens,
    )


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


class AsyncGenerateLlm:
    """OpenAI-compatible 异步文本生成客户端（生成域唯一异步核心）。

    - 请求统一经 ``PreparedLlmRequest`` 准备；``generate_text`` / ``generate_parsed``
      从 request 直接组装 SDK kwargs。
    - 每次执行及业务失败上报都必须显式传入 ``failure_context``，
      不保留跨调用 context（无最近调用回退语义）。
    - 失败审计的同步 sink 在 worker 线程执行，避免阻塞事件循环。
    """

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
        # failure_context 仅用于客户端初始化失败审计；执行期 context 必须显式传入
        self._failure_context = failure_context
        self._failure_sink = failure_sink
        if client is None:
            try:
                client = AsyncOpenAI(
                    base_url=base_url.rstrip("/"),
                    api_key=api_key,
                    timeout=timeout_seconds,
                    max_retries=0,
                )
            except Exception as exc:  # noqa: BLE001 — 初始化失败分类上报后转业务异常
                self._emit_setup_failure(exc)
                raise GenerateLlmError("初始化生成 LLM 客户端失败") from exc
        self._client = client

    @property
    def model(self) -> str:
        return self._model

    @classmethod
    async def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        failure_context: LLMCallContext,
        failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    ) -> AsyncGenerateLlm:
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
                record = LLMCallFailureRecord.from_context(
                    failure_context,
                    failure_stage="setup",
                    error_category="config",
                    error_code="missing_configuration",
                    error_message=message,
                    attempts=0,
                )
                try:
                    await asyncio.to_thread(failure_sink, record)
                except Exception:  # noqa: BLE001 — 日志写入失败不得影响业务
                    logger.warning(
                        "[LLM] 失败审计写入失败 source=%s operation=%s",
                        failure_context.source,
                        failure_context.operation,
                        exc_info=True,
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

    async def generate_text(
        self,
        request: PreparedLlmRequest,
        *,
        failure_context: LLMCallContext,
    ) -> str:
        """纯文本生成；请求必须由 ``prepare_text_request`` 构造。"""
        if request.response_model is not None or request.response_format is not None:
            raise ValueError("generate_text 只接受 prepare_text_request 构造的请求")
        started_at = now_store()
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
        }
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens

        content = await self._execute_and_audit(
            kwargs=kwargs,
            failure_context=failure_context,
            started_at=started_at,
            missing_content_code="empty_content",
            empty_content_code="empty_content",
        )
        return content

    async def generate_parsed(
        self,
        request: PreparedLlmRequest,
        *,
        failure_context: LLMCallContext,
    ) -> TModel:
        """json_object + 系统提示注入 JSON Schema，再用 Pydantic 校验。

        兼容不支持 json_schema / ``chat.completions.parse`` 的模型；
        messages 中保证含 ``json``，满足部分网关对 json_object 的硬性要求。
        请求必须由 ``prepare_parsed_request`` 构造（带 response_model）。
        """
        response_model = request.response_model
        if response_model is None:
            raise ValueError("generate_parsed 需要带 response_model 的 parsed 请求")
        started_at = now_store()
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
            "response_format": request.response_format or {"type": "json_object"},
        }
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens

        # 注：generate_parsed 的缺失/空内容路径保留 code="parse_error"，
        # 不带 detail 因而调用方不可做 JSON 结构修正，与 generate_text
        # 的 empty_content 语义一致（均非 retryable、业务方按预算处理）。
        content = await self._execute_and_audit(
            kwargs=kwargs,
            failure_context=failure_context,
            started_at=started_at,
            missing_content_code="parse_error",
            empty_content_code="parse_error",
        )

        try:
            return response_model.model_validate_json(str(content))
        except (ValidationError, ValueError, TypeError) as exc:
            await self._emit(
                stage="parse",
                category="parse",
                code="schema_validation_failed",
                message="LLM json_object failed schema validation",
                attempts=1,
                context=failure_context,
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

    async def report_business_failure(
        self,
        *,
        failure_context: LLMCallContext,
        error_category: str,
        code: str,
        message: str,
        raw_response: str | None = None,
        attempts: int = 1,
    ) -> None:
        """LLM 调用成功后、调用方业务解析/校验失败时同 call_id 补记 parse 失败。"""
        await self._emit(
            stage="parse",
            category=error_category,
            code=code,
            message=message,
            attempts=attempts,
            raw_response=raw_response,
            context=failure_context,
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

    async def _execute_and_audit(
        self,
        *,
        kwargs: dict[str, Any],
        failure_context: LLMCallContext,
        started_at: Any,
        missing_content_code: str,
        empty_content_code: str,
    ) -> str:
        """执行 SDK 调用并统一失败审计：SDK 异常 / 缺失内容 / 空内容三类路径。

        - SDK 异常：invoke 阶段审计后经 ``_wrap_sdk_exception`` 分类映射抛出
          ``GenerateLlmError``（generate_text / generate_parsed 行为一致）。
        - 缺失 / 空内容：parse 阶段审计后抛出非 retryable 的 ``GenerateLlmError``，
          错误 code 由调用方传入（generate_text 传 empty_content，
          generate_parsed 传 parse_error），消息与审计字段与旧实现逐字一致，
          原始响应正文不随审计落盘（仅 schema 校验失败路径带 raw_response）。
        - 正常路径返回 str 化后的文本内容。
        """
        try:
            response = await self._client.chat.completions.create(**kwargs)
        except GenerateLlmError:
            raise
        except Exception as exc:  # noqa: BLE001 — SDK 异常统一分类上报
            await self._emit(
                stage="invoke",
                category=self._classify_exception(exc),
                code=type(exc).__name__,
                message=str(exc) or type(exc).__name__,
                attempts=1,
                context=failure_context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise _wrap_sdk_exception(exc) from exc

        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            await self._emit(
                stage="parse",
                category="parse",
                code="missing_message_content",
                message="LLM response missing message content",
                attempts=1,
                context=failure_context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise GenerateLlmError(
                "LLM response missing message content",
                retryable=False,
                code=missing_content_code,
            ) from exc

        if content is None or not str(content).strip():
            await self._emit(
                stage="parse",
                category="parse",
                code="empty_content",
                message="LLM response content is empty",
                attempts=1,
                context=failure_context,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise GenerateLlmError(
                "LLM response content is empty",
                retryable=False,
                code=empty_content_code,
            )
        return str(content)

    def _emit_setup_failure(self, exc: Exception) -> None:
        """客户端初始化失败审计（__init__ 无法 await，直接同步调用 sink）。"""
        ctx = self._failure_context
        if ctx is None or self._failure_sink is None:
            return
        try:
            self._failure_sink(
                LLMCallFailureRecord.from_context(
                    ctx,
                    failure_stage="setup",
                    error_category="initialization",
                    error_code=type(exc).__name__,
                    error_message=str(exc) or type(exc).__name__,
                    attempts=0,
                    provider="openai_compatible",
                    model=self._model,
                )
            )
        except Exception:  # noqa: BLE001 — 日志写入失败不得影响业务
            logger.warning(
                "[LLM] 失败审计写入失败 source=%s operation=%s",
                ctx.source,
                ctx.operation,
                exc_info=True,
            )

    async def _emit(
        self,
        *,
        stage: str,
        category: str,
        code: str,
        message: str,
        attempts: int,
        context: LLMCallContext,
        raw_response: str | None = None,
        started_at: Any = None,
        finished_at: Any = None,
    ) -> None:
        """异步失败审计：同步 sink（DB 写入等）在 worker 线程执行，避免阻塞事件循环。"""
        if self._failure_sink is None:
            return
        try:
            await asyncio.to_thread(
                self._failure_sink,
                LLMCallFailureRecord.from_context(
                    context,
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
                ),
            )
        except Exception:  # noqa: BLE001 — 日志写入失败不得影响业务
            logger.warning(
                "[LLM] 失败审计写入失败 source=%s operation=%s",
                context.source,
                context.operation,
                exc_info=True,
            )

    async def aclose(self) -> None:
        """关闭底层客户端：优先 await aclose 协议，回退 await close。"""
        client = self._client
        if client is None:
            return
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()
            return
        close = getattr(client, "close", None)
        if callable(close):
            await close()

    async def __aenter__(self) -> AsyncGenerateLlm:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()


AsyncGenerateLlmFactory = Callable[[LLMCallContext], Awaitable[AsyncGenerateLlm]]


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
