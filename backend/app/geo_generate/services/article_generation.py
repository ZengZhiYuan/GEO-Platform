"""文章生成流水线：状态机、事务边界、LLM 调用与统一 transport retry。

LLM 调用必须在数据库短事务之外；预期生成失败收尾后不抛出。
认领/commit/最终收尾本身的数据库失败回滚并抛出，供 Actor 运维日志。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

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
    GenerateLlm,
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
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


def _generate_article(
    llm: GenerateLlm,
    prompts: ArticleGenerationPrompts,
    *,
    article_id: int,
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
) -> GeneratedArticleOutput:
    """在统一 transport retry 预算内生成文章（无业务修正重试）。

    retryable 错误指数退避（2/4s）重试；非 retryable 错误立即抛出；
    预算耗尽抛最后一次异常。调用点为同步上下文，用 asyncio.run 桥接。
    """

    used = 0

    def operation() -> GeneratedArticleOutput:
        nonlocal used
        used += 1
        return llm.generate_parsed(
            system_prompt=prompts.system,
            user_prompt=prompts.user,
            response_format=GeneratedArticleOutput,
            temperature=0,
        )

    try:
        return asyncio.run(
            run_llm_with_transport_retry(
                operation,
                max_attempts=max_attempts,
                sleep=sleep,
            )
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


def _build_default_article_llm(*, article_id: int, project_id: int, tenant_id: int | None) -> GenerateLlm:
    """默认工厂：携带文章上下文与失败审计 sink，避免无参 from_settings TypeError。"""
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION,
        operation="generate_article",
        biz_type="article",
        biz_id=str(article_id),
        project_id=project_id,
        tenant_id=tenant_id,
    )
    return GenerateLlm.from_settings(
        failure_context=context,
        failure_sink=build_llm_failure_sink(),
    )


def run_article_generation(
    *,
    session_factory: Callable[[], Session],
    article_id: int,
    llm_factory: Callable[[], GenerateLlm] | None = None,
    settings: Any | None = None,
    max_attempts: int | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ArticleGenerationOutcome:
    """认领 pending → 短会话加载实时上下文 → 事务外 LLM → 条件 completed/failed。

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
        llm = (
            llm_factory()
            if llm_factory is not None
            else _build_default_article_llm(
                article_id=article_id,
                project_id=int(claimed.project_id),
                tenant_id=claimed.tenant_id,
            )
        )
        output = _generate_article(
            llm,
            prompts,
            article_id=article_id,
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
