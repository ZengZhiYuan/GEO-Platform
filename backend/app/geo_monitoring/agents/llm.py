"""统一 Agent LLM 客户端封装。"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from dashscope import Generation
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError
from pydantic import BaseModel, ValidationError

from app.core.llm_failure_log import LLMCallContext, LLMCallFailureRecord
from app.core.timezone import now_store
from app.geo_monitoring.adapters.errors import sanitize_message
from app.geo_monitoring.agents.prompts import (
    REPAIR_PROMPT_VERSION,
    REPAIR_SYSTEM_PROMPT,
    REPAIR_USER_TEMPLATE,
    render_prompt,
)
from app.geo_monitoring.agents.schemas import SCHEMA_VERSION

logger = logging.getLogger(__name__)

DEFAULT_MAX_INPUT_CHARS = 12_000
DEFAULT_DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/api/v1"
AGENT_LLM_PROVIDER_OPENAI = "openai_compatible"
AGENT_LLM_PROVIDER_DASHSCOPE = "dashscope"


class AgentLLMErrorCategory(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    NETWORK = "network"
    PROVIDER = "provider"
    PARSE = "parse"
    VALIDATION = "validation"


class AgentLLMError(Exception):
    """Agent LLM 调用失败，消息已脱敏。"""

    # 构造带错误分类与脱敏消息的 Agent LLM 异常
    def __init__(
        self,
        message: str,
        *,
        category: AgentLLMErrorCategory,
        secrets: tuple[str, ...] = (),
        attempts: int = 1,
    ) -> None:
        self.category = category
        self.attempts = attempts
        self._secrets = secrets
        super().__init__(sanitize_message(message, self._secrets))


class TransportTimeoutError(Exception):
    """传输层超时，供 AgentLLMClient 重试。"""


class TransportRateLimitError(Exception):
    """传输层限流，供 AgentLLMClient 重试。"""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class TransportNetworkError(Exception):
    """传输层网络/服务端异常，供 AgentLLMClient 重试。"""


@dataclass(frozen=True)
class AgentLLMConfig:
    base_url: str
    api_key: str
    model: str
    provider: str = AGENT_LLM_PROVIDER_OPENAI
    timeout_seconds: float = 90.0
    max_attempts: int = 3
    retry_base_seconds: float = 0.5
    retry_max_delay_seconds: float = 2.0
    retry_jitter_seconds: float = 0.25
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS
    max_failure_log_chars: int = 20000
    temperature: float = 0.0
    # 全局域名分类器 JSON Mode 开关；必须与请求级 enable_json_mode 同时开启才生效
    domain_classifier_json_mode_enabled: bool = False

@dataclass(frozen=True)
class AgentLLMRequest:
    template_key: str
    variables: dict[str, Any]
    output_schema: type[BaseModel]
    agent_code: str
    request_id: str
    # 统一失败审计的来源与业务上下文（必填）
    failure_context: LLMCallContext
    run_id: int | None = None
    platform_code: str | None = None
    extra_body: dict[str, Any] | None = None
    # 请求级 JSON Mode 意图（默认关闭）；仅与全局开关同时开启时生效
    enable_json_mode: bool = False


@dataclass(frozen=True)
class AgentLLMResult:
    parsed: BaseModel
    prompt_version: str
    input_metadata: dict[str, Any]
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    raw_text: str


@dataclass(frozen=True)
class AgentLLMFailure:
    error_code: str
    error_message: str
    prompt_version: str
    input_metadata: dict[str, Any]
    raw_text: str | None
    repair_attempted: bool


# AgentLLMFailure.error_code -> error_category（spec §5.2；agent_llm_not_configured 不进新表）
_AGENT_FAILURE_CATEGORY_MAP = {
    "timeout": "timeout",
    "rate_limited": "rate_limited",
    "network": "network",
    "provider": "provider",
    "provider_error": "provider",
    "parse_failed": "parse",
    "validation_failed": "validation",
}


@dataclass(frozen=True)
class _RepairFailure:
    """repair 调用失败的内部结果；category 为 None 表示修复输出仍非法（非传输层失败）。

    attempts 为 repair 调用内部的传输尝试次数（含重试）；为 None 表示未发生传输调用。
    raw_text / parse_error 为 repair 阶段证据：传输层失败（未得到响应）时两者为
    None；得到响应但解析仍失败时携带该响应原文与该次解析错误。
    """

    message: str
    category: AgentLLMErrorCategory | None
    attempts: int | None = None
    raw_text: str | None = None
    parse_error: str | None = None


class UnconfiguredAgentLLMClient:
    """Agent LLM 未配置时的本地占位客户端，不访问外部网络。"""

    def __init__(
        self,
        *,
        missing_fields: tuple[str, ...],
        failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    ) -> None:
        self._missing_fields = missing_fields
        self._failure_sink = failure_sink

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMFailure:
        missing = ", ".join(self._missing_fields)
        message = f"Agent LLM 配置不完整，请设置: {missing}"
        if self._failure_sink is not None:
            self._emit_config_failure(request, message)
        return AgentLLMFailure(
            error_code="agent_llm_not_configured",
            error_message=message,
            prompt_version="0.0.0",
            input_metadata={
                "agent_code": request.agent_code,
                "template_key": request.template_key,
                "request_id": request.request_id,
                "missing_fields": list(self._missing_fields),
            },
            raw_text=None,
            repair_attempted=False,
        )

    # 本地占位客户端不访问外部网络，关闭为空操作（与 AgentLLMClient 关闭契约一致）
    async def aclose(self) -> None:
        return None

    # 发射 setup 阶段配置缺失记录（sink 异常不影响调用方结果）
    def _emit_config_failure(
        self, request: AgentLLMRequest, message: str
    ) -> None:
        try:
            context = request.failure_context
            self._failure_sink(
                LLMCallFailureRecord(
                    call_id=context.call_id,
                    request_id=context.request_id,
                    source=context.source.value,
                    operation=context.operation,
                    biz_type=context.biz_type,
                    biz_id=context.biz_id,
                    project_id=context.project_id,
                    run_id=context.run_id,
                    tenant_id=context.tenant_id,
                    platform_code=context.platform_code,
                    failure_stage="setup",
                    error_category="config",
                    error_code="agent_llm_not_configured",
                    error_message=message,
                    attempts=0,
                    repair_attempted=False,
                    started_at=now_store(),
                    finished_at=now_store(),
                )
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "agent llm config failure sink error request_id=%s",
                request.request_id,
                exc_info=True,
            )


@runtime_checkable
class ChatCompletionsTransport(Protocol):
    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        ...


class OpenAIChatTransport:
    """OpenAI-compatible SDK 传输层；业务代码通过 AgentLLMClient 间接使用。"""

    # 初始化 OpenAI 兼容异步客户端
    def __init__(self, *, base_url: str, api_key: str, timeout_seconds: float) -> None:
        self._client = AsyncOpenAI(
            base_url=base_url.rstrip("/"),
            api_key=api_key,
            timeout=timeout_seconds,
            max_retries=0,
        )

    # 调用 Chat Completions 并返回字典形式响应
    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        response = await self._client.chat.completions.create(**kwargs)
        return response.model_dump()

    # 显式关闭 SDK 客户端：未关闭而 GC 时，openai 的 AsyncHttpxClientWrapper.__del__
    # 会把 aclose() 排成未回收任务，事件循环被 asyncio.run 关闭后报
    # "Task exception was never retrieved / Event loop is closed"。
    # 调用方必须在自己的事件循环内调用（见 reports.storage 报告 LLM 路径）。
    # openai 1.109.x 起移除 AsyncOpenAI.aclose，且 close() 返回协程需等待；
    # 其他版本仍提供 aclose()。按 SDK 提供的方法择一调用并等待 awaitable 结果，
    # 收尾失败不得掩盖真实的业务异常。
    async def aclose(self) -> None:
        close = getattr(self._client, "aclose", None)
        if close is None:
            close = self._client.close
        result = close()
        if inspect.isawaitable(result):
            await result


class DashScopeGenerationTransport:
    """DashScope 原生 Generation API 传输层。"""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float,
        base_url: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url or DEFAULT_DASHSCOPE_BASE_URL

    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        model = str(kwargs.get("model") or self._model)
        messages = kwargs.get("messages") or []
        temperature = kwargs.get("temperature", 0.0)
        extra_body = kwargs.get("extra_body") or {}
        enable_thinking = extra_body.get("enable_thinking")
        response_format = extra_body.get("response_format")

        def _call() -> Any:
            import dashscope

            dashscope.base_http_api_url = self._base_url
            call_kwargs: dict[str, Any] = {
                "api_key": self._api_key,
                "model": model,
                "messages": messages,
                "result_format": "message",
                "temperature": temperature,
            }
            if enable_thinking is not None:
                call_kwargs["enable_thinking"] = enable_thinking
            if response_format is not None:
                call_kwargs["response_format"] = response_format
            return Generation.call(**call_kwargs)

        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(_call),
                timeout=self._timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise TransportTimeoutError(
                f"dashscope request timed out after {self._timeout_seconds}s"
            ) from exc
        except TransportRateLimitError:
            raise
        except TransportNetworkError:
            raise
        except AgentLLMError:
            raise
        except Exception as exc:
            raise _map_dashscope_exception(exc) from exc

        return _dashscope_response_to_completion(response, model=model)


def resolve_dashscope_base_url(base_url: str) -> str:
    """将 Agent LLM base_url 规范为 DashScope 原生 API v1 地址。"""
    normalized = (base_url or "").strip().rstrip("/")
    if not normalized or "compatible-mode" in normalized:
        return DEFAULT_DASHSCOPE_BASE_URL
    return normalized


def build_agent_llm_transport(config: AgentLLMConfig) -> ChatCompletionsTransport:
    provider = (config.provider or AGENT_LLM_PROVIDER_OPENAI).strip().lower()
    if provider == AGENT_LLM_PROVIDER_DASHSCOPE:
        return DashScopeGenerationTransport(
            api_key=config.api_key,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            base_url=resolve_dashscope_base_url(config.base_url),
        )
    return OpenAIChatTransport(
        base_url=config.base_url,
        api_key=config.api_key,
        timeout_seconds=config.timeout_seconds,
    )


class AgentLLMClient:
    """封装结构化输出、重试、解析修复与审计元数据。"""

    # 初始化 LLM 客户端，可选注入自定义传输层
    def __init__(
        self,
        config: AgentLLMConfig,
        *,
        transport: ChatCompletionsTransport | None = None,
        failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        random_uniform: Callable[[float, float], float] | None = None,
    ) -> None:
        self._config = config
        self._transport = transport or build_agent_llm_transport(config)
        self._secrets = (config.api_key,)
        self._failure_sink = failure_sink
        self._sleep = sleep or asyncio.sleep
        self._random_uniform = random_uniform or random.uniform

    # 显式关闭底层传输：OpenAI 兼容 SDK 客户端必须在调用方的事件循环内关闭，
    # 避免 GC 时 SDK __del__ 创建未回收的 aclose 任务；DashScope 传输层
    # 无异步 HTTP 客户端，视为空操作。
    async def aclose(self) -> None:
        close = getattr(self._transport, "aclose", None)
        if close is not None:
            await close()

    # 渲染 Prompt、调用 LLM 并解析/修复结构化 JSON 输出
    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        prepared = self._prepare_input(request)
        system_prompt, user_prompt, prompt_version = render_prompt(
            request.template_key,
            prepared["render_variables"],
        )
        input_metadata = self._build_input_metadata(request, prepared, prompt_version)
        self._log_request(
            request=request,
            input_metadata=input_metadata,
            user_prompt=user_prompt,
        )
        started_at = now_store()
        # 主调用与 repair 共用同一份不可变有效 extra_body（不修改调用方字典）
        effective_extra_body = self._effective_extra_body(request)
        try:
            completion, main_attempts = await self._call_with_retries(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                request_id=request.request_id,
                extra_body=effective_extra_body,
            )
        except AgentLLMError as exc:
            self._emit_failure(
                request,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                prompt_version=prompt_version,
                category=exc.category.value,
                error_message=str(exc),
                raw_text=None,
                repair_attempted=False,
                attempts=exc.attempts,
                started_at=started_at,
                finished_at=now_store(),
            )
            raise

        raw_text = _extract_content(completion)
        usage = completion.get("usage") or {}
        parsed, failure = await self._parse_or_repair(
            raw_text=raw_text,
            output_schema=request.output_schema,
            request_id=request.request_id,
            main_attempts=main_attempts,
            effective_extra_body=effective_extra_body,
        )
        if failure is not None:
            self._emit_failure(
                request,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                prompt_version=prompt_version,
                category=(
                    failure.get("error_category")
                    or _AGENT_FAILURE_CATEGORY_MAP.get(failure["error_code"], "provider")
                ),
                error_message=failure["error_message"],
                raw_text=raw_text,
                repair_attempted=failure["repair_attempted"],
                attempts=failure.get("attempts", 1),
                started_at=started_at,
                finished_at=now_store(),
                error_code=failure["error_code"],
                prompt_tokens=_usage_int(usage, "prompt_tokens"),
                completion_tokens=_usage_int(usage, "completion_tokens"),
                failure_stage="parse",
                initial_parse_error=failure.get("initial_parse_error"),
                repair_raw_response=failure.get("repair_raw_response"),
                repair_parse_error=failure.get("repair_parse_error"),
            )
            return AgentLLMFailure(
                error_code=failure["error_code"],
                error_message=failure["error_message"],
                prompt_version=prompt_version,
                input_metadata=input_metadata,
                raw_text=raw_text,
                repair_attempted=failure["repair_attempted"],
            )

        return AgentLLMResult(
            parsed=parsed,
            prompt_version=prompt_version,
            input_metadata=input_metadata,
            model=str(completion.get("model") or self._config.model),
            prompt_tokens=_usage_int(usage, "prompt_tokens"),
            completion_tokens=_usage_int(usage, "completion_tokens"),
            raw_text=raw_text,
        )

    # 发射 LLM 失败记录（截断 + 脱敏；sink 异常不影响调用方结果）
    def _emit_failure(
        self,
        request: AgentLLMRequest,
        *,
        system_prompt: str,
        user_prompt: str,
        prompt_version: str,
        category: str,
        error_message: str,
        raw_text: str | None,
        repair_attempted: bool,
        attempts: int,
        started_at: Any,
        finished_at: Any,
        error_code: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        failure_stage: str = "invoke",
        initial_parse_error: str | None = None,
        repair_raw_response: str | None = None,
        repair_parse_error: str | None = None,
    ) -> None:
        if self._failure_sink is None:
            return
        try:
            context = request.failure_context

            def _sanitize_failure_body(value: str | None) -> str | None:
                # 脱敏先于截断；None 保持 NULL，空字符串原样保留（与 NULL 语义可区分）
                if value is None:
                    return None
                return _truncate_text(
                    sanitize_message(value, self._secrets),
                    self._config.max_failure_log_chars,
                )[0]

            # 脱敏必须先于截断：截断边界落在密钥内部时，先截断会残留明文片段
            rendered = _truncate_text(
                sanitize_message(
                    system_prompt + "\n\n" + user_prompt,
                    self._secrets,
                ),
                self._config.max_failure_log_chars,
            )[0]
            self._failure_sink(
                LLMCallFailureRecord(
                    call_id=context.call_id,
                    request_id=context.request_id,
                    source=context.source.value,
                    operation=context.operation,
                    biz_type=context.biz_type,
                    biz_id=context.biz_id,
                    project_id=context.project_id,
                    run_id=context.run_id,
                    tenant_id=context.tenant_id,
                    platform_code=context.platform_code,
                    provider=self._config.provider,
                    model=self._config.model,
                    template_key=request.template_key,
                    prompt_version=prompt_version,
                    failure_stage=failure_stage,
                    error_category=category,
                    error_code=error_code,
                    error_message=sanitize_message(error_message, self._secrets),
                    rendered_prompt=rendered,
                    # raw_response 始终表示主调用的首次响应：主调用成功取得
                    # 响应但内容为空字符串时也保存 ""，仅传输层失败（无响应）为 NULL
                    raw_response=(
                        _truncate_text(
                            sanitize_message(raw_text, self._secrets),
                            self._config.max_failure_log_chars,
                        )[0]
                        if raw_text is not None
                        else None
                    ),
                    initial_parse_error=_sanitize_failure_body(initial_parse_error),
                    repair_raw_response=_sanitize_failure_body(repair_raw_response),
                    repair_parse_error=_sanitize_failure_body(repair_parse_error),
                    repair_attempted=repair_attempted,
                    attempts=attempts,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "agent llm failure sink error request_id=%s",
                request.request_id,
                exc_info=True,
            )

    # 截断过长输入变量并记录截断元数据
    def _prepare_input(self, request: AgentLLMRequest) -> dict[str, Any]:
        render_variables: dict[str, str] = {}
        truncated = False
        original_chars = 0
        for key, value in request.variables.items():
            text = "" if value is None else str(value)
            original_chars += len(text)
            clipped, was_truncated = _truncate_text(text, self._config.max_input_chars)
            render_variables[key] = clipped
            truncated = truncated or was_truncated
        return {
            "render_variables": render_variables,
            "input_truncated": truncated,
            "original_input_chars": original_chars,
        }

    # 构建审计用的输入元数据快照
    def _build_input_metadata(
        self,
        request: AgentLLMRequest,
        prepared: dict[str, Any],
        prompt_version: str,
    ) -> dict[str, Any]:
        return {
            "agent_code": request.agent_code,
            "template_key": request.template_key,
            "prompt_version": prompt_version,
            "schema_version": SCHEMA_VERSION,
            "request_id": request.request_id,
            "input_truncated": prepared["input_truncated"],
            "original_input_chars": prepared["original_input_chars"],
            "max_input_chars": self._config.max_input_chars,
        }

    # 记录脱敏后的 LLM 请求日志
    def _log_request(
        self,
        *,
        request: AgentLLMRequest,
        input_metadata: dict[str, Any],
        user_prompt: str,
    ) -> None:
        preview = _truncate_text(user_prompt, 120)[0]
        logger.info(
            "agent_code=%s request_id=%s prompt_version=%s input_truncated=%s "
            "input_preview=%s",
            request.agent_code,
            request.request_id,
            input_metadata["prompt_version"],
            input_metadata["input_truncated"],
            sanitize_message(preview, self._secrets),
        )

    # 计算不可变的有效 extra_body：双开关同时开启才加入 JSON Mode，
    # 返回新字典且永不修改请求对象
    def _effective_extra_body(self, request: AgentLLMRequest) -> dict[str, Any] | None:
        effective = dict(request.extra_body or {})
        if (
            self._config.domain_classifier_json_mode_enabled
            and request.enable_json_mode
        ):
            effective["response_format"] = {"type": "json_object"}
        return effective or None

    # 计算下一次重试前的等待秒数（指数退避 + 均匀抖动；限流优先 Retry-After）
    def _retry_delay_seconds(
        self,
        *,
        attempt: int,
        error: Exception,
        category: AgentLLMErrorCategory,
    ) -> float:
        delay_before_jitter = min(
            self._config.retry_base_seconds * (2 ** (attempt - 1)),
            self._config.retry_max_delay_seconds,
        )
        if category == AgentLLMErrorCategory.RATE_LIMITED:
            retry_after = _retry_after_seconds(error)
            if retry_after is not None:
                delay_before_jitter = retry_after
        return delay_before_jitter + self._random_uniform(
            0.0,
            self._config.retry_jitter_seconds,
        )

    # 带指数退避重试的 Chat Completions 调用；成功返回 (completion, 实际传输次数)
    async def _call_with_retries(
        self,
        *,
        messages: list[dict[str, str]],
        request_id: str,
        extra_body: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], int]:
        last_error: Exception | None = None
        category = AgentLLMErrorCategory.PROVIDER
        for attempt in range(1, self._config.max_attempts + 1):
            try:
                call_kwargs: dict[str, Any] = {
                    "model": self._config.model,
                    "messages": messages,
                    "temperature": self._config.temperature,
                }
                if extra_body:
                    call_kwargs["extra_body"] = extra_body
                completion = await self._transport.create_chat_completion(**call_kwargs)
                return completion, attempt
            except APITimeoutError as exc:
                last_error = exc
                category = AgentLLMErrorCategory.TIMEOUT
            except TransportTimeoutError as exc:
                last_error = exc
                category = AgentLLMErrorCategory.TIMEOUT
            except RateLimitError as exc:
                last_error = exc
                category = AgentLLMErrorCategory.RATE_LIMITED
            except TransportRateLimitError as exc:
                last_error = exc
                category = AgentLLMErrorCategory.RATE_LIMITED
            except APIConnectionError as exc:
                last_error = exc
                category = AgentLLMErrorCategory.NETWORK
            except TransportNetworkError as exc:
                last_error = exc
                category = AgentLLMErrorCategory.NETWORK
            except Exception as exc:
                raise AgentLLMError(
                    f"agent llm provider error request_id={request_id}: {exc}",
                    category=AgentLLMErrorCategory.PROVIDER,
                    secrets=self._secrets,
                    attempts=attempt,
                ) from exc

            exception_type = type(last_error).__name__
            sanitized_message = sanitize_message(str(last_error), self._secrets)
            if attempt >= self._config.max_attempts:
                logger.warning(
                    "agent llm retry exhausted request_id=%s attempt=%s category=%s "
                    "exception_type=%s message=%s",
                    request_id,
                    attempt,
                    category.value,
                    exception_type,
                    sanitized_message,
                    extra={
                        "attempt": attempt,
                        "error_category": category.value,
                        "exception_type": exception_type,
                    },
                )
                raise AgentLLMError(
                    f"agent llm failed after {self._config.max_attempts} attempts "
                    f"request_id={request_id}: {last_error}",
                    category=category,
                    secrets=self._secrets,
                    attempts=attempt,
                ) from last_error

            next_delay_seconds = self._retry_delay_seconds(
                attempt=attempt,
                error=last_error,
                category=category,
            )
            next_delay_ms = round(next_delay_seconds * 1000)
            logger.warning(
                "agent llm retry scheduled request_id=%s attempt=%s category=%s "
                "exception_type=%s next_delay_ms=%s message=%s",
                request_id,
                attempt,
                category.value,
                exception_type,
                next_delay_ms,
                sanitized_message,
                extra={
                    "attempt": attempt,
                    "error_category": category.value,
                    "exception_type": exception_type,
                    "next_delay_ms": next_delay_ms,
                },
            )
            await self._sleep(next_delay_seconds)
        raise AgentLLMError(
            f"agent llm failed request_id={request_id}",
            category=AgentLLMErrorCategory.PROVIDER,
            secrets=self._secrets,
            attempts=self._config.max_attempts,
        )

    # 解析 JSON 输出，失败时尝试 LLM 修复
    async def _parse_or_repair(
        self,
        *,
        raw_text: str,
        output_schema: type[BaseModel],
        request_id: str,
        main_attempts: int,
        effective_extra_body: dict[str, Any] | None = None,
    ) -> tuple[BaseModel | None, dict[str, Any] | None]:
        parsed, error = _parse_structured_output(raw_text, output_schema)
        if parsed is not None:
            return parsed, None

        repair_attempted = True
        repaired = await self._repair(
            raw_text,
            error or "invalid output",
            output_schema,
            request_id,
            extra_body=effective_extra_body,
        )
        if isinstance(repaired, BaseModel):
            return repaired, None

        error_code = (
            "validation_failed"
            if error and "validation" in error.lower()
            else "parse_failed"
        )
        return None, {
            "error_code": error_code,
            "error_message": repaired.message,
            "repair_attempted": repair_attempted,
            "error_category": (
                repaired.category.value if repaired.category is not None else None
            ),
            # 总传输尝试次数：主调用实际次数 + repair 内部实际次数（未发生传输调用时计 1 次）
            "attempts": main_attempts + (repaired.attempts or 1),
            # repair 诊断证据：首次解析错误、repair 原文与 repair 解析错误
            # （repair 传输失败未得到响应时为 None；空字符串与 None 语义可区分）
            "initial_parse_error": error,
            "repair_raw_response": repaired.raw_text,
            "repair_parse_error": repaired.parse_error,
        }

    # 调用修复 Prompt 让 LLM 修正不符合 Schema 的输出
    async def _repair(
        self,
        raw_text: str,
        validation_errors: str,
        output_schema: type[BaseModel],
        request_id: str,
        extra_body: dict[str, Any] | None = None,
    ) -> BaseModel | _RepairFailure:
        repair_user = REPAIR_USER_TEMPLATE.format(
            raw_text=_truncate_text(raw_text, self._config.max_input_chars)[0],
            validation_errors=validation_errors,
            schema_hint=json.dumps(output_schema.model_json_schema(), ensure_ascii=False),
        )
        try:
            completion, repair_attempts = await self._call_with_retries(
                messages=[
                    {"role": "system", "content": REPAIR_SYSTEM_PROMPT},
                    {"role": "user", "content": repair_user},
                ],
                request_id=f"{request_id}-repair",
                extra_body=extra_body,
            )
        except AgentLLMError as exc:
            # 传输层失败（未得到任何响应）：repair 证据字段保持 None
            return _RepairFailure(str(exc), exc.category, exc.attempts)

        repaired_text = _extract_content(completion)
        parsed, error = _parse_structured_output(repaired_text, output_schema)
        if parsed is not None:
            logger.info(
                "agent llm repair succeeded request_id=%s repair_prompt_version=%s",
                request_id,
                REPAIR_PROMPT_VERSION,
            )
            return parsed
        # 得到响应但解析仍失败：携带 repair 原文与该次解析错误
        return _RepairFailure(
            error or "repair failed", None, repair_attempts, repaired_text, error
        )


def create_agent_llm_client(
    config: AgentLLMConfig,
    *,
    transport: ChatCompletionsTransport | None = None,
    failure_sink: Callable[[LLMCallFailureRecord], None] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    random_uniform: Callable[[float, float], float] | None = None,
) -> AgentLLMClient:
    """工厂方法：业务代码通过此函数获取客户端，不直接实例化 SDK。"""
    return AgentLLMClient(
        config,
        transport=transport,
        failure_sink=failure_sink,
        sleep=sleep,
        random_uniform=random_uniform,
    )


# 从限流异常中提取有效的 Retry-After 秒数；无值或无效（负数、NaN、无穷大、不可解析）时返回 None
def _retry_after_seconds(error: Exception) -> float | None:
    raw_value: Any = None
    if isinstance(error, TransportRateLimitError):
        raw_value = error.retry_after_seconds
    elif isinstance(error, RateLimitError):
        response = getattr(error, "response", None)
        headers = getattr(response, "headers", None)
        if headers is not None:
            raw_value = headers.get("retry-after")
    if raw_value is None:
        return None
    try:
        seconds = float(raw_value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _dashscope_response_to_completion(response: Any, *, model: str) -> dict[str, Any]:
    status_code = int(getattr(response, "status_code", 0) or 0)
    if status_code != 200:
        _raise_for_dashscope_response(response)

    content = _extract_dashscope_content(response)
    usage = getattr(response, "usage", None) or {}
    prompt_tokens = _dashscope_usage_int(usage, "input_tokens")
    completion_tokens = _dashscope_usage_int(usage, "output_tokens")
    return {
        "model": model,
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    }


def _extract_dashscope_content(response: Any) -> str:
    output = getattr(response, "output", None)
    if output is None:
        return ""

    if isinstance(output, dict):
        choices = output.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str):
                    return content
        text = output.get("text")
        if isinstance(text, str):
            return text
        return ""

    choices = getattr(output, "choices", None)
    if choices:
        message = getattr(choices[0], "message", None)
        if message is not None:
            content = getattr(message, "content", None)
            if isinstance(content, str):
                return content
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str):
                    return content

    text = getattr(output, "text", None)
    return text if isinstance(text, str) else ""


def _dashscope_usage_int(usage: Any, key: str) -> int | None:
    if isinstance(usage, dict):
        value = usage.get(key)
    else:
        value = getattr(usage, key, None)
    return int(value) if isinstance(value, int) else None


def _raise_for_dashscope_response(response: Any) -> None:
    status_code = int(getattr(response, "status_code", 0) or 0)
    code = str(getattr(response, "code", "") or "")
    message = str(getattr(response, "message", "") or "dashscope api error")
    detail = f"dashscope api error status={status_code} code={code}: {message}"

    if status_code == 429 or "Throttling" in code or "RateQuota" in code:
        raise TransportRateLimitError(detail)
    if status_code >= 500:
        raise TransportNetworkError(detail)
    raise AgentLLMError(
        detail,
        category=AgentLLMErrorCategory.PROVIDER,
    )


def _map_dashscope_exception(exc: Exception) -> Exception:
    message = str(exc)
    lowered = message.lower()
    if "timeout" in lowered or "timed out" in lowered:
        return TransportTimeoutError(message)
    if "rate" in lowered and "limit" in lowered:
        return TransportRateLimitError(message)
    if "connection" in lowered or "network" in lowered:
        return TransportNetworkError(message)
    return AgentLLMError(
        f"dashscope transport error: {exc}",
        category=AgentLLMErrorCategory.PROVIDER,
    )


# 截断文本至最大字符数并返回是否已截断
def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    if max_chars <= 3:
        return "..."[:max_chars], True
    return text[: max_chars - 3] + "...", True


# 从 Chat Completions 响应字典中提取文本内容
def _extract_content(completion: dict[str, Any]) -> str:
    choices = completion.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    return content if isinstance(content, str) else ""


# 从 usage 字典中安全提取整型 Token 计数
def _usage_int(usage: dict[str, Any], key: str) -> int | None:
    value = usage.get(key)
    return int(value) if isinstance(value, int) else None


# 将 LLM 原始 JSON 文本解析并校验为目标 Pydantic 模型
def _parse_structured_output(
    raw_text: str,
    output_schema: type[BaseModel],
) -> tuple[BaseModel | None, str | None]:
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return None, f"json decode error: {exc.msg}"

    try:
        return output_schema.model_validate(payload), None
    except ValidationError as exc:
        return None, f"validation error: {exc.errors()}"
