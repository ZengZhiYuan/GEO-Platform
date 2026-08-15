"""骨架组合两阶段无工具 LLM 合成（SPEC §8 / §9 / §10）。

JSON 阶段用 prepared parsed request（JSON object 模式，JSON Schema 只注入
一次），parse / schema 失败带错误摘要修正；guide_json 结构合法但紧凑序列化
超过 20,000 字符上限时按 ``guide_json_too_large`` 补记业务失败并压缩修正；
Markdown 阶段用 prepared text request 取纯文本，不解析、不扫描内容。

两阶段都通过 ``run_llm_with_transport_retry`` 执行 transport retry，
且 transport retry 与结构修正 / 超限修正 / 空文本重试共享本阶段实际请求
预算（SPEC §8.2 / §8.4：单阶段默认最多 3 次，两阶段最坏共 6 次）。

每次 LLM 调用与业务失败上报都显式传入 ``failure_context``；JSON 阶段
URL 集在进入本模块前冻结，修正重试不重选 URL。

本模块无任何抓取 / 工具调用逻辑，两阶段输入均由调用方提供。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace

from app.core.llm_failure_log import LLMCallContext
from app.geo_generate.agents.skeleton_agent import (
    ComboInput,
    ComboResult,
    FetchSummary,
)
from app.geo_generate.services.llm import AsyncGenerateLlm, GenerateLlmError
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.prompts import (
    MAX_GUIDE_JSON_SERIALIZED_CHARS,
    build_skeleton_synthesize_guide_too_large_correction_prompt,
    build_skeleton_synthesize_json_correction_prompt,
    build_skeleton_synthesize_json_request,
    build_skeleton_synthesize_markdown_request,
)
from app.geo_generate.services.skeleton_guide_schema import GuideJson
from app.geo_generate.services.skeleton_selection import SelectedComboUrl

# 每个 LLM 阶段默认最多实际请求次数（SPEC §8.4：JSON 3 + Markdown 3 = 6）
DEFAULT_MAX_ATTEMPTS = 3


class SkeletonStageBudgetExhausted(Exception):
    """单阶段请求预算耗尽且仍无可用产出（JSON 结构失败 / Markdown 空文本）。

    由 ``synthesize_combo`` 转换为 ``skipped / invalid_output`` 终态。
    ``summary`` 当前无消费方：为 Task 10 接线诊断（落库错误摘要）预留，
    本任务仅透传 JSON 阶段的最后一次结构错误摘要。
    """

    def __init__(self, message: str, *, summary: str | None = None) -> None:
        super().__init__(message)
        self.summary = summary


def derive_fetch_summary(bodies: Mapping[str, str]) -> FetchSummary:
    """从正文集合推导兜底抓取台账。

    attempted / succeeded = 有非空正文的 URL 数（本任务只有这些 URL 参与
    LLM）；Task 10 接线后由 pipeline 用真实抓取台账覆盖该推导值。
    """
    n = sum(1 for body in bodies.values() if body and body.strip())
    return FetchSummary(
        total=n,
        attempted=n,
        succeeded=n,
        skipped=0,
        method_counts={},
    )


def _usable_urls(
    final_selected: Sequence[SelectedComboUrl],
    bodies: Mapping[str, str],
) -> list[SelectedComboUrl]:
    """过滤出在 bodies 中有非空正文的最终 URL（SPEC §7 同一定义）。"""
    return [u for u in final_selected if (bodies.get(u.value.url) or "").strip()]


def _skipped(
    skip_reason: str,
    bodies: Mapping[str, str],
    fetch_summary: FetchSummary | None,
) -> ComboResult:
    summary = fetch_summary or derive_fetch_summary(bodies)
    return ComboResult(
        status="skipped",
        skip_reason=skip_reason,
        markdown=None,
        fetch_summary=summary,
    )


def _is_empty_output_error(exc: GenerateLlmError) -> bool:
    """Markdown 阶段可预算重试的「无可用文本」错误。"""
    return exc.code == "empty_content"


async def _json_stage(
    *,
    combo: ComboInput,
    selected: Sequence[SelectedComboUrl],
    bodies: Mapping[str, str],
    llm: AsyncGenerateLlm,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
    failure_context: LLMCallContext,
) -> GuideJson:
    """JSON 阶段：prepared parsed request 产出 guide_json，失败带摘要/压缩修正。"""
    # URL 集在进入 synthesize 前冻结：基础 request 只构造一次，
    # 后续修正只追加修正段，不重选 URL。
    base_request = build_skeleton_synthesize_json_request(
        combo=combo, urls=[u.value for u in selected], bodies=bodies
    )
    error_summary: str | None = None
    guide_too_large = False
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            raise SkeletonStageBudgetExhausted(
                "guide_json 结构校验超预算",
                summary=error_summary,
            )
        request = base_request
        if guide_too_large:
            request = replace(
                base_request,
                user_prompt=(
                    base_request.user_prompt
                    + "\n\n"
                    + build_skeleton_synthesize_guide_too_large_correction_prompt()
                ),
            )
        elif error_summary is not None:
            request = replace(
                base_request,
                user_prompt=(
                    base_request.user_prompt
                    + "\n\n"
                    + build_skeleton_synthesize_json_correction_prompt(error_summary)
                ),
            )

        async def operation() -> GuideJson:
            nonlocal used
            used += 1
            return await llm.generate_parsed(
                request=request, failure_context=failure_context
            )

        try:
            guide = await run_llm_with_transport_retry(
                operation,
                max_attempts=budget,
                sleep=sleep,
            )
        except GenerateLlmError as exc:
            # parse/schema 结构失败：消耗本轮请求后按剩余预算修正重试；
            # 其余错误（missing/empty、4xx 等）原样抛出，转 failed。
            if exc.code == "parse_error" and exc.detail is not None:
                error_summary = exc.detail
                guide_too_large = False
                continue
            raise

        # 结构校验通过后按单一序列化口径检查 guide_json 长度（SPEC §10.2）
        serialized = guide.model_dump_json(exclude_none=False)
        if len(serialized) > MAX_GUIDE_JSON_SERIALIZED_CHARS:
            # 业务校验失败：同 call_id 补记，再按剩余预算压缩修正
            await llm.report_business_failure(
                failure_context=failure_context,
                error_category="parse",
                code="guide_json_too_large",
                message=(
                    "guide_json 紧凑序列化超过 "
                    f"{MAX_GUIDE_JSON_SERIALIZED_CHARS} 字符上限"
                ),
                raw_response=serialized,
                attempts=1,
            )
            guide_too_large = True
            error_summary = None
            continue
        return guide


async def _markdown_stage(
    *,
    combo: ComboInput,
    selected: Sequence[SelectedComboUrl],
    bodies: Mapping[str, str],
    guide_json: GuideJson,
    llm: AsyncGenerateLlm,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
    failure_context: LLMCallContext,
) -> str:
    """Markdown 阶段：prepared text request 直接取纯文本；空文本按剩余预算重试。"""
    base_request = build_skeleton_synthesize_markdown_request(
        combo=combo, urls=[u.value for u in selected], bodies=bodies, guide_json=guide_json
    )
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            raise SkeletonStageBudgetExhausted("guide_markdown 空文本超预算")

        async def operation() -> str:
            nonlocal used
            used += 1
            return await llm.generate_text(
                request=base_request, failure_context=failure_context
            )

        try:
            text = await run_llm_with_transport_retry(
                operation,
                max_attempts=budget,
                sleep=sleep,
            )
        except GenerateLlmError as exc:
            # 空文本/缺失内容是本阶段可重试的业务语义；其余错误原样抛出。
            if _is_empty_output_error(exc):
                continue
            raise
        # generate_text 已保证 strip 后非空；此处为最终防线，不做内容扫描。
        if text and text.strip():
            return text


async def synthesize_combo(
    *,
    combo: ComboInput,
    final_selected: Sequence[SelectedComboUrl],
    bodies: Mapping[str, str],
    llm: AsyncGenerateLlm,
    failure_context: LLMCallContext,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    fetch_summary: FetchSummary | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ComboResult:
    """两阶段无工具合成：JSON（guide_json）→ Markdown（写作指导）。

    - ``final_selected`` 为空或全部无正文：不调 LLM，返回
      ``skipped / all_urls_fetch_failed``。
    - JSON / Markdown 阶段超过本阶段预算仍无可用产出（结构失败、guide_json
      超限修正失败或空文本）：返回 ``skipped / invalid_output``。
    - 非 retryable LLM 调用错误（4xx、空响应等）原样抛出，由上层转 failed。
    - ``final_selected`` 是进入本模块前冻结的最终 URL 集：修正重试不重选。
    - ``failure_context`` 显式传入每次 LLM 调用与业务失败上报。
    - ``fetch_summary`` 可由调用方传入（Task 10 用真实抓取台账）；
      缺省时从 ``bodies`` 推导兜底值。
    - ``sleep`` 仅用于测试注入，避免真实等待退避延迟。
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")

    usable = _usable_urls(final_selected, bodies)
    if not usable:
        return _skipped("all_urls_fetch_failed", bodies, fetch_summary)

    summary = fetch_summary or derive_fetch_summary(bodies)
    try:
        guide = await _json_stage(
            combo=combo,
            selected=usable,
            bodies=bodies,
            llm=llm,
            max_attempts=max_attempts,
            sleep=sleep,
            failure_context=failure_context,
        )
    except SkeletonStageBudgetExhausted:
        # JSON 预算耗尽 → skipped/invalid_output；exc.summary（最后一次结构错误
        # 摘要）为 Task 10 诊断预留，届时随错误摘要落库，本任务不消费。
        return _skipped("invalid_output", bodies, summary)

    try:
        markdown = await _markdown_stage(
            combo=combo,
            selected=usable,
            bodies=bodies,
            guide_json=guide,
            llm=llm,
            max_attempts=max_attempts,
            sleep=sleep,
            failure_context=failure_context,
        )
    except SkeletonStageBudgetExhausted:
        # Markdown 预算耗尽 → skipped/invalid_output（Task 10 诊断预留同 JSON 阶段）
        return _skipped("invalid_output", bodies, summary)

    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown=markdown,
        fetch_summary=summary,
        guide_json=guide.model_dump(mode="json"),
    )


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "SkeletonStageBudgetExhausted",
    "derive_fetch_summary",
    "synthesize_combo",
]
