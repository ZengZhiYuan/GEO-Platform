"""优化理由生成：协议、真实生成器与默认工厂。"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from app.core.config import Settings, get_settings
from app.core.exceptions import BusinessException
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.optimization_reason_prompt import ReasonModelOutput
from app.geo_generate.services.prompts import (
    OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
    ReasonPromptBuildError,
    build_reason_prompts,
)

_REASON_ERROR_SUMMARIES: dict[str, str] = {
    "reason_input_invalid": "优化理由输入无效",
    "reason_input_too_long": "优化理由输入超长",
    "reason_llm_unavailable": "优化理由生成服务不可用",
    "reason_output_invalid": "优化理由输出无效",
    "reason_insufficient_evidence": "优化理由证据不足",
}

# 临时：跳过输出契约校验时，空理由 / insufficient_evidence 的落库兜底句。
_REASON_FALLBACK = "待优化平台的回答证据不足，暂无法归纳具体优化原因。"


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


def _reason_text_from_model(model: ReasonModelOutput) -> str:
    """从已解析模型取理由；空理由或证据不足时用固定兜底（临时绕过校验）。"""
    raw = model.optimization_reason
    if isinstance(raw, str):
        text = raw.strip()
        if text:
            return text
    return _REASON_FALLBACK


class OptimizationReasonGenerator(Protocol):
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        """返回 (optimization_reason, reason_prompt, reason_model)。"""


class UnconfiguredOptimizationReasonGenerator:
    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        raise BusinessException(message="优化理由生成能力未配置", code=50346)


class LlmOptimizationReasonGenerator:
    def __init__(
        self,
        llm: GenerateLlm,
        *,
        sleep: Callable[[float], None] = time.sleep,
        retry_delay_seconds: float = 1.0,
    ) -> None:
        self._llm = llm
        self._sleep = sleep
        self._retry_delay_seconds = retry_delay_seconds

    def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        try:
            first_prompt = build_reason_prompts(issue_context)
        except ReasonPromptBuildError as exc:
            raise _business_failure(exc.code) from exc

        system = first_prompt.system
        user = first_prompt.user
        # 临时：跳过输出契约校验与纠错重试；仅 LLM 瞬时错误可同 Prompt 重试一次。
        # 恢复校验时请还原 validate_reason_model_output / 修正重试分支。
        for attempt in range(2):
            try:
                model = self._llm.generate_parsed(
                    system_prompt=system,
                    user_prompt=user,
                    response_format=ReasonModelOutput,
                    temperature=0,
                    max_tokens=OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
                )
            except GenerateLlmError as exc:
                if attempt == 0 and exc.retryable:
                    self._sleep(self._retry_delay_seconds)
                    continue
                raise _business_failure("reason_llm_unavailable") from exc

            return (
                _reason_text_from_model(model),
                {"system": system, "user": user},
                self._llm.model,
            )

        # 理论上不可达：循环内已覆盖失败分支
        raise _business_failure("reason_llm_unavailable")


def build_default_optimization_reason_generator(
    settings: Settings | None = None,
) -> OptimizationReasonGenerator:
    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMFailureSource,
        build_llm_failure_sink,
    )

    cfg = settings or get_settings()
    if not cfg.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED:
        return UnconfiguredOptimizationReasonGenerator()
    # 配置缺失由 GenerateLlm.from_settings 受控抛出，不记录配置值
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_OPTIMIZATION_REASON,
        operation="generate_optimization_reason",
        biz_type="optimization_reason",
    )
    return LlmOptimizationReasonGenerator(
        GenerateLlm.from_settings(
            cfg,
            failure_context=context,
            failure_sink=build_llm_failure_sink(),
        )
    )
