"""run 级整体分析：一次无工具 LLM 逻辑调用生成唯一 Markdown 理由。

SPEC（骨架运行整体分析理由）§4 / §7.3：
- 单独输出契约 ``RunAnalysisOutput``（analysis_reason 去空白后非空）；
- transport retry 与 parse_error 共享最多 3 次实际请求（temperature=0，
  不设 max_tokens：思考模型下截断风险）；
- 非可重试错误立即失败；预算耗尽抛 ``RunAnalysisBudgetExhausted``；
- 不访问数据库、不调用工具：输入由执行层冻结快照提供。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel, ConfigDict, field_validator

from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.skeleton.prompts import (
    build_skeleton_run_analysis_system_prompt,
    build_skeleton_run_analysis_user_prompt,
)

# 单阶段默认最多实际请求次数（SPEC §7.3：与组合合成同口径）
DEFAULT_RUN_ANALYSIS_MAX_ATTEMPTS = 3


class RunAnalysisOutput(BaseModel):
    """整体分析唯一输出：Markdown 理由字符串（去首尾空白后非空）。"""

    model_config = ConfigDict(extra="forbid")

    analysis_reason: str

    @field_validator("analysis_reason")
    @classmethod
    def _reason_nonempty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("analysis_reason 不能为空白")
        return stripped


class RunAnalysisBudgetExhausted(Exception):
    """请求预算耗尽且仍无有效产出（执行层将汇总 task 记为失败）。"""


def _is_retryable_parse_error(exc: GenerateLlmError) -> bool:
    """可预算重试的「无可用 JSON 产出」错误（空内容/解析/校验失败）。"""
    return exc.code == "parse_error"


async def synthesize_run_analysis(
    *,
    input_payload: Mapping,
    llm: GenerateLlm,
    max_attempts: int = DEFAULT_RUN_ANALYSIS_MAX_ATTEMPTS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    """一次整体 LLM 分析：返回 Markdown 理由字符串。

    - 输入为执行层冻结的整体输入 payload（渲染与预算拟合同一函数）；
    - parse_error（空白 / 额外字段 / 畸形 JSON / 校验失败）与 transport
      失败共享 ``max_attempts`` 次实际请求预算；
    - 预算耗尽抛 ``RunAnalysisBudgetExhausted``；非可重试错误原样抛出。
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")

    system_prompt = build_skeleton_run_analysis_system_prompt()
    user_prompt = build_skeleton_run_analysis_user_prompt(input_payload)
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            raise RunAnalysisBudgetExhausted("整体分析产出无效超预算")

        def operation() -> RunAnalysisOutput:
            nonlocal used
            used += 1
            # 不传 max_tokens：思考模型下限制输出上限会截断 JSON/Markdown
            return llm.generate_parsed(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_format=RunAnalysisOutput,
                temperature=0,
            )

        try:
            output = await run_llm_with_transport_retry(
                operation,
                max_attempts=budget,
                sleep=sleep,
            )
        except GenerateLlmError as exc:
            if _is_retryable_parse_error(exc):
                continue
            raise
        return output.analysis_reason


__all__ = [
    "DEFAULT_RUN_ANALYSIS_MAX_ATTEMPTS",
    "RunAnalysisBudgetExhausted",
    "RunAnalysisOutput",
    "synthesize_run_analysis",
]
