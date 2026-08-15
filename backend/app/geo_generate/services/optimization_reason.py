"""优化理由生成：协议、真实生成器与默认工厂（async LLM 核心）。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol

from app.core.config import Settings, get_settings
from app.core.exceptions import BusinessException
from app.core.llm_failure_log import LLMCallContext
from app.geo_generate.services.llm import (
    AsyncGenerateLlm,
    GenerateLlmError,
    prepare_parsed_request,
)
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.optimization_reason_prompt import (
    ReasonModelOutput,
    ReasonOutputValidationError,
    validate_reason_model_output,
)
from app.geo_generate.services.prompts import (
    OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
    ReasonPromptBuildError,
    build_reason_prompts,
    build_reason_retry_user_prompt,
    check_reason_prompt_length,
)

# 优化理由 transport retry 与业务修正重试共享的请求预算，默认取 GEO_GENERATE_LLM_MAX_ATTEMPTS
DEFAULT_MAX_ATTEMPTS = 3

_REASON_ERROR_SUMMARIES: dict[str, str] = {
    "reason_input_invalid": "优化理由输入无效",
    "reason_input_too_long": "优化理由输入超长",
    "reason_llm_unavailable": "优化理由生成服务不可用",
    "reason_output_invalid": "优化理由输出无效",
    "reason_insufficient_evidence": "优化理由证据不足",
}


def _summary_for_reason_error(error_code: str) -> str:
    """仅返回固定中文摘要，不拼接 Prompt / 回答 / 首次输出 / 上游响应。"""
    try:
        return _REASON_ERROR_SUMMARIES[error_code]
    except KeyError as exc:
        raise ValueError(f"unsupported reason error code: {error_code}") from exc


def _business_failure(error_code: str) -> BusinessException:
    return BusinessException(
        message=_summary_for_reason_error(error_code),
        code=50346,
    )


class OptimizationReasonGenerator(Protocol):
    async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        """返回 (optimization_reason, reason_prompt, reason_model)。"""

    async def aclose(self) -> None:
        """释放边界创建的异步 LLM 资源（同一事件循环内恰好一次）。"""


class UnconfiguredOptimizationReasonGenerator:
    async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        raise BusinessException(message="优化理由生成能力未配置", code=50346)

    async def aclose(self) -> None:
        """未配置生成器无资源可关闭。"""


class LlmOptimizationReasonGenerator:
    def __init__(
        self,
        llm: AsyncGenerateLlm,
        *,
        failure_context: LLMCallContext,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")
        self._llm = llm
        self._failure_context = failure_context
        self._max_attempts = max_attempts
        self._sleep = sleep

    async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        try:
            first_prompt = build_reason_prompts(issue_context)
        except ReasonPromptBuildError as exc:
            raise _business_failure(exc.code) from exc

        system = first_prompt.system
        user = first_prompt.user
        # transport retry 与业务修正重试共享 max_attempts 预算（SPEC：不突破预算）。
        # transport 瞬时错误走统一指数退避（2/4s）；业务校验失败修正重试保留模块内控制。
        used = 0
        while True:
            budget = self._max_attempts - used
            if budget <= 0:
                raise _business_failure("reason_llm_unavailable")

            async def operation() -> ReasonModelOutput:
                nonlocal used
                used += 1
                request = prepare_parsed_request(
                    system_prompt=system,
                    user_prompt=user,
                    response_model=ReasonModelOutput,
                    temperature=0,
                    max_tokens=OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
                )
                return await self._llm.generate_parsed(
                    request,
                    failure_context=self._failure_context,
                )

            try:
                model = await run_llm_with_transport_retry(
                    operation,
                    max_attempts=budget,
                    sleep=self._sleep,
                )
            except GenerateLlmError as exc:
                raise _business_failure("reason_llm_unavailable") from exc

            raw_for_retry = model.model_dump_json(ensure_ascii=False)
            try:
                validated = validate_reason_model_output(
                    model,
                    issue_context=issue_context,
                )
            except ReasonOutputValidationError as exc:
                if exc.terminal:
                    raise _business_failure("reason_insufficient_evidence") from exc
                if used < self._max_attempts:
                    retry_user = build_reason_retry_user_prompt(
                        base_user_prompt=first_prompt.user,
                        invalid_output=raw_for_retry,
                        errors=exc.errors,
                    )
                    try:
                        check_reason_prompt_length(system, retry_user)
                    except ReasonPromptBuildError as build_exc:
                        raise _business_failure(build_exc.code) from build_exc
                    user = retry_user
                    continue
                raise _business_failure("reason_output_invalid") from exc

            # 落库 reason_prompt 的 system 保持原始 system（不带注入的 JSON Schema），
            # user 为最后一次实际请求的 user prompt。
            return (
                validated.optimization_reason,
                {"system": system, "user": user},
                self._llm.model,
            )

    async def aclose(self) -> None:
        """关闭底层 AsyncGenerateLlm（其 aclose 幂等，可安全重复调用）。"""
        llm = self._llm
        if llm is not None:
            await llm.aclose()


async def build_default_optimization_reason_generator(
    settings: Settings | None = None,
) -> OptimizationReasonGenerator:
    from app.core.llm_failure_log import (
        LLMFailureSource,
        build_llm_failure_sink,
    )

    cfg = settings or get_settings()
    if not cfg.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED:
        return UnconfiguredOptimizationReasonGenerator()
    # 配置缺失由 AsyncGenerateLlm.from_settings 受控抛出，不记录配置值
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_OPTIMIZATION_REASON,
        operation="generate_optimization_reason",
        biz_type="optimization_reason",
    )
    max_attempts = int(getattr(cfg, "GEO_GENERATE_LLM_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS))
    llm = await AsyncGenerateLlm.from_settings(
        cfg,
        failure_context=context,
        failure_sink=build_llm_failure_sink(),
    )
    return LlmOptimizationReasonGenerator(
        llm,
        failure_context=context,
        max_attempts=max_attempts,
    )
