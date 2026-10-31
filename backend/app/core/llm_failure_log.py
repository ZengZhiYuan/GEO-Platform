"""全域共享的 LLM 失败审计组件（geo_monitoring 与 geo_generate 共用）。

业务代码不直接操作 ORM：先构造 LLMCallContext，再经 DbLLMFailureSink 落库。
所有正文先脱敏后截断；日志写入失败只记 warning，不向调用方抛出。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.timezone import now_store
from app.geo_monitoring.adapters.errors import sanitize_message
from app.models.llm_call_log import LLMCallLog

logger = logging.getLogger(__name__)


class LLMFailureSource(StrEnum):
    """已登记的 LLM 调用来源；禁止业务代码传入任意字符串。"""

    GEO_MONITORING_ANALYSIS = "geo_monitoring.analysis"
    GEO_MONITORING_WORK_SOURCE_CLASSIFY = "geo_monitoring.work_source_classify"
    GEO_MONITORING_AI_GENERATION = "geo_monitoring.ai_generation"
    GEO_MONITORING_EVALUATION_TAGS = "geo_monitoring.evaluation_tags"
    GEO_MONITORING_REPORT = "geo_monitoring.report"
    GEO_GENERATE_COMPETITOR_ALIAS = "geo_generate.competitor_alias"
    GEO_GENERATE_KNOWLEDGE_SUMMARY = "geo_generate.knowledge_summary"
    GEO_GENERATE_MATERIAL_DELETE_REBUILD = "geo_generate.material_delete_rebuild"
    GEO_GENERATE_ARTICLE_GENERATION = "geo_generate.article_generation"
    GEO_GENERATE_OPTIMIZATION_REASON = "geo_generate.optimization_reason"
    GEO_GENERATE_SKELETON_CLASSIFY = "geo_generate.skeleton_classify"
    GEO_GENERATE_SKELETON_SYNTHESIZE = "geo_generate.skeleton_synthesize"
    GEO_GENERATE_SKELETON_RUN_ANALYSIS = "geo_generate.skeleton_run_analysis"


@dataclass(frozen=True)
class LLMCallContext:
    """一次逻辑 LLM 调用的来源与业务上下文。"""

    call_id: str
    request_id: str
    source: LLMFailureSource
    operation: str
    biz_type: str | None = None
    biz_id: str | None = None
    project_id: int | None = None
    run_id: int | None = None
    tenant_id: int | None = None
    platform_code: str | None = None

    @classmethod
    def new(
        cls,
        *,
        source: LLMFailureSource,
        operation: str,
        request_id: str | None = None,
        biz_type: str | None = None,
        biz_id: str | None = None,
        project_id: int | None = None,
        run_id: int | None = None,
        tenant_id: int | None = None,
        platform_code: str | None = None,
    ) -> "LLMCallContext":
        """生成 UUID call_id 作为日志幂等键；未提供 request_id 时复用 call_id。"""
        call_id = str(uuid4())
        return cls(
            call_id=call_id,
            request_id=request_id or call_id,
            source=source,
            operation=operation,
            biz_type=biz_type,
            biz_id=biz_id,
            project_id=project_id,
            run_id=run_id,
            tenant_id=tenant_id,
            platform_code=platform_code,
        )


@dataclass(frozen=True)
class LLMCallFailureRecord:
    """一次最终失败的完整记录，由客户端在失败出口构造。"""

    call_id: str
    request_id: str
    source: str
    operation: str
    failure_stage: str
    error_category: str
    attempts: int
    repair_attempted: bool
    biz_type: str | None = None
    biz_id: str | None = None
    project_id: int | None = None
    run_id: int | None = None
    tenant_id: int | None = None
    platform_code: str | None = None
    provider: str | None = None
    model: str | None = None
    template_key: str | None = None
    prompt_version: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    rendered_prompt: str | None = None
    raw_response: str | None = None
    initial_parse_error: str | None = None
    repair_raw_response: str | None = None
    repair_parse_error: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @classmethod
    def from_context(
        cls,
        context: LLMCallContext,
        *,
        failure_stage: str,
        error_category: str,
        error_code: str | None = None,
        error_message: str | None = None,
        rendered_prompt: str | None = None,
        raw_response: str | None = None,
        initial_parse_error: str | None = None,
        repair_raw_response: str | None = None,
        repair_parse_error: str | None = None,
        attempts: int = 0,
        repair_attempted: bool = False,
        provider: str | None = None,
        model: str | None = None,
        template_key: str | None = None,
        prompt_version: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> "LLMCallFailureRecord":
        return cls(
            call_id=context.call_id,
            request_id=context.request_id,
            source=context.source.value,
            operation=context.operation,
            biz_type=context.biz_type,
            biz_id=context.biz_id,
            project_id=context.project_id,
            run_id=context.run_id,
            tenant_id=context.tenant_id,
            platform_code=context.platform_code,
            provider=provider,
            model=model,
            template_key=template_key,
            prompt_version=prompt_version,
            failure_stage=failure_stage,
            error_category=error_category,
            error_code=error_code,
            error_message=error_message,
            rendered_prompt=rendered_prompt,
            raw_response=raw_response,
            initial_parse_error=initial_parse_error,
            repair_raw_response=repair_raw_response,
            repair_parse_error=repair_parse_error,
            attempts=attempts,
            repair_attempted=repair_attempted,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            started_at=started_at,
            finished_at=finished_at,
        )


def _default_secrets(settings: Settings) -> tuple[str, ...]:
    """兜底脱敏的全局敏感值；客户端级别的密钥脱敏在调用方完成。"""
    return (
        settings.AGENT_LLM_API_KEY,
        settings.GEO_GENERATE_LLM_API_KEY,
        settings.DATABASE_URL,
    )


def _sanitize_then_truncate(
    value: str | None, *, secrets: Iterable[str], max_chars: int
) -> str | None:
    """先整体脱敏再截断：截断边界落在密钥内部时也不会残留明文片段。"""
    if value is None:
        return None
    sanitized = sanitize_message(value, secrets)
    if max_chars > 0 and len(sanitized) > max_chars:
        return sanitized[:max_chars]
    return sanitized


class DbLLMFailureSink:
    """把 LLM 失败记录写入 geo_llm_call_log（独立短会话、按 call_id 幂等、失败不抛）。"""

    def __init__(
        self,
        session_factory: Callable[[], Session] | None = None,
        *,
        max_chars: int | None = None,
        secrets: Iterable[str] | None = None,
    ) -> None:
        from app.core.config import get_settings

        cfg = get_settings()
        self._session_factory = session_factory or SessionLocal
        self._max_chars = (
            max_chars if max_chars is not None else cfg.LLM_FAILURE_LOG_MAX_CHARS
        )
        self._secrets = (
            tuple(secrets) if secrets is not None else _default_secrets(cfg)
        )

    def _to_values(self, record: LLMCallFailureRecord) -> dict[str, Any]:
        return {
            "call_id": record.call_id,
            "request_id": record.request_id,
            "source": record.source,
            "operation": record.operation,
            "biz_type": record.biz_type,
            "biz_id": record.biz_id,
            "project_id": record.project_id,
            "run_id": record.run_id,
            "tenant_id": record.tenant_id,
            "platform_code": record.platform_code,
            "provider": record.provider,
            "model": record.model,
            "template_key": record.template_key,
            "prompt_version": record.prompt_version,
            "failure_stage": record.failure_stage,
            "error_category": record.error_category,
            "error_code": record.error_code,
            "error_message": _sanitize_then_truncate(
                record.error_message, secrets=self._secrets, max_chars=self._max_chars
            ),
            "rendered_prompt": _sanitize_then_truncate(
                record.rendered_prompt, secrets=self._secrets, max_chars=self._max_chars
            ),
            "raw_response": _sanitize_then_truncate(
                record.raw_response, secrets=self._secrets, max_chars=self._max_chars
            ),
            "initial_parse_error": _sanitize_then_truncate(
                record.initial_parse_error,
                secrets=self._secrets,
                max_chars=self._max_chars,
            ),
            "repair_raw_response": _sanitize_then_truncate(
                record.repair_raw_response,
                secrets=self._secrets,
                max_chars=self._max_chars,
            ),
            "repair_parse_error": _sanitize_then_truncate(
                record.repair_parse_error,
                secrets=self._secrets,
                max_chars=self._max_chars,
            ),
            "repair_attempted": record.repair_attempted,
            "attempts": record.attempts,
            "prompt_tokens": record.prompt_tokens,
            "completion_tokens": record.completion_tokens,
            "started_at": record.started_at,
            "finished_at": record.finished_at,
        }

    def __call__(self, record: LLMCallFailureRecord) -> None:
        try:
            db = self._session_factory()
            try:
                values = self._to_values(record)
                existing = db.execute(
                    select(LLMCallLog).where(
                        LLMCallLog.call_id == record.call_id,
                        LLMCallLog.is_deleted.is_(False),
                    )
                ).scalar_one_or_none()
                if existing is None:
                    db.add(LLMCallLog(**values))
                else:
                    for key, value in values.items():
                        setattr(existing, key, value)
                db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            logger.warning(
                "llm failure log write failed call_id=%s source=%s operation=%s",
                record.call_id,
                record.source,
                record.operation,
                exc_info=True,
            )


def build_llm_failure_sink(
    settings: Settings | None = None,
) -> Callable[[LLMCallFailureRecord], None] | None:
    """按开关构造失败 sink；关闭时返回 None（不改变业务异常与降级语义）。"""
    if settings is None:
        from app.core.config import get_settings

        cfg = get_settings()
    else:
        cfg = settings
    if not cfg.LLM_FAILURE_LOG_ENABLED:
        return None
    return DbLLMFailureSink(
        max_chars=cfg.LLM_FAILURE_LOG_MAX_CHARS,
        secrets=_default_secrets(cfg),
    )


def purge_expired_llm_failure_logs(
    db: Session,
    *,
    retention_days: int,
    now: datetime | None = None,
    batch_size: int = 500,
) -> int:
    """物理删除过期日志行（finished_at 为空回退 created_at），返回删除总数。

    保留期为 0 时禁用清理（Task 10：Handler 按同一配置跳过投递）。每批
    select id → delete → commit，单批失败由调用方捕获并只记 warning，
    后续周期继续执行。Task 10 起由 ``run_llm_failure_log_purge``
    （maintenance 队列 Actor）调用，不再在 Scheduler 线程执行。
    """
    if retention_days <= 0:
        return 0
    cutoff = (now or now_store()) - timedelta(days=retention_days)
    total = 0
    while True:
        ids = list(
            db.execute(
                select(LLMCallLog.id)
                .where(
                    func.coalesce(LLMCallLog.finished_at, LLMCallLog.created_at)
                    < cutoff
                )
                .limit(batch_size)
            ).scalars()
        )
        if not ids:
            break
        db.execute(delete(LLMCallLog).where(LLMCallLog.id.in_(ids)))
        db.commit()
        total += len(ids)
    return total
