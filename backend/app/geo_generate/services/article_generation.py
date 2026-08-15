"""文章生成流水线：状态机、事务边界、LLM 调用与统一 transport retry。

LLM 调用必须在数据库短事务之外（async 核心，直接 await，不持有事务）；
预期生成失败收尾后不抛出。认领/commit/最终收尾本身的数据库失败回滚并抛出，
供 Actor 运维日志。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.llm_failure_log import (
    LLMCallContext,
    LLMFailureSource,
    build_llm_failure_sink,
)
from app.core.timezone import now_store
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.services.article_generation_context import (
    ArticleGenerationContextError,
    load_live_article_generation_context,
)
from app.geo_generate.services.article_generation_prompt import GeneratedArticleOutput
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.llm import (
    AsyncGenerateLlm,
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
    _error_summary_for_retry,
    prepare_text_request,
)
from app.geo_generate.services.llm_retry import run_llm_with_transport_retry
from app.geo_generate.services.prompts import (
    ArticleGenerationPrompts,
    build_article_generation_prompts,
)

logger = logging.getLogger(__name__)

ArticleGenerationOutcome = Literal["succeeded", "failed", "skipped"]

# 文章生成无修正重试：统一 transport retry 预算默认取 GEO_GENERATE_LLM_MAX_ATTEMPTS
DEFAULT_MAX_ATTEMPTS = 3


def _resolve_llm_max_attempts(settings: Any | None) -> int:
    """解析统一 transport retry 预算：优先 settings，缺省读全局配置，兜底默认 3。

    与 optimization_reason / skeleton_pipeline 对齐，保证文章生成也受
    ``GEO_GENERATE_LLM_MAX_ATTEMPTS`` 配置控制（SPEC §8.1）。
    """
    cfg = settings if settings is not None else get_settings()
    max_attempts = int(
        getattr(cfg, "GEO_GENERATE_LLM_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS)
    )
    if max_attempts < 1:
        raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")
    return max_attempts


def _sanitize_article_generation_error(exc: Exception) -> str:
    """将异常映射为可写入文章的受控摘要；禁止原样写入 str(exc)。"""
    if isinstance(exc, ArticleGenerationContextError):
        return exc.public_message[:500]
    if isinstance(exc, GenerateLlmNotConfiguredError):
        return "文章生成模型未配置"
    if isinstance(exc, GenerateLlmError) and exc.code == "parse_error":
        return "文章生成结果格式无效"
    if isinstance(exc, GenerateLlmError):
        return "文章生成模型调用失败"
    return "文章生成失败"


def _article_generation_error_stage(exc: Exception) -> str:
    """按异常类型映射 SPEC §5.2 stage。"""
    if isinstance(exc, ArticleGenerationContextError):
        return "context"
    if isinstance(exc, GenerateLlmError):
        return "llm"
    return "pipeline"


def _parse_generated_article(text: str) -> GeneratedArticleOutput:
    """把 LLM 纯文本输出解析为结构化文章结果。

    系统提示要求只输出 title / content_markdown 的 JSON 对象；解析失败映射为
    非 retryable 的 ``GenerateLlmError(code="parse_error")``，与旧
    ``generate_parsed`` 的 schema 校验失败语义一致（文章落「文章生成结果格式无效」）。
    """
    try:
        return GeneratedArticleOutput.model_validate_json(text)
    except (ValidationError, ValueError, TypeError) as exc:
        raise GenerateLlmError(
            "文章生成结果 JSON 解析失败",
            retryable=False,
            code="parse_error",
            detail=_error_summary_for_retry(exc),
        ) from exc


async def _generate_article(
    llm: AsyncGenerateLlm,
    prompts: ArticleGenerationPrompts,
    *,
    article_id: int,
    context: LLMCallContext,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
) -> GeneratedArticleOutput:
    """在统一 transport retry 预算内生成文章（无业务修正重试）。

    retryable 错误指数退避（2/4s）重试；非 retryable 错误立即抛出；
    预算耗尽抛最后一次异常。每次实际请求直接 await 异步 LLM，
    期间不持有任何数据库事务。
    """

    used = 0

    async def operation() -> GeneratedArticleOutput:
        nonlocal used
        used += 1
        text = await llm.generate_text(
            prepare_text_request(
                system_prompt=prompts.system,
                user_prompt=prompts.user,
                temperature=0,
            ),
            failure_context=context,
        )
        try:
            return _parse_generated_article(text)
        except GenerateLlmError as exc:
            if exc.code == "parse_error":
                # LLM 调用成功但输出解析失败：同 call_id 补记失败审计
                await llm.report_business_failure(
                    failure_context=context,
                    error_category="parse",
                    code="schema_validation_failed",
                    message=str(exc),
                    raw_response=text,
                )
            raise

    try:
        return await run_llm_with_transport_retry(
            operation,
            max_attempts=max_attempts,
            sleep=sleep,
        )
    except GenerateLlmError as exc:
        logger.info(
            "[文章生成] LLM 调用失败 article_id=%s used=%s exc_type=%s",
            article_id,
            used,
            type(exc).__name__,
        )
        raise


def _complete_article(
    session_factory: Callable[[], Session],
    article_id: int,
    output: GeneratedArticleOutput,
) -> None:
    db = session_factory()
    try:
        article_repo.complete_generating_article(
            db,
            article_id,
            title=output.title,
            content_markdown=output.content_markdown,
            completed_at=now_store(),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _fail_article(
    session_factory: Callable[[], Session],
    article_id: int,
    error_summary: dict,
) -> None:
    db = session_factory()
    try:
        article_repo.fail_generating_article(
            db,
            article_id,
            error_summary=error_summary,
            completed_at=now_store(),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def _build_default_article_llm(*, context: LLMCallContext) -> AsyncGenerateLlm:
    """默认工厂：携带文章/项目/租户完整上下文与失败审计 sink 构建异步客户端。

    context 由调用链（run_article_generation）在认领后构造，保证 LLM await
    与失败审计使用同一调用上下文。
    """
    return await AsyncGenerateLlm.from_settings(
        failure_context=context,
        failure_sink=build_llm_failure_sink(),
    )


async def run_article_generation(
    *,
    session_factory: Callable[[], Session],
    article_id: int,
    llm_factory: Callable[[], Awaitable[AsyncGenerateLlm]] | None = None,
    settings: Any | None = None,
    max_attempts: int | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ArticleGenerationOutcome:
    """认领 pending → 短会话加载实时上下文 → 事务外 LLM → 条件 completed/failed。

    异步核心：claim / load / complete / fail 各自使用独立短 Session；
    LLM await 期间不持有任何数据库事务。``llm_factory`` 为零参数异步工厂，
    默认或注入实例都由本调用链 ``async with`` 关闭一次。

    ``settings`` 传入时从中读取 ``GEO_GENERATE_LLM_MAX_ATTEMPTS`` 作为
    transport retry 预算；缺省读全局配置（SPEC §8.1）。``max_attempts``
    显式传入时优先于配置，供测试直接控制预算；``sleep`` 供测试注入退避
    recorder，生产保持 asyncio.sleep。
    返回值供 Actor 区分：业务失败已收尾为 failed；未认领为 skipped；成功为 succeeded。
    """
    if max_attempts is None:
        max_attempts = _resolve_llm_max_attempts(settings)
    if max_attempts < 1:
        raise ValueError(f"max_attempts 必须 >= 1，收到 {max_attempts}")
    logger.info("[文章生成] 开始执行 article_id=%s", article_id)
    db = session_factory()
    try:
        claimed = article_repo.claim_pending_article(
            db, article_id, started_at=now_store()
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    if claimed is None:
        logger.info("[文章生成] 认领跳过 article_id=%s", article_id)
        return "skipped"

    logger.info(
        "[文章生成] 认领成功 article_id=%s project_id=%s",
        article_id,
        claimed.project_id,
    )

    try:
        db = session_factory()
        try:
            context = load_live_article_generation_context(
                db, article_id=article_id
            )
        finally:
            db.close()

        logger.info("[文章生成] 上下文已加载 article_id=%s", article_id)
        prompts = build_article_generation_prompts(context)
        llm_context = LLMCallContext.new(
            source=LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION,
            operation="generate_article",
            biz_type="article",
            biz_id=str(article_id),
            project_id=int(claimed.project_id),
            tenant_id=claimed.tenant_id,
        )
        llm = (
            await llm_factory()
            if llm_factory is not None
            else await _build_default_article_llm(context=llm_context)
        )
        # 默认或注入实例都由本调用链关闭一次；异常路径同样经 __aexit__ 关闭
        async with llm:
            output = await _generate_article(
                llm,
                prompts,
                article_id=article_id,
                context=llm_context,
                max_attempts=max_attempts,
                sleep=sleep,
            )
    except Exception as exc:
        stage = _article_generation_error_stage(exc)
        logger.error(
            "[文章生成] 终态 failed article_id=%s stage=%s exc_type=%s",
            article_id,
            stage,
            type(exc).__name__,
        )
        _fail_article(
            session_factory,
            article_id,
            build_error_summary(
                message=_sanitize_article_generation_error(exc),
                stage=stage,
                exc=exc,
            ),
        )
        return "failed"

    _complete_article(session_factory, article_id, output)
    logger.info("[文章生成] 终态 succeeded article_id=%s", article_id)
    return "succeeded"
