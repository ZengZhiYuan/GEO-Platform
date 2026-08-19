"""骨架组合单阶段无工具 LLM 合成（SPEC §8）。

一次 ``generate_text`` 调用：输入正文与引用数据，直接输出简短的
Markdown 骨架（标题模式 + H2/H3 章节结构 + 每节要点），不再产出
guide_json。空文本按剩余预算重试；transport retry 与空文本重试共享
本阶段实际请求预算（SPEC §8.2 / §8.4：默认最多 3 次）。

本模块无任何抓取 / 工具调用逻辑，输入均由调用方提供。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence

from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
)
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.skeleton.prompts import (
    build_skeleton_synthesize_markdown_system_prompt,
    build_skeleton_synthesize_markdown_user_prompt,
)

# 单阶段默认最多实际请求次数（SPEC §8.4）
DEFAULT_MAX_ATTEMPTS = 3


class SkeletonStageBudgetExhausted(Exception):
    """请求预算耗尽且仍无可用产出（Markdown 空文本）。

    由 ``synthesize_combo`` 转换为 ``skipped / invalid_output`` 终态。
    """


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
    final_urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
) -> list[ComboUrlInput]:
    """过滤出在 bodies 中有非空正文的最终 URL（SPEC §7 同一定义）。"""
    return [u for u in final_urls if (bodies.get(u.url) or "").strip()]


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
    """本阶段可预算重试的「无可用文本」错误。"""
    return exc.code == "empty_content"


async def _markdown_stage(
    *,
    combo: ComboInput,
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    llm: GenerateLlm,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
) -> str:
    """单阶段：基于正文与引用数据直接产出简短 Markdown 骨架。

    空文本按剩余预算重试，不扫描内容。
    """
    system_prompt = build_skeleton_synthesize_markdown_system_prompt(
        site_name=combo.site_name,
        domain=combo.normalized_domain,
        article_type_name=combo.article_type.name,
        analysis_dimension=combo.analysis_dimension,
    )
    user_prompt = build_skeleton_synthesize_markdown_user_prompt(
        combo=combo,
        urls=urls,
        bodies=bodies,
    )
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            raise SkeletonStageBudgetExhausted("骨架 Markdown 空文本超预算")

        def operation() -> str:
            nonlocal used
            used += 1
            return llm.generate_text(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0,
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
    final_urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    llm: GenerateLlm,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    fetch_summary: FetchSummary | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ComboResult:
    """单阶段合成：直接产出简短 Markdown 骨架。

    - ``final_urls`` 为空或全部无正文：不调 LLM，返回
      ``skipped / all_urls_fetch_failed``。
    - 超过本阶段预算仍无可用产出：返回 ``skipped / invalid_output``。
    - 非 retryable LLM 调用错误（4xx、空响应等）原样抛出，由上层转 failed。
    - guide_json 不再产出（字段保留兼容，成功时不填充）。
    - ``fetch_summary`` 可由调用方传入（Task 10 用真实抓取台账）；
      缺省时从 ``bodies`` 推导兜底值。
    - ``sleep`` 仅用于测试注入，避免真实等待退避延迟。
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")

    usable = _usable_urls(final_urls, bodies)
    if not usable:
        return _skipped("all_urls_fetch_failed", bodies, fetch_summary)

    summary = fetch_summary or derive_fetch_summary(bodies)
    try:
        markdown = await _markdown_stage(
            combo=combo,
            urls=usable,
            bodies=bodies,
            llm=llm,
            max_attempts=max_attempts,
            sleep=sleep,
        )
    except SkeletonStageBudgetExhausted:
        return _skipped("invalid_output", bodies, summary)

    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown=markdown,
        fetch_summary=summary,
    )


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "SkeletonStageBudgetExhausted",
    "derive_fetch_summary",
    "synthesize_combo",
]
