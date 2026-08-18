"""骨架组合两阶段无工具 LLM 合成（SPEC §8）。

JSON 阶段用 ``GenerateLlm.generate_parsed``（JSON object 模式 + 服务端
Pydantic 校验），parse / schema 失败走带错误原因的修正重试；Markdown
阶段直接用 ``generate_text`` 取纯文本，不解析、不扫描内容。

两阶段都通过 ``run_llm_with_transport_retry`` 执行 transport retry，
且 transport retry 与结构修正 / 空文本重试共享本阶段实际请求预算
（SPEC §8.2 / §8.4：单阶段默认最多 3 次，两阶段最坏共 6 次）。

本模块无任何抓取 / 工具调用逻辑，两阶段输入均由调用方提供。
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
from app.geo_generate.article_types import TYPE_PRIOR_ROLES
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.skeleton.prompts import (
    build_skeleton_synthesize_json_correction_prompt,
    build_skeleton_synthesize_json_system_prompt,
    build_skeleton_synthesize_json_user_prompt,
    build_skeleton_synthesize_markdown_system_prompt,
    build_skeleton_synthesize_markdown_user_prompt,
)
from app.geo_generate.services.skeleton.guide_schema import (
    GuideJson,
    dump_guide_json,
)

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
    """Markdown 阶段可预算重试的「无可用文本」错误。"""
    return exc.code == "empty_content"


def _json_system_prompt(combo: ComboInput) -> str:
    prior_roles = TYPE_PRIOR_ROLES.get(combo.article_type.code, ())
    return build_skeleton_synthesize_json_system_prompt(
        site_name=combo.site_name,
        domain=combo.normalized_domain,
        article_type_name=combo.article_type.name,
        prior_roles=prior_roles,
    )


async def _json_stage(
    *,
    combo: ComboInput,
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    llm: GenerateLlm,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
) -> GuideJson:
    """JSON 阶段：JSON object 模式产出 guide_json，结构失败带摘要修正。"""
    system_prompt = _json_system_prompt(combo)
    base_user_prompt = build_skeleton_synthesize_json_user_prompt(
        combo=combo, urls=urls, bodies=bodies
    )
    error_summary: str | None = None
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            raise SkeletonStageBudgetExhausted(
                "guide_json 结构校验超预算",
                summary=error_summary,
            )
        user_prompt = base_user_prompt
        if error_summary is not None:
            user_prompt = (
                base_user_prompt
                + "\n\n"
                + build_skeleton_synthesize_json_correction_prompt(error_summary)
            )

        def operation() -> GuideJson:
            nonlocal used
            used += 1
            return llm.generate_parsed(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_format=GuideJson,
                temperature=0,
            )

        try:
            return await run_llm_with_transport_retry(
                operation,
                max_attempts=budget,
                sleep=sleep,
            )
        except GenerateLlmError as exc:
            # parse/schema 结构失败：消耗本轮请求后按剩余预算修正重试；
            # 其余错误（missing/empty、4xx 等）原样抛出，转 failed。
            if exc.code == "parse_error" and exc.detail is not None:
                error_summary = exc.detail
                continue
            raise


async def _markdown_stage(
    *,
    combo: ComboInput,
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    guide_json: GuideJson,
    llm: GenerateLlm,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
) -> str:
    """Markdown 阶段：直接取纯文本；空文本按剩余预算重试，不扫描内容。"""
    system_prompt = build_skeleton_synthesize_markdown_system_prompt()
    user_prompt = build_skeleton_synthesize_markdown_user_prompt(
        combo=combo,
        urls=urls,
        bodies=bodies,
        guide_json=guide_json,
    )
    used = 0
    while True:
        budget = max_attempts - used
        if budget <= 0:
            raise SkeletonStageBudgetExhausted("guide_markdown 空文本超预算")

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
    """两阶段无工具合成：JSON（guide_json）→ Markdown（写作指导）。

    - ``final_urls`` 为空或全部无正文：不调 LLM，返回
      ``skipped / all_urls_fetch_failed``。
    - JSON / Markdown 阶段超过本阶段预算仍无可用产出：返回
      ``skipped / invalid_output``。
    - 非 retryable LLM 调用错误（4xx、空响应等）原样抛出，由上层转 failed。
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
        guide = await _json_stage(
            combo=combo,
            urls=usable,
            bodies=bodies,
            llm=llm,
            max_attempts=max_attempts,
            sleep=sleep,
        )
    except SkeletonStageBudgetExhausted:
        # JSON 预算耗尽 → skipped/invalid_output；exc.summary（最后一次结构错误
        # 摘要）为 Task 10 诊断预留，届时随错误摘要落库，本任务不消费。
        return _skipped("invalid_output", bodies, summary)

    try:
        markdown = await _markdown_stage(
            combo=combo,
            urls=usable,
            bodies=bodies,
            guide_json=guide,
            llm=llm,
            max_attempts=max_attempts,
            sleep=sleep,
        )
    except SkeletonStageBudgetExhausted:
        # Markdown 预算耗尽 → skipped/invalid_output（Task 10 诊断预留同 JSON 阶段）
        return _skipped("invalid_output", bodies, summary)

    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown=markdown,
        fetch_summary=summary,
        guide_json=dump_guide_json(guide),
    )


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "SkeletonStageBudgetExhausted",
    "derive_fetch_summary",
    "synthesize_combo",
]
