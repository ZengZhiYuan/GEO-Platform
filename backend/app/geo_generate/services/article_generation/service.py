"""文章生成流水线：状态机、事务边界、agentic RAG 与外层失败审计。

LLM 与 RAG 调用必须在数据库短事务之外；预期生成失败收尾后不抛出。
认领/commit/最终收尾本身的数据库失败回滚并抛出，供 Actor 运维日志。
生成路径为 LangGraph agent（Task 4 ``run_article_agent``），素材/竞品由 agent
按需检索外部知识库，不再物化正文内联（D11）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from langchain_core.language_models import BaseChatModel
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.llm_failure_log import (
    LLMCallContext,
    LLMCallFailureRecord,
    LLMFailureSource,
    build_llm_failure_sink,
)
from app.core.timezone import now_store
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.services.article_generation.agent import (
    build_article_chat_model,
    run_article_agent,
)
from app.geo_generate.services.article_generation.agent_trace import (
    ArticleAgentTrace,
    write_agent_trace_file,
)
from app.geo_generate.services.article_generation.context import (
    ArticleGenerationContextError,
    load_live_article_generation_context,
)
from app.geo_generate.services.article_generation.prompt import (
    GeneratedArticleOutput,
    build_article_generation_prompts,
)
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.knowledge.client import (
    HttpKnowledgeBaseClient,
    KnowledgeBaseClient,
    KnowledgeBaseError,
    KnowledgeBaseNotConfiguredError,
)
from app.geo_generate.services.llm import (
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
    _wrap_sdk_exception,
)

logger = logging.getLogger(__name__)

ArticleGenerationOutcome = Literal["succeeded", "failed", "skipped"]


def _sanitize_article_generation_error(exc: BaseException) -> str:
    """将异常映射为可写入文章的受控摘要；禁止原样写入 str(exc)。"""
    if type(exc).__name__ == "TimeLimitExceeded":
        # dramatiq 墙钟超时（BaseException 子类），受控摘要不泄漏检索/Prompt 内容
        return "文章生成超时"
    if isinstance(exc, ArticleGenerationContextError):
        return exc.public_message[:500]
    if isinstance(exc, GenerateLlmNotConfiguredError):
        return "文章生成模型未配置"
    if isinstance(exc, KnowledgeBaseNotConfiguredError):
        return "文章生成知识库未配置"
    if isinstance(exc, GenerateLlmError) and exc.code == "parse_error":
        return "文章生成结果格式无效"
    if isinstance(exc, GenerateLlmError) and exc.code == "budget_exceeded":
        return "文章生成超出步数预算"
    if isinstance(exc, GenerateLlmError):
        return "文章生成模型调用失败"
    return "文章生成失败"


def _article_generation_error_stage(exc: Exception) -> str:
    """按异常类型映射 SPEC §5.2 stage。"""
    if isinstance(exc, ArticleGenerationContextError):
        return "context"
    if isinstance(exc, (GenerateLlmError, KnowledgeBaseNotConfiguredError)):
        return "llm"
    return "pipeline"


def _resolve_generation_exception(
    exc: Exception,
) -> tuple[Exception, GenerateLlmError | None]:
    """归一化生成段异常：(错误摘要用异常, 失败审计用 LLM 错误)。

    - ``GenerateLlmError``：原样用于摘要并写审计（parse / budget / 包装后的 SDK 错误）；
    - 上下文与知识库配置问题：原样用于摘要，不写 LLM 失败审计；
    - 其余 OpenAI SDK 异常：``_wrap_sdk_exception`` 包装后同时用于摘要与审计；
    - 非 SDK 的普通异常：摘要保留原异常（``exc_type`` 归因准确），不写审计。
    """
    if isinstance(exc, GenerateLlmError):
        return exc, exc
    if isinstance(exc, (ArticleGenerationContextError, KnowledgeBaseError)):
        return exc, None
    wrapped = _wrap_sdk_exception(exc)
    if wrapped.code != "llm_error":
        return wrapped, wrapped
    return exc, None


def _write_generation_failure_audit(
    *,
    llm_error: GenerateLlmError,
    article_id: int,
    project_id: int,
    tenant_id: int | None,
    started_at: datetime | None,
    finished_at: datetime | None,
) -> None:
    """agent 外层失败写共享 LLM 失败审计；字段与 ``GenerateLlm._emit`` 同构。"""
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION,
        operation="generate_article_agent",
        biz_type="article",
        biz_id=str(article_id),
        project_id=project_id,
        tenant_id=tenant_id,
    )
    sink = build_llm_failure_sink()
    if sink is None:
        return
    try:
        sink(
            LLMCallFailureRecord.from_context(
                context,
                failure_stage="invoke",
                error_category=llm_error.category,
                error_code=llm_error.code,
                error_message=str(llm_error),
                attempts=1,
                started_at=started_at,
                finished_at=finished_at,
            )
        )
    except Exception:  # noqa: BLE001 — 审计写入失败不影响业务
        logger.warning(
            "[文章生成] 失败审计写入失败 article_id=%s exc_type=%s",
            article_id,
            type(llm_error).__name__,
            exc_info=True,
        )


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


def _build_default_article_model() -> BaseChatModel:
    """默认模型工厂：Task 1 ``build_article_chat_model``（无 GenerateLlm 包装）。"""
    return build_article_chat_model()


def _build_agent_trace(
    *, article_id: int, project_id: int, started_at: datetime
) -> ArticleAgentTrace | None:
    """按配置创建运行轨迹记录器；未启用时返回 None。"""
    if not get_settings().GEO_GENERATE_AGENT_TRACE_ENABLED:
        return None
    return ArticleAgentTrace(
        article_id=article_id, project_id=project_id, started_at=started_at
    )


def _flush_agent_trace(
    trace: ArticleAgentTrace | None, *, article_id: int
) -> None:
    """把轨迹落盘；trace 为 None 或写盘失败均不影响业务。"""
    if trace is None:
        return
    write_agent_trace_file(
        trace_dir=get_settings().GEO_GENERATE_AGENT_TRACE_DIR,
        article_id=article_id,
        trace=trace,
        timestamp=now_store(),
    )


def run_article_generation(
    *,
    session_factory: Callable[[], Session],
    article_id: int,
    model_factory: Callable[[], BaseChatModel] | None = None,
    kb_client_factory: Callable[[], KnowledgeBaseClient] | None = None,
) -> ArticleGenerationOutcome:
    """认领 pending → 短会话加载实时上下文 → 事务外 agentic RAG → 条件收尾。

    模型与 KB 客户端默认经 Task 1 工厂 / ``HttpKnowledgeBaseClient.from_settings()``
    构建，KB 客户端在生成结束 ``finally close()``（不缓存、不跨文章复用）。
    返回值供 Actor 区分：业务失败已收尾为 failed；未认领为 skipped；成功为 succeeded。
    """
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

    started_at: datetime | None = None
    trace: ArticleAgentTrace | None = None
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
        started_at = now_store()
        trace = _build_agent_trace(
            article_id=article_id,
            project_id=int(claimed.project_id),
            started_at=started_at,
        )
        model = (
            model_factory()
            if model_factory is not None
            else _build_default_article_model()
        )
        kb_client = (
            kb_client_factory()
            if kb_client_factory is not None
            else HttpKnowledgeBaseClient.from_settings()
        )
        try:
            max_steps = int(get_settings().GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS)
            output = run_article_agent(
                chat_model=model,
                kb_client=kb_client,
                context=context,
                prompts=prompts,
                max_steps=max_steps,
                trace=trace,
            )
        finally:
            close = getattr(kb_client, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # noqa: BLE001 — close 失败不影响生成结果
                    logger.warning(
                        "[文章生成] KB 客户端 close 失败 article_id=%s",
                        article_id,
                        exc_info=True,
                    )
    except Exception as exc:
        finished_at = now_store()
        summary_exc, audit_error = _resolve_generation_exception(exc)
        if audit_error is not None:
            _write_generation_failure_audit(
                llm_error=audit_error,
                article_id=article_id,
                project_id=int(claimed.project_id),
                tenant_id=claimed.tenant_id,
                started_at=started_at,
                finished_at=finished_at,
            )
        stage = _article_generation_error_stage(summary_exc)
        logger.error(
            "[文章生成] 终态 failed article_id=%s stage=%s exc_type=%s",
            article_id,
            stage,
            type(summary_exc).__name__,
        )
        _fail_article(
            session_factory,
            article_id,
            build_error_summary(
                message=_sanitize_article_generation_error(summary_exc),
                stage=stage,
                exc=summary_exc,
            ),
        )
        if trace is not None:
            trace.set_error(_sanitize_article_generation_error(summary_exc))
            _flush_agent_trace(trace, article_id=article_id)
        return "failed"
    except BaseException as exc:  # noqa: BLE001 — 仅收尾 dramatiq TimeLimitExceeded
        # dramatiq 2.2.0 的 TimeLimitExceeded 继承 BaseException（非 Exception），
        # 普通路径兜不住会卡在 generating；此处只对超时做受控收尾，
        # KeyboardInterrupt / SystemExit 等其他 BaseException 一律原样抛出。
        if type(exc).__name__ != "TimeLimitExceeded":
            raise
        logger.error(
            "[文章生成] 终态 failed article_id=%s stage=pipeline exc_type=TimeLimitExceeded",
            article_id,
        )
        _fail_article(
            session_factory,
            article_id,
            build_error_summary(
                message=_sanitize_article_generation_error(exc),
                stage="pipeline",
                exc=exc,
            ),
        )
        if trace is not None:
            trace.set_error(_sanitize_article_generation_error(exc))
            _flush_agent_trace(trace, article_id=article_id)
        return "failed"

    _complete_article(session_factory, article_id, output)
    try:
        from app.geo_generate.services.report_projection import (
            publish_article_projection,
        )

        publish_article_projection(session_factory, article_id)
    except Exception:  # noqa: BLE001 — 投影失败不影响已成功的文章生成
        logger.exception(
            "[文章生成] 报告投影发布异常 article_id=%s", article_id
        )
    if trace is not None:
        trace.set_final_output(output.title, output.content_markdown)
        _flush_agent_trace(trace, article_id=article_id)
    logger.info("[文章生成] 终态 succeeded article_id=%s", article_id)
    return "succeeded"
