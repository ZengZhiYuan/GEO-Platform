"""生成域自有 LLM 封装（openai-compatible 同步 chat completion）。

不依赖 geo_monitoring.agents.llm。配置 / 初始化 / 调用 / 空内容失败
统一写入共享 LLM 失败审计日志（先脱敏后截断，写入失败不影响业务）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from openai import APIConnectionError, APIError, APITimeoutError, OpenAI, RateLimitError

from app.core.config import Settings, get_settings
from app.core.llm_failure_log import LLMCallContext, LLMCallFailureRecord
from app.core.timezone import now_store

logger = logging.getLogger(__name__)


class GenerateLlmError(Exception):
    """生成域 LLM 调用失败。"""


class GenerateLlmNotConfiguredError(GenerateLlmError):
    """生成域 LLM 配置缺失（base_url / api_key / model）。"""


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
    ) -> str:
        context = failure_context or self._failure_context
        # 记住本次调用上下文：供调用方在 generate_text 成功后补记业务解析失败（同 call_id）
        self._last_context = context
        started_at = now_store()
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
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
            raise GenerateLlmError(str(exc) or exc.__class__.__name__) from exc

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
            raise GenerateLlmError("LLM response missing message content") from exc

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
            raise GenerateLlmError("LLM response content is empty")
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
                "generate llm failure record write failed source=%s operation=%s",
                ctx.source,
                ctx.operation,
                exc_info=True,
            )
