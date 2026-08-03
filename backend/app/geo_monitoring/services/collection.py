"""采集队列编排与 QueryTask 执行服务。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, object_session

from app.core.config import Settings, settings as default_settings
from app.core.database import SessionLocal
from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import as_utc, now_store
from app.geo_monitoring.adapters.base import PlatformAnswer, PlatformQuery
from app.geo_monitoring.adapters.errors import (
    AdapterError,
    ErrorCategory,
    NoAvailableCredentialError,
    is_retryable,
)
from app.geo_monitoring.adapters.key_pool import (
    ApiKeyCredential,
    CredentialKeyPool,
    YuanbaoCredential,
)
from app.geo_monitoring.adapters.registry import (
    AdapterRegistry,
    _aidso_configured,
    _configured,
    _molizhishu_configured,
    build_adapter_registry,
)
from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    AnswerProviderBrandRanking,
    AnswerReasoning,
    Brand,
    BrandAlias,
    MonitorRun,
    Prompt,
    ProviderBatch,
    QueryTask,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CollectionAttempt,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.repositories import answers as answer_repo
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.repositories import provider_batches as batch_repo
from app.geo_monitoring.analysis.provider_rankings import (
    NORMALIZATION_VERSION,
    ProviderRankingPayload,
    merge_provider_rankings,
    normalize_provider_brand_name,
)
from app.geo_monitoring.services.brand_matcher import (
    build_provider_brand_context,
    match_brands_in_text,
    merge_brand_context_with_provider,
    normalize_answer_text,
)
from app.geo_monitoring.services.platforms import (
    AIDSO_PLATFORM_MAPPINGS,
    MOLIZHISHU_PLATFORM_MAPPINGS,
    serialize_molizhishu_platform_mapping,
)

logger = logging.getLogger(__name__)

TERMINAL_TASK_STATUSES = frozenset({"success", "failed", "cancelled"})
CLAIMABLE_TASK_STATUSES = frozenset({"pending", "queued", "running"})
_KEY_POOL_REDIS_UNSET = object()
_OFFICIAL_API_KEY_PLATFORM_PREFIXES: tuple[tuple[str, str], ...] = (
    ("doubao", "DOUBAO"),
    ("qwen", "QWEN"),
    ("deepseek", "DEEPSEEK"),
    ("kimi", "KIMI"),
)


@dataclass(frozen=True)
class TaskSnapshot:
    task_id: int
    run_id: int
    prompt_id: int
    platform_code: str
    idempotency_key: str
    prompt_text: str
    model_name: str
    project_id: int
    collection_source: str
    provider_mode: str | None
    provider_screenshot: int
    region_code: str | None
    aidso_thinking_enabled: bool
    request_json: dict[str, Any] | None
    reclaim: bool
    provider_callback_url: str | None = None
    # 预构造的模力指数提交上下文字段（monitorKeywords/monitorKeywordAliases/competitors）；
    # 非模力指数或无上下文时为 None。
    molizhishu_submit_context: dict[str, Any] | None = None


@dataclass(frozen=True)
class QueryTaskExecutionResult:
    should_retry: bool = False
    retry_delay_seconds: int | None = None


@dataclass(frozen=True)
class ProviderBatchExecutionResult:
    should_retry: bool = False
    retry_delay_seconds: int | None = None


@dataclass(frozen=True)
class ResolvedProviderTarget:
    """Provider 回调/轮询解析后的目标：Observation 或 legacy QueryTask 互斥。"""

    provider_task_id: str
    provider_subtask_id: str
    provider_mode: str | None = None
    observation_id: int | None = None
    attempt_id: int | None = None
    query_task_id: int | None = None


@dataclass(frozen=True)
class ObservationSnapshot:
    observation_id: int
    run_id: int
    prompt_id: int
    platform_code: str
    prompt_text: str
    model_name: str
    project_id: int
    collection_source: str
    provider_mode: str | None
    provider_screenshot: int | None
    region_code: str | None
    fact_schema_version: int
    request_id: str
    reclaim: bool
    attempt_id: int | None = None
    attempt_no: int | None = None


@dataclass(frozen=True)
class ObservationExecutionResult:
    outcome: str  # success | failed | ignored


@dataclass(frozen=True)
class CollectionError:
    category: ErrorCategory
    message: str
    status_code: int | None = None

    @property
    def error_code(self) -> str:
        return self.category.value


TERMINAL_OBSERVATION_STATUSES = frozenset({"success", "failed", "cancelled"})
EMPTY_ANSWER_INVALID_REASON = "empty_answer"
SCHEMA_VERSION_MISMATCH_REASON = "fact_schema_version_mismatch"


TERMINAL_BATCH_STATUSES = frozenset(
    {"completed", "partial_completed", "failed", "cancelled"}
)


@dataclass(frozen=True)
class MolizhishuCallbackResult:
    outcome: str
    task_id: int | None = None
    message: str | None = None


@dataclass
class CollectionRuntime:
    session_factory: Callable[[], Session]
    settings: Settings
    adapter_registry: AdapterRegistry
    key_pool: CredentialKeyPool
    stale_running_seconds: int | None = None

    # 判定 running 任务是否超时的 stale 阈值
    @property
    def running_stale_after(self) -> timedelta:
        seconds = self.stale_running_seconds
        if seconds is None:
            seconds = self.settings.COLLECTION_REQUEST_TIMEOUT_SECONDS * 2
        return timedelta(seconds=seconds)


_runtime: CollectionRuntime | None = None


# 注入全局采集运行时依赖（测试或自定义配置时使用）
def configure_runtime(runtime: CollectionRuntime) -> None:
    global _runtime
    _runtime = runtime


# 清除全局采集运行时（测试 teardown 使用）
def reset_runtime() -> None:
    global _runtime
    _runtime = None


# 获取全局采集运行时，未配置则构建默认实例
def get_runtime() -> CollectionRuntime:
    global _runtime
    if _runtime is None:
        _runtime = build_default_runtime()
    return _runtime


# 组装默认采集运行时（会话工厂、适配器注册表、密钥池）
def build_default_runtime(
    *,
    session_factory: Callable[[], Session] | None = None,
    runtime_settings: Settings | None = None,
    adapter_registry: AdapterRegistry | None = None,
    key_pool: CredentialKeyPool | None = None,
) -> CollectionRuntime:
    from app.core.config import get_settings

    runtime_settings = runtime_settings or get_settings()
    resolved_session_factory = session_factory or SessionLocal
    molizhishu_mappings = _load_runtime_molizhishu_mappings(resolved_session_factory)
    registry = adapter_registry or build_adapter_registry(
        runtime_settings,
        molizhishu_mappings=molizhishu_mappings,
    )
    pool = key_pool or build_credential_key_pool(
        runtime_settings,
        molizhishu_platform_codes=list(molizhishu_mappings),
    )
    return CollectionRuntime(
        session_factory=resolved_session_factory,
        settings=runtime_settings,
        adapter_registry=registry,
        key_pool=pool,
    )


def _load_runtime_molizhishu_mappings(
    session_factory: Callable[[], Session],
) -> dict:
    from app.geo_monitoring.services.platforms import (
        MOLIZHISHU_PLATFORM_MAPPINGS,
        load_molizhishu_platform_mappings,
    )

    try:
        with session_factory() as db:
            return load_molizhishu_platform_mappings(db, enabled=True)
    except SQLAlchemyError as exc:
        logger.warning("load molizhishu platform mappings from db failed: %s", exc)
        return dict(MOLIZHISHU_PLATFORM_MAPPINGS)


def platform_runtime_diagnostics(db: Session) -> dict[str, Any]:
    """采集运行时各平台 DB / adapter / 凭证脱敏诊断（供 /ready 与脚本复用）。"""
    from app.geo_monitoring.adapters.registry import (
        build_platform_runtime_diagnostics,
        count_registered_molizhishu_adapters,
    )

    runtime = get_runtime()
    settings = runtime.settings
    platforms = build_platform_runtime_diagnostics(
        db,
        runtime_settings=settings,
        adapter_registry=runtime.adapter_registry,
        key_pool=runtime.key_pool,
    )
    enabled_in_db = [item for item in platforms if item["db_enabled"]]
    key_pool = _build_key_pool_diagnostics(runtime)
    molizhishu = {
        "enabled": settings.MOLIZHISHU_ENABLED,
        "has_token": bool(settings.MOLIZHISHU_API_TOKEN.strip()),
        "provider_batch_enabled": settings.MOLIZHISHU_PROVIDER_BATCH_ENABLED,
        "registered_adapter_count": count_registered_molizhishu_adapters(
            runtime.adapter_registry
        ),
    }
    collection_ready = all(item["ready_for_collection"] for item in enabled_in_db)
    if settings.MOLIZHISHU_ENABLED and molizhishu["registered_adapter_count"] == 0:
        collection_ready = False
    if key_pool.get("redis_expected") and not key_pool.get("redis_available"):
        collection_ready = False
    return {
        "collection_ready": collection_ready,
        "platforms": platforms,
        "molizhishu": molizhishu,
        "key_pool": key_pool,
    }


def _classify_redis_key_pool_error(
    exc: Exception | None,
    *,
    not_configured: bool = False,
) -> str:
    if not_configured:
        return "not_configured"
    if exc is None:
        return "unknown"
    if isinstance(exc, TimeoutError):
        return "connection_failed"
    if isinstance(exc, concurrent.futures.TimeoutError):
        return "connection_failed"
    message = str(exc).lower()
    if any(token in message for token in ("auth", "password", "invalid username", "acl")):
        return "auth_failed"
    if any(token in message for token in ("connect", "timeout", "refused", "unreachable")):
        return "connection_failed"
    return "unavailable"


def _build_key_pool_diagnostics(runtime: CollectionRuntime) -> dict[str, Any]:
    settings = runtime.settings
    redis_expected = settings.DRAMATIQ_BROKER == "redis"
    redis_client = getattr(runtime.key_pool, "_redis", None)
    redis_available: bool | None = None
    redis_error_code: str | None = None
    if redis_expected:
        if redis_client is None:
            redis_available = False
            redis_error_code = _classify_redis_key_pool_error(
                None,
                not_configured=True,
            )
        else:
            # 防御性硬超时：即使 redis_client 未配置 socket_timeout
            # 或 TCP 半开连接未被 OS 检测到，最多等 2 秒即返回。
            _executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            try:
                _future = _executor.submit(redis_client.ping)
                _future.result(timeout=2)
                redis_available = True
            except (concurrent.futures.TimeoutError, Exception) as exc:  # noqa: BLE001
                redis_available = False
                redis_error_code = _classify_redis_key_pool_error(exc)
                logger.warning(
                    "credential key pool redis ping failed: %s",
                    exc,
                )
            finally:
                # shutdown(wait=False) 不等待后台线程结束，
                # 避免挂起的 ping 阻塞 /ready 整体响应。
                _executor.shutdown(wait=False)
    return {
        "redis_expected": redis_expected,
        "redis_available": redis_available,
        "redis_error_code": redis_error_code,
        "using_in_memory_fallback": bool(
            redis_expected and redis_available is False
        ),
    }


# 为跨 worker 凭证协调创建 Redis 客户端；stub broker 测试环境跳过
def _create_key_pool_redis_client(runtime_settings: Settings) -> Any | None:
    if runtime_settings.DRAMATIQ_BROKER == "stub":
        return None
    from redis import Redis

    return Redis.from_url(
        runtime_settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


# 从配置构建各平台 API 密钥池
def build_credential_key_pool(
    runtime_settings: Settings,
    *,
    redis_client: Any | None = _KEY_POOL_REDIS_UNSET,
    molizhishu_platform_codes: list[str] | tuple[str, ...] | None = None,
) -> CredentialKeyPool:
    resolved_redis = (
        _create_key_pool_redis_client(runtime_settings)
        if redis_client is _KEY_POOL_REDIS_UNSET
        else redis_client
    )
    pool = CredentialKeyPool(
        resolved_redis,
        retry_base_seconds=runtime_settings.COLLECTION_RETRY_BASE_SECONDS,
    )
    for platform_code, prefix in _OFFICIAL_API_KEY_PLATFORM_PREFIXES:
        if _configured(runtime_settings, prefix):
            _register_api_keys(
                pool,
                runtime_settings,
                platform_code,
                getattr(runtime_settings, f"{prefix}_API_KEYS"),
            )
    if _configured(runtime_settings, "YUANBAO"):
        yuanbao_credentials = runtime_settings.parsed_yuanbao_credentials()
        if yuanbao_credentials:
            pool.register_platform_credentials(
                "yuanbao",
                [
                    YuanbaoCredential(
                        platform_code="yuanbao",
                        secret_id=item.secret_id,
                        secret_key=item.secret_key,
                    )
                    for item in yuanbao_credentials
                ],
            )
    if _aidso_configured(runtime_settings):
        aidso_token = runtime_settings.AIDSO_API_TOKEN.strip()
        for platform_code in AIDSO_PLATFORM_MAPPINGS:
            pool.register_platform_credentials(
                platform_code,
                [ApiKeyCredential(platform_code=platform_code, api_key=aidso_token)],
            )
    if _molizhishu_configured(runtime_settings):
        molizhishu_token = runtime_settings.MOLIZHISHU_API_TOKEN.strip()
        platform_codes = molizhishu_platform_codes or tuple(MOLIZHISHU_PLATFORM_MAPPINGS)
        for platform_code in platform_codes:
            pool.register_platform_credentials(
                platform_code,
                [
                    ApiKeyCredential(
                        platform_code=platform_code, api_key=molizhishu_token
                    )
                ],
            )
    return pool


# 将某平台的 API Key 列表注册到密钥池
def _register_api_keys(
    pool: CredentialKeyPool,
    runtime_settings: Settings,
    platform_code: str,
    raw_keys: str,
) -> None:
    keys = runtime_settings.parsed_api_keys(raw_keys)
    if not keys:
        return
    pool.register_platform_credentials(
        platform_code,
        [ApiKeyCredential(platform_code=platform_code, api_key=key) for key in keys],
    )


def _resolve_aidso_thinking_enabled(run: MonitorRun, platform_code: str) -> bool:
    value = (run.aidso_thinking_enabled_by_platform or {}).get(platform_code)
    return value if isinstance(value, bool) else True


def _resolve_provider_mode(run: MonitorRun, platform: AIPlatform) -> str | None:
    platform_code = platform.platform_code
    configured = (run.provider_mode_by_platform or {}).get(platform_code)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    mapping = (
        serialize_molizhishu_platform_mapping(platform)
        if platform.adapter_type == "molizhishu"
        else None
    )
    if mapping:
        return str(mapping["default_mode"])
    return None


def _task_uses_molizhishu(task: QueryTask) -> bool:
    if task.provider_name == "molizhishu":
        return True
    request_json = task.request_json or {}
    if any(str(key).startswith("molizhishu_") for key in request_json):
        return True
    return task.platform_code.startswith("molizhishu_")


def _sync_molizhishu_provider_fields_from_request_json(
    task: QueryTask,
    metadata: dict[str, Any] | None = None,
) -> None:
    """从 request_json 与可选 metadata 同步模力指数 provider 结构化字段。"""
    if not _task_uses_molizhishu(task):
        return
    merged = dict(task.request_json or {})
    if metadata:
        merged.update(metadata)
    task.provider_name = "molizhishu"
    task_id = merged.get("molizhishu_task_id")
    if isinstance(task_id, str) and task_id.strip():
        task.provider_task_id = task_id.strip()
    subtask_id = merged.get("molizhishu_subtask_id")
    if isinstance(subtask_id, str) and subtask_id.strip():
        normalized_subtask = subtask_id.strip()
        task.provider_subtask_id = normalized_subtask
        task.provider_request_id = normalized_subtask
    platform_code = merged.get("molizhishu_platform")
    if isinstance(platform_code, str) and platform_code.strip():
        task.provider_platform_code = platform_code.strip()
    mode = merged.get("molizhishu_mode")
    if isinstance(mode, str) and mode.strip():
        task.provider_mode = mode.strip()
    status = merged.get("molizhishu_status")
    if isinstance(status, str) and status.strip():
        task.provider_status = status.strip()


def enqueue_run_query_tasks(run_id: int, *, db: Session | None = None) -> int:
    """运行事务提交后，将 pending 任务标记为 queued 并逐个入队。"""
    runtime = get_runtime()
    owns_session = db is None
    if owns_session:
        db = runtime.session_factory()

    try:
        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is not None:
            from app.geo_monitoring.services.provider_batches import (
                create_provider_batches_for_run,
                provider_batch_enabled,
            )

            if provider_batch_enabled(
                run.collection_source,
                runtime_settings=runtime.settings,
            ):
                batches = batch_repo.list_by_run_id(db, run_id)
                if batches:
                    return _enqueue_run_provider_batches(run_id, db=db)
                from app.geo_monitoring.services.provider_batches import (
                    run_eligible_for_provider_batch_creation,
                )

                if not run_eligible_for_provider_batch_creation(db, run_id):
                    return _enqueue_individual_query_tasks(run_id, db=db)
                try:
                    create_provider_batches_for_run(
                        db,
                        run,
                        runtime_settings=runtime.settings,
                    )
                    db.commit()
                    batches = batch_repo.list_by_run_id(db, run_id)
                except Exception as exc:
                    db.rollback()
                    _fail_run_missing_provider_batch(
                        db,
                        run_id,
                        f"molizhishu provider batch missing: {exc}",
                    )
                    return 0
                if not batches:
                    _fail_run_missing_provider_batch(
                        db,
                        run_id,
                        "molizhishu provider batch missing",
                    )
                    return 0
                return _enqueue_run_provider_batches(run_id, db=db)
        return _enqueue_individual_query_tasks(run_id, db=db)
    finally:
        if owns_session:
            db.close()


def _fail_run_missing_provider_batch(db: Session, run_id: int, reason: str) -> None:
    """ProviderBatch 开启但无法创建 batch 时，明确失败 Run 与 pending 实体。"""
    now = now_store()
    run = db.get(MonitorRun, run_id)
    use_observations = (
        run is not None and run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    )
    if use_observations:
        observations = list(
            db.execute(
                select(Observation).where(
                    Observation.run_id == run_id,
                    Observation.status.in_(("pending", "running")),
                )
            )
            .scalars()
            .all()
        )
        for observation in observations:
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = reason
    else:
        tasks = list(
            db.execute(
                select(QueryTask).where(
                    QueryTask.run_id == run_id,
                    QueryTask.is_deleted.is_(False),
                    QueryTask.status.in_(("pending", "queued", "running")),
                )
            )
            .scalars()
            .all()
        )
        for task in tasks:
            _sync_molizhishu_provider_fields_from_request_json(task)
            _mark_task_failed(
                db,
                task,
                now,
                error_code=ErrorCategory.INVALID_REQUEST.value,
                error_message=reason,
            )
    if run is not None:
        run.status = "failed"
        run.collection_status = "failed"
        run.error_summary = reason
        run.completed_at = now
        run.finished_at = now
    db.commit()
    if use_observations:
        _after_observation_terminal(db, run_id)
    else:
        _after_task_terminal(db, run_id)


def _enqueue_individual_query_tasks(run_id: int, *, db: Session | None = None) -> int:
    runtime = get_runtime()
    now = now_store()
    task_ids: list[int] = []
    owns_session = db is None
    if owns_session:
        db = runtime.session_factory()

    try:
        tasks = list(
            db.execute(
                select(QueryTask).where(
                    QueryTask.run_id == run_id,
                    QueryTask.status == "pending",
                    QueryTask.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        for task in tasks:
            task.status = "queued"
            task.queued_at = now
            task_ids.append(task.id)
        db.commit()
    finally:
        if owns_session:
            db.close()

    from app.worker.actors.collection import collect_query_task

    for task_id in task_ids:
        collect_query_task.send(task_id)
    return len(task_ids)


def _enqueue_run_provider_batches(run_id: int, *, db: Session | None = None) -> int:
    runtime = get_runtime()
    now = now_store()
    batch_ids: list[int] = []
    owns_session = db is None
    if owns_session:
        db = runtime.session_factory()

    try:
        batches = batch_repo.list_by_run_id(db, run_id)
        run = db.get(MonitorRun, run_id)
        if run is None or run.fact_schema_version != CURRENT_FACT_SCHEMA_VERSION:
            tasks = list(
                db.execute(
                    select(QueryTask).where(
                        QueryTask.run_id == run_id,
                        QueryTask.status == "pending",
                        QueryTask.is_deleted.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            for task in tasks:
                task.status = "queued"
                task.queued_at = now
        for batch in batches:
            if batch.status in TERMINAL_BATCH_STATUSES:
                continue
            batch_ids.append(batch.id)
        db.commit()
    finally:
        if owns_session:
            db.close()

    from app.worker.actors.collection import collect_provider_batch

    for batch_id in batch_ids:
        collect_provider_batch.send(batch_id)
    return len(batch_ids)


# QueryTask 终态后回调刷新 Run 聚合状态
def _after_task_terminal(db: Session, run_id: int) -> None:
    from app.geo_monitoring.services.runs import on_query_task_terminal

    on_query_task_terminal(db, run_id)


# 执行单个 QueryTask：认领、调用平台、持久化或处理失败
async def execute_query_task(task_id: int) -> QueryTaskExecutionResult:
    runtime = get_runtime()
    snapshot = _claim_task_for_execution(runtime, task_id)
    if snapshot is None:
        return QueryTaskExecutionResult()

    try:
        platform_answer = await _collect_platform_answer(runtime, snapshot)
    except AdapterError as exc:
        return _handle_adapter_failure(runtime, task_id, exc)
    except Exception as exc:
        return _handle_adapter_failure(
            runtime,
            task_id,
            AdapterError(str(exc), category=ErrorCategory.UNKNOWN),
        )

    _persist_platform_answer(runtime, snapshot, platform_answer, require_running=True)
    return QueryTaskExecutionResult()


def enqueue_run_observations(run_id: int, *, db: Session | None = None) -> int:
    """将 pending Observation 入队；molizhishu + ProviderBatch 走 batch actor。"""
    runtime = get_runtime()
    owns_session = db is None
    if owns_session:
        db = runtime.session_factory()

    try:
        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            return 0

        from app.geo_monitoring.services.provider_batches import (
            create_provider_batches_for_run,
            provider_batch_enabled,
            run_eligible_for_provider_batch_creation,
        )

        if provider_batch_enabled(
            run.collection_source,
            runtime_settings=runtime.settings,
        ):
            batches = batch_repo.list_by_run_id(db, run_id)
            if not batches and run_eligible_for_provider_batch_creation(db, run_id):
                try:
                    create_provider_batches_for_run(
                        db,
                        run,
                        runtime_settings=runtime.settings,
                    )
                    db.commit()
                    batches = batch_repo.list_by_run_id(db, run_id)
                except Exception as exc:
                    db.rollback()
                    _fail_run_missing_provider_batch(
                        db,
                        run_id,
                        f"molizhishu provider batch missing: {exc}",
                    )
                    return 0
                if not batches:
                    _fail_run_missing_provider_batch(
                        db,
                        run_id,
                        "molizhishu provider batch missing",
                    )
                    return 0
            if batches:
                return _enqueue_run_provider_batches(run_id, db=db)

        observations = list(
            db.execute(
                select(Observation)
                .where(
                    Observation.run_id == run_id,
                    Observation.status == "pending",
                )
                .order_by(Observation.id.asc())
            )
            .scalars()
            .all()
        )
        fact_schema_version = (
            int(run.fact_schema_version)
            if run.fact_schema_version is not None
            else CURRENT_FACT_SCHEMA_VERSION
        )
        observation_ids = [row.id for row in observations]
        if owns_session:
            db.commit()
    finally:
        if owns_session:
            db.close()

    from app.worker.actors.collection import collect_observation

    for observation_id in observation_ids:
        collect_observation.send(observation_id, fact_schema_version)
    return len(observation_ids)


def normalize_collection_error(exc: BaseException) -> CollectionError:
    if isinstance(exc, AdapterError):
        return CollectionError(
            category=exc.category,
            message=exc.sanitized_message(),
            status_code=exc.status_code,
        )
    if isinstance(exc, CollectionError):
        return exc
    return CollectionError(category=ErrorCategory.UNKNOWN, message=str(exc))


class _ObservationSchemaMismatchError(Exception):
    def __init__(self, observation_id: int) -> None:
        self.observation_id = observation_id
        super().__init__(
            f"fact schema version mismatch for observation={observation_id}"
        )


def claim_observation(
    observation_id: int,
    *,
    fact_schema_version: int | None = None,
) -> ObservationSnapshot | None:
    """短事务认领 Observation；不可执行返回 None。版本不一致时标记 failed。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        observation = db.execute(
            select(Observation)
            .where(Observation.id == observation_id)
            .with_for_update()
        ).scalar_one_or_none()
        if observation is None:
            return None

        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == observation.run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            return None

        expected_version = (
            fact_schema_version
            if fact_schema_version is not None
            else CURRENT_FACT_SCHEMA_VERSION
        )
        run_version = run.fact_schema_version
        if (
            run_version is None
            or int(run_version) != int(expected_version)
            or int(expected_version) != CURRENT_FACT_SCHEMA_VERSION
        ):
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = SCHEMA_VERSION_MISMATCH_REASON
            run_id = observation.run_id
            db.commit()
            _after_observation_terminal(db, run_id)
            # 用特殊哨兵：调用方通过再读状态区分；此处返回 None 会变成 ignored。
            # 版本失败需 outcome=failed，因此抛出受控错误由 execute 捕获前处理。
            raise _ObservationSchemaMismatchError(observation_id)

        if observation.status in TERMINAL_OBSERVATION_STATUSES:
            if observation.status == "success":
                return None
            # failed/cancelled 允许真实重试时由调用方先重置为 pending

        if run.status == "cancelled" or observation.status == "cancelled":
            observation.status = "cancelled"
            run_id = observation.run_id
            db.commit()
            _after_observation_terminal(db, run_id)
            return None

        reclaim = False
        if observation.status == "running":
            # Observation 无 started_at；以最近 Attempt.started_at 为回收时钟。
            # 禁止 collected_at or now：collected_at 在成功前为 None，or now 会使年龄恒为 0。
            latest_attempt = db.execute(
                select(CollectionAttempt)
                .where(CollectionAttempt.observation_id == observation.id)
                .order_by(CollectionAttempt.attempt_no.desc())
                .limit(1)
            ).scalar_one_or_none()
            if latest_attempt is None or latest_attempt.started_at is None:
                # claim 后、start_attempt 前崩溃：无时钟，允许立即回收
                reclaim = True
            else:
                started_at = _as_utc(latest_attempt.started_at)
                if _as_utc(now) - started_at < runtime.running_stale_after:
                    return None
                reclaim = True
        elif observation.status != "pending":
            return None

        prompt = db.execute(
            select(Prompt).where(
                Prompt.id == observation.prompt_id,
                Prompt.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        platform = db.execute(
            select(AIPlatform).where(
                AIPlatform.platform_code == observation.platform_code,
                AIPlatform.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if prompt is None or platform is None or not platform.enabled:
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = "prompt or platform unavailable"
            run_id = observation.run_id
            db.commit()
            _after_observation_terminal(db, run_id)
            return None

        observation.status = "running"
        observation.invalid_reason = None
        db.commit()

        return ObservationSnapshot(
            observation_id=observation.id,
            run_id=observation.run_id,
            prompt_id=observation.prompt_id,
            platform_code=observation.platform_code,
            prompt_text=prompt.prompt_text,
            model_name=_resolve_model(runtime.settings, platform),
            project_id=run.project_id,
            collection_source=run.collection_source,
            provider_mode=_resolve_provider_mode(run, platform),
            provider_screenshot=run.provider_screenshot,
            region_code=run.region_code,
            fact_schema_version=int(run.fact_schema_version or CURRENT_FACT_SCHEMA_VERSION),
            request_id=f"observation-{observation.id}",
            reclaim=reclaim,
        )
    except _ObservationSchemaMismatchError:
        raise
    finally:
        db.close()


def start_attempt(
    snapshot: ObservationSnapshot,
    *,
    attempt_id: int,
) -> CollectionAttempt:
    """短事务写入新 CollectionAttempt（12 位号段 ID）。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        attempt_no = observation_repo.next_attempt_no(db, snapshot.observation_id)
        attempt = CollectionAttempt(
            id=attempt_id,
            observation_id=snapshot.observation_id,
            attempt_no=attempt_no,
            provider_platform_code=snapshot.platform_code,
            provider_mode=snapshot.provider_mode,
            provider_status="running",
            started_at=now,
            request_json={
                "request_id": snapshot.request_id,
                "reclaim": snapshot.reclaim,
            },
        )
        db.add(attempt)
        db.commit()
        db.refresh(attempt)
        return attempt
    finally:
        db.close()


async def collect_platform_answer_for_observation(
    snapshot: ObservationSnapshot,
) -> PlatformAnswer:
    """外部平台调用：不持有数据库事务。"""
    runtime = get_runtime()
    adapter = runtime.adapter_registry.get(snapshot.platform_code)
    credential = await runtime.key_pool.acquire(
        snapshot.platform_code,
        request_id=snapshot.request_id,
    )
    request = PlatformQuery(
        prompt=snapshot.prompt_text,
        system_prompt=None,
        model=snapshot.model_name,
        temperature=None,
        request_id=snapshot.request_id,
        metadata={
            "collection_source": snapshot.collection_source,
            "provider_mode": snapshot.provider_mode,
            "provider_screenshot": snapshot.provider_screenshot,
            "region_code": snapshot.region_code,
            "observation_id": snapshot.observation_id,
        },
    )
    try:
        answer = await adapter.query(request, credential=credential)
        await runtime.key_pool.report_success(
            credential.fingerprint,
            platform_code=snapshot.platform_code,
        )
        return answer
    except AdapterError as exc:
        await runtime.key_pool.report_failure(
            credential.fingerprint,
            exc,
            platform_code=snapshot.platform_code,
            request_id=snapshot.request_id,
        )
        raise


def persist_observation_success(
    snapshot: ObservationSnapshot,
    answer: PlatformAnswer,
) -> None:
    """短事务写回 Observation 成功结果与 Attempt 终态。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        observation = db.execute(
            select(Observation)
            .where(Observation.id == snapshot.observation_id)
            .with_for_update()
        ).scalar_one_or_none()
        if observation is None or observation.status != "running":
            return

        answer_text = answer.text or ""
        normalized_text = normalize_answer_text(answer_text)
        is_empty = not normalized_text.strip()
        observation.raw_text = answer_text
        observation.normalized_text = normalized_text
        observation.model_name = answer.model
        observation.prompt_tokens = int(answer.usage.get("prompt_tokens") or 0)
        observation.completion_tokens = int(answer.usage.get("completion_tokens") or 0)
        observation.total_tokens = int(answer.usage.get("total_tokens") or 0)
        observation.latency_ms = answer.latency_ms
        observation.raw_response_json = answer.raw_response
        observation.page_screenshot_url = answer.page_screenshot_url
        observation.provider_sentiment = answer.provider_sentiment
        observation.reasoning_summary = answer.reasoning_summary
        observation.reasoning_content = answer.reasoning_content
        observation.collected_at = now
        observation.status = "success"
        observation.is_valid = not is_empty
        observation.invalid_reason = EMPTY_ANSWER_INVALID_REASON if is_empty else None

        if snapshot.attempt_id is not None:
            attempt = db.get(CollectionAttempt, snapshot.attempt_id)
            if attempt is not None:
                attempt.provider_status = "success"
                attempt.provider_request_id = answer.provider_request_id
                attempt.finished_at = now
                attempt.provider_result_json = {
                    "model": answer.model,
                    "latency_ms": answer.latency_ms,
                }

        # 采集阶段写入引用骨架；分类器版本留给后续 analyzer
        existing_citations = db.scalar(
            select(ObservationCitation.id)
            .where(ObservationCitation.observation_id == observation.id)
            .limit(1)
        )
        if existing_citations is None and answer.citations:
            citation_ids = []
            from app.core.id_generator_runtime import next_segment_ids

            citation_ids = next_segment_ids(len(answer.citations))
            used_nos: set[int] = set()
            for index, (citation_id, citation) in enumerate(
                zip(citation_ids, answer.citations, strict=True), start=1
            ):
                citation_no = citation.get("citation_no") or index
                while citation_no in used_nos:
                    citation_no += 1
                used_nos.add(citation_no)
                normalized_url = normalize_citation_url(citation.get("url"))
                db.add(
                    ObservationCitation(
                        id=citation_id,
                        observation_id=observation.id,
                        citation_no=citation_no,
                        title=citation.get("title"),
                        url=normalized_url,
                        domain=extract_domain(normalized_url),
                        normalized_url=normalized_url,
                        normalized_domain=extract_domain(normalized_url),
                        source_type=citation.get("source_type"),
                        quoted_text=citation.get("quoted_text")
                        or citation.get("snippet"),
                        site_name=citation.get("site_name"),
                        icon_url=citation.get("icon_url"),
                        is_citation=citation.get("is_citation", True),
                    )
                )

        run_id = observation.run_id
        db.commit()
        _after_observation_terminal(db, run_id)
    finally:
        db.close()


def persist_observation_failure(
    snapshot: ObservationSnapshot,
    error: CollectionError,
) -> None:
    """短事务写回 Observation 失败与 Attempt 错误。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        observation = db.execute(
            select(Observation)
            .where(Observation.id == snapshot.observation_id)
            .with_for_update()
        ).scalar_one_or_none()
        if observation is None:
            return
        if observation.status not in {"running", "pending"}:
            return

        observation.status = "failed"
        observation.is_valid = False
        if not observation.invalid_reason:
            observation.invalid_reason = error.error_code

        if snapshot.attempt_id is not None:
            attempt = db.get(CollectionAttempt, snapshot.attempt_id)
            if attempt is not None:
                attempt.provider_status = "failed"
                attempt.error_code = error.error_code
                attempt.error_message = error.message
                attempt.response_http_status = error.status_code
                attempt.finished_at = now

        run_id = observation.run_id
        db.commit()
        _after_observation_terminal(db, run_id)
    finally:
        db.close()


async def execute_observation(
    observation_id: int,
    *,
    fact_schema_version: int = CURRENT_FACT_SCHEMA_VERSION,
) -> ObservationExecutionResult:
    """官方 Observation 采集：认领 → 号段 Attempt → 外部调用 → 写回。"""
    try:
        snapshot = claim_observation(
            observation_id, fact_schema_version=fact_schema_version
        )
    except _ObservationSchemaMismatchError:
        return ObservationExecutionResult(outcome="failed")

    if snapshot is None:
        return ObservationExecutionResult(outcome="ignored")

    # 号段领取与认领事务、外部调用相互分离
    attempt_id = next_segment_id()
    attempt = start_attempt(snapshot, attempt_id=attempt_id)
    snapshot = replace(snapshot, attempt_id=attempt.id, attempt_no=attempt.attempt_no)

    try:
        answer = await collect_platform_answer_for_observation(snapshot)
    except Exception as exc:
        persist_observation_failure(snapshot, normalize_collection_error(exc))
        return ObservationExecutionResult(outcome="failed")

    persist_observation_success(snapshot, answer)
    return ObservationExecutionResult(outcome="success")


def _after_observation_terminal(db: Session, run_id: int) -> None:
    from app.geo_monitoring.services.runs import on_observation_terminal

    on_observation_terminal(db, run_id)


async def execute_provider_batch(batch_id: int) -> ProviderBatchExecutionResult:
    """执行 ProviderBatch：合并提交、轮询子任务并回填 QueryTask。"""
    runtime = get_runtime()
    db = runtime.session_factory()
    try:
        batch = batch_repo.get_by_id(db, batch_id)
        if batch is None or batch.status in TERMINAL_BATCH_STATUSES:
            return ProviderBatchExecutionResult()

        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == batch.run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            return ProviderBatchExecutionResult()
        if run.status == "cancelled":
            _mark_provider_batch_cancelled(db, batch)
            db.commit()
            if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION:
                _after_observation_terminal(db, run.id)
            else:
                _after_task_terminal(db, run.id)
            return ProviderBatchExecutionResult()

        if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION:
            return await _execute_observation_provider_batch(
                db, runtime, batch, run
            )

        tasks = batch_repo.list_tasks_for_batch(db, batch.id)
        if not tasks:
            batch.status = "completed"
            batch.completed_at = now_store()
            db.commit()
            return ProviderBatchExecutionResult()

        from app.geo_monitoring.services.provider_batches import (
            ProviderBatchItem,
            build_submit_indexes,
            ensure_provider_batch_rectangular,
            map_subtasks_to_items,
            refresh_batch_counters,
        )

        items = _provider_batch_items_from_tasks(tasks, run)
        credential_platform = tasks[0].platform_code
        credential = await runtime.key_pool.acquire(
            credential_platform,
            request_id=f"provider-batch-{batch.id}",
        )
        api_key = credential.api_key or ""
        settings = runtime.settings

        try:
            if not batch.provider_task_id:
                prompts, platforms, item_indexes = build_submit_indexes(items)
                # 提交前防御：items 必须构成完整 prompt×platform 矩形，
                # 否则 provider 按 prompts×platforms 展开的 subTaskList 会与本地数量不一致
                ensure_provider_batch_rectangular(items)
                from app.geo_monitoring.adapters.molizhishu import (
                    MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY,
                    extract_molizhishu_subtask_list,
                    submit_molizhishu_shared_batch,
                )
                from app.geo_monitoring.services.molizhishu_submit_context import (
                    load_molizhishu_submit_context,
                )

                # 提交前一次性加载项目上下文（竞品/核心词/别名）并构造提交字段，
                # 不放进外部 API 调用的长事务；空上下文自动省略业务字段。
                submit_context = load_molizhishu_submit_context(db, run.project_id)
                submit_data = await submit_molizhishu_shared_batch(
                    prompts=prompts,
                    platforms=platforms,
                    api_key=api_key,
                    base_url=settings.MOLIZHISHU_BASE_URL,
                    timeout_seconds=settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
                    region_code=run.region_code,
                    metadata={
                        "provider_callback_url": run.provider_callback_url,
                        MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY: (
                            submit_context.as_payload_fields()
                        ),
                    },
                )
                payload = submit_data.get("data")
                provider_task_id = (
                    payload.get("taskId")
                    if isinstance(payload, dict)
                    else None
                )
                if not isinstance(provider_task_id, str) or not provider_task_id.strip():
                    raise AdapterError(
                        "molizhishu batch submit missing taskId",
                        category=ErrorCategory.INVALID_REQUEST,
                    )
                subtask_list = extract_molizhishu_subtask_list(submit_data)
                try:
                    mapping = map_subtasks_to_items(subtask_list, items, item_indexes)
                except ValueError as exc:
                    raise AdapterError(
                        str(exc),
                        category=ErrorCategory.INVALID_REQUEST,
                    ) from exc
                now = now_store()
                for task in tasks:
                    if task.status == "success":
                        continue
                    subtask_id = mapping.get(task.id)
                    if subtask_id is None:
                        continue
                    request_json = dict(task.request_json or {})
                    request_json["molizhishu_task_id"] = provider_task_id.strip()
                    request_json["molizhishu_subtask_id"] = subtask_id
                    item = next(
                        (entry for entry in items if entry.query_task_id == task.id),
                        None,
                    )
                    if item is not None:
                        request_json["molizhishu_platform"] = item.molizhishu_platform
                        request_json["molizhishu_mode"] = item.mode
                    task.request_json = request_json
                    task.provider_name = "molizhishu"
                    task.provider_task_id = provider_task_id.strip()
                    task.provider_subtask_id = subtask_id
                    task.status = "running"
                    task.started_at = now
                batch.provider_task_id = provider_task_id.strip()
                batch.status = "submitted"
                batch.submitted_at = now
                batch.raw_submit_json = submit_data
                db.flush()

            # 补偿：submit 已在第三方创建任务。若期间 run 被停止监测软删除，stop-monitoring
            # 收集不到刚拿到（尚未提交）的 taskId，这里用 batch.provider_task_id 调度 stop 兜底，
            # 避免第三方任务无人停止 / 继续计费；run 已软删除则立即退出，不再回写本地数据。
            if _refresh_run_or_compensate_provider_stop(db, batch) is None:
                return ProviderBatchExecutionResult()

            from app.geo_monitoring.adapters.molizhishu import (
                extract_molizhishu_task_status_payload,
                get_molizhishu_task_status,
            )

            status_response: dict[str, Any] | None = None
            if batch.provider_task_id:
                status_response = await get_molizhishu_task_status(
                    batch.provider_task_id,
                    api_key=api_key,
                    base_url=settings.MOLIZHISHU_BASE_URL,
                    timeout_seconds=settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
                )
                provider_main_status = extract_molizhishu_task_status_payload(
                    status_response
                )
                if provider_main_status == "failed":
                    now = now_store()
                    for task in tasks:
                        if task.status == "success":
                            continue
                        _mark_task_failed(
                            db,
                            task,
                            now,
                            error_code=ErrorCategory.INVALID_REQUEST.value,
                            error_message="molizhishu provider batch failed",
                        )
                    batch.status = "failed"
                    batch.error_message = "molizhishu provider batch failed"
                    batch.completed_at = now
                    _record_provider_batch_poll(
                        batch,
                        status_response=status_response,
                    )
                    db.commit()
                    _after_task_terminal(db, run.id)
                    return ProviderBatchExecutionResult()
                if provider_main_status == "stopped":
                    now = now_store()
                    for task in tasks:
                        if task.status in TERMINAL_TASK_STATUSES:
                            continue
                        _mark_task_cancelled(db, task, now)
                    batch.status = "cancelled"
                    batch.completed_at = now
                    _record_provider_batch_poll(
                        batch,
                        status_response=status_response,
                    )
                    db.commit()
                    _after_task_terminal(db, run.id)
                    return ProviderBatchExecutionResult()

            # 并发软删除防御（停止监测）：外部状态查询返回后再次校验 run；若已软删除，
            # 用 batch.provider_task_id 补偿调度 stop 并退出，避免回写本地数据 / 第三方无人停止。
            if _refresh_run_or_compensate_provider_stop(db, batch) is None:
                return ProviderBatchExecutionResult()

            pending_any = False
            subtask_snapshots: list[dict[str, Any]] = []
            for task in tasks:
                if task.status in TERMINAL_TASK_STATUSES:
                    continue
                snapshot = _build_snapshot_for_task(db, runtime, task)
                if snapshot is None:
                    continue
                item = next(
                    (entry for entry in items if entry.query_task_id == task.id),
                    None,
                )
                if item is None:
                    continue
                try:
                    platform_answer = await _fetch_molizhishu_subtask_answer(
                        runtime,
                        snapshot=snapshot,
                        item=item,
                        provider_task_id=batch.provider_task_id or "",
                        api_key=api_key,
                    )
                    _write_platform_answer_to_session(
                        db,
                        snapshot,
                        platform_answer,
                        require_running=False,
                    )
                    subtask_snapshots.append(
                        {
                            "query_task_id": task.id,
                            "subtask_id": task.provider_subtask_id,
                            "status": "success",
                        }
                    )
                except MolizhishuPendingError as exc:
                    pending_any = True
                    request_json = dict(task.request_json or {})
                    request_json.update(exc.pending_metadata)
                    task.request_json = request_json
                    _sync_molizhishu_provider_fields_from_request_json(
                        task,
                        metadata=exc.pending_metadata,
                    )
                    subtask_snapshots.append(
                        {
                            "query_task_id": task.id,
                            "subtask_id": task.provider_subtask_id,
                            "status": exc.pending_metadata.get(
                                "molizhishu_status", "pending"
                            ),
                        }
                    )
                except AdapterError as exc:
                    pending_metadata = getattr(exc, "pending_metadata", None)
                    if isinstance(pending_metadata, dict):
                        request_json = dict(task.request_json or {})
                        request_json.update(pending_metadata)
                        task.request_json = request_json
                    _sync_molizhishu_provider_fields_from_request_json(
                        task,
                        metadata=(
                            pending_metadata
                            if isinstance(pending_metadata, dict)
                            else None
                        ),
                    )
                    _mark_task_failed(
                        db,
                        task,
                        now_store(),
                        error_code=exc.category.value,
                        error_message=exc.sanitized_message(),
                        provider_error_message=getattr(
                            exc, "provider_error_message", None
                        ),
                    )
                    subtask_snapshots.append(
                        {
                            "query_task_id": task.id,
                            "subtask_id": task.provider_subtask_id,
                            "status": "failed",
                            "error": exc.sanitized_message(),
                        }
                    )

            poll_count = 0
            if batch.provider_task_id and (
                status_response is not None or subtask_snapshots
            ):
                poll_count = _record_provider_batch_poll(
                    batch,
                    status_response=status_response,
                    subtask_snapshots=subtask_snapshots or None,
                )

            refresh_batch_counters(db, batch)
            if batch.status in TERMINAL_BATCH_STATUSES:
                batch.completed_at = now_store()
            db.commit()
            _after_task_terminal(db, run.id)

            if pending_any:
                if poll_count >= settings.COLLECTION_MOLIZHISHU_MAX_POLLS:
                    # 轮询上限触发 final sweep：先对每个仍未终态的 subtask 做最后一次
                    # result 查询，已完成的回填为 success，仍 pending 的才标 failed(pending)。
                    await _final_sweep_pending_subtasks(
                        db, runtime, batch, tasks, items, api_key=api_key
                    )
                    refresh_batch_counters(db, batch)
                    batch.completed_at = now_store()
                    db.commit()
                    _after_task_terminal(db, run.id)
                    return ProviderBatchExecutionResult()
                return ProviderBatchExecutionResult(
                    should_retry=True,
                    retry_delay_seconds=settings.COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS,
                )

            await runtime.key_pool.report_success(
                credential.fingerprint,
                platform_code=credential_platform,
            )
            return ProviderBatchExecutionResult()
        except ValueError as exc:
            await runtime.key_pool.report_failure(
                credential.fingerprint,
                AdapterError(str(exc), category=ErrorCategory.INVALID_REQUEST),
                platform_code=credential_platform,
                request_id=f"provider-batch-{batch.id}",
            )
            now = now_store()
            for task in tasks:
                if task.status == "success":
                    continue
                _sync_molizhishu_provider_fields_from_request_json(task)
                _mark_task_failed(
                    db,
                    task,
                    now,
                    error_code=ErrorCategory.INVALID_REQUEST.value,
                    error_message=str(exc),
                )
            batch.status = "failed"
            batch.error_message = str(exc)
            batch.completed_at = now
            db.commit()
            _after_task_terminal(db, run.id)
            return ProviderBatchExecutionResult()
        except AdapterError as exc:
            await runtime.key_pool.report_failure(
                credential.fingerprint,
                exc,
                platform_code=credential_platform,
                request_id=f"provider-batch-{batch.id}",
            )
            now = now_store()
            pending_metadata = getattr(exc, "pending_metadata", None)
            for task in tasks:
                if task.status == "success":
                    continue
                if isinstance(pending_metadata, dict):
                    request_json = dict(task.request_json or {})
                    request_json.update(pending_metadata)
                    task.request_json = request_json
                _sync_molizhishu_provider_fields_from_request_json(
                    task,
                    metadata=(
                        pending_metadata if isinstance(pending_metadata, dict) else None
                    ),
                )
                _mark_task_failed(
                    db,
                    task,
                    now,
                    error_code=exc.category.value,
                    error_message=exc.sanitized_message(),
                )
            batch.status = "failed"
            batch.error_message = exc.sanitized_message()
            batch.completed_at = now
            db.commit()
            _after_task_terminal(db, run.id)
            return ProviderBatchExecutionResult()
    finally:
        db.close()


async def _execute_observation_provider_batch(
    db: Session,
    runtime: CollectionRuntime,
    batch: ProviderBatch,
    run: MonitorRun,
) -> ProviderBatchExecutionResult:
    """新 schema ProviderBatch：提交/轮询并回写 Observation + Attempt。"""
    from app.geo_monitoring.services.provider_batches import (
        build_submit_indexes,
        ensure_provider_batch_rectangular,
        list_attempts_for_batch,
        map_subtasks_to_items,
        refresh_batch_counters,
        build_batch_items_for_observations,
    )

    attempts = list_attempts_for_batch(db, batch.id)
    if not attempts:
        batch.status = "completed"
        batch.completed_at = now_store()
        db.commit()
        return ProviderBatchExecutionResult()

    items = build_batch_items_for_observations(db, run)
    # 仅保留本 batch 关联的 items
    attempt_obs_ids = {attempt.observation_id for attempt in attempts}
    items = [item for item in items if item.observation_id in attempt_obs_ids]
    if not items:
        batch.status = "failed"
        batch.error_message = "observation provider batch has no items"
        batch.completed_at = now_store()
        db.commit()
        return ProviderBatchExecutionResult()

    credential_platform = items[0].platform_code
    credential = await runtime.key_pool.acquire(
        credential_platform,
        request_id=f"provider-batch-{batch.id}",
    )
    api_key = credential.api_key or ""
    settings = runtime.settings
    attempt_by_obs = {attempt.observation_id: attempt for attempt in attempts}

    batch_id = batch.id
    run_id = run.id
    try:
        if not batch.provider_task_id:
            prompts, platforms, item_indexes = build_submit_indexes(items)
            ensure_provider_batch_rectangular(items)
            from app.geo_monitoring.adapters.molizhishu import (
                MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY,
                extract_molizhishu_subtask_list,
                submit_molizhishu_shared_batch,
            )
            from app.geo_monitoring.services.molizhishu_submit_context import (
                load_molizhishu_submit_context,
            )

            # 提交前读齐上下文并 commit：外部 HTTP 期间不持有未提交事务
            submit_context = load_molizhishu_submit_context(db, run.project_id)
            submit_metadata = {
                "provider_callback_url": run.provider_callback_url,
                MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY: (
                    submit_context.as_payload_fields()
                ),
            }
            region_code = run.region_code
            db.commit()

            submit_data = await submit_molizhishu_shared_batch(
                prompts=prompts,
                platforms=platforms,
                api_key=api_key,
                base_url=settings.MOLIZHISHU_BASE_URL,
                timeout_seconds=settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
                region_code=region_code,
                metadata=submit_metadata,
            )
            payload = submit_data.get("data")
            provider_task_id = (
                payload.get("taskId") if isinstance(payload, dict) else None
            )
            if not isinstance(provider_task_id, str) or not provider_task_id.strip():
                raise AdapterError(
                    "molizhishu batch submit missing taskId",
                    category=ErrorCategory.INVALID_REQUEST,
                )
            subtask_list = extract_molizhishu_subtask_list(submit_data)
            try:
                mapping = map_subtasks_to_items(subtask_list, items, item_indexes)
            except ValueError as exc:
                raise AdapterError(
                    str(exc),
                    category=ErrorCategory.INVALID_REQUEST,
                ) from exc

            # 短事务写回 provider IDs 并立即 commit，供 stop-monitoring 可见
            batch = batch_repo.get_by_id(db, batch_id)
            if batch is None:
                return ProviderBatchExecutionResult()
            attempts = list_attempts_for_batch(db, batch_id)
            attempt_by_obs = {attempt.observation_id: attempt for attempt in attempts}
            now = now_store()
            for item in items:
                attempt = attempt_by_obs.get(item.observation_id)
                observation = db.get(Observation, item.observation_id)
                if attempt is None or observation is None:
                    continue
                if observation.status == "success":
                    continue
                subtask_id = mapping.get(item.entity_id)
                if subtask_id is None:
                    continue
                attempt.provider_task_id = provider_task_id.strip()
                attempt.provider_subtask_id = subtask_id
                attempt.provider_mode = item.mode
                attempt.provider_platform_code = item.platform_code
                attempt.provider_status = "submitted"
                request_json = dict(attempt.request_json or {})
                request_json.update(
                    {
                        "molizhishu_task_id": provider_task_id.strip(),
                        "molizhishu_subtask_id": subtask_id,
                        "molizhishu_platform": item.molizhishu_platform,
                        "molizhishu_mode": item.mode,
                    }
                )
                attempt.request_json = request_json
                observation.status = "running"
            batch.provider_task_id = provider_task_id.strip()
            batch.status = "submitted"
            batch.submitted_at = now
            batch.raw_submit_json = submit_data
            db.commit()

        if _refresh_run_or_compensate_provider_stop(db, batch) is None:
            return ProviderBatchExecutionResult()

        from app.geo_monitoring.adapters.molizhishu import (
            extract_molizhishu_task_status_payload,
            get_molizhishu_task_status,
        )

        status_response: dict[str, Any] | None = None
        provider_task_id_for_poll = batch.provider_task_id
        if provider_task_id_for_poll:
            db.commit()
            status_response = await get_molizhishu_task_status(
                provider_task_id_for_poll,
                api_key=api_key,
                base_url=settings.MOLIZHISHU_BASE_URL,
                timeout_seconds=settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
            )
            batch = batch_repo.get_by_id(db, batch_id)
            if batch is None:
                return ProviderBatchExecutionResult()
            attempts = list_attempts_for_batch(db, batch_id)
            attempt_by_obs = {attempt.observation_id: attempt for attempt in attempts}
            run = db.get(MonitorRun, run_id)
            if run is None or run.is_deleted:
                if batch.provider_task_id:
                    schedule_molizhishu_provider_stop(
                        run_id, {batch.provider_task_id: []}
                    )
                return ProviderBatchExecutionResult()
            provider_main_status = extract_molizhishu_task_status_payload(
                status_response
            )
            if provider_main_status == "failed":
                now = now_store()
                for attempt in attempts:
                    observation = db.get(Observation, attempt.observation_id)
                    if observation is None or observation.status == "success":
                        continue
                    observation.status = "failed"
                    observation.is_valid = False
                    observation.invalid_reason = "molizhishu provider batch failed"
                    attempt.provider_status = "failed"
                    attempt.error_code = ErrorCategory.INVALID_REQUEST.value
                    attempt.error_message = "molizhishu provider batch failed"
                    attempt.finished_at = now
                batch.status = "failed"
                batch.error_message = "molizhishu provider batch failed"
                batch.completed_at = now
                _record_provider_batch_poll(batch, status_response=status_response)
                db.commit()
                _after_observation_terminal(db, run.id)
                return ProviderBatchExecutionResult()
            if provider_main_status == "stopped":
                now = now_store()
                for attempt in attempts:
                    observation = db.get(Observation, attempt.observation_id)
                    if observation is None or observation.status in TERMINAL_TASK_STATUSES:
                        continue
                    observation.status = "cancelled"
                    observation.is_valid = False
                    attempt.provider_status = "cancelled"
                    attempt.finished_at = now
                batch.status = "cancelled"
                batch.completed_at = now
                _record_provider_batch_poll(batch, status_response=status_response)
                db.commit()
                _after_observation_terminal(db, run.id)
                return ProviderBatchExecutionResult()

        if _refresh_run_or_compensate_provider_stop(db, batch) is None:
            return ProviderBatchExecutionResult()

        pending_any = False
        subtask_snapshots: list[dict[str, Any]] = []
        for item in items:
            attempt = attempt_by_obs.get(item.observation_id)
            observation = db.get(Observation, item.observation_id)
            if attempt is None or observation is None:
                continue
            if observation.status in TERMINAL_TASK_STATUSES:
                continue
            snapshot = ObservationSnapshot(
                observation_id=observation.id,
                run_id=run.id,
                prompt_id=observation.prompt_id,
                platform_code=observation.platform_code,
                prompt_text=item.prompt_text,
                model_name="",
                project_id=observation.project_id,
                collection_source=run.collection_source,
                provider_mode=item.mode,
                provider_screenshot=run.provider_screenshot,
                region_code=run.region_code,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                request_id=f"observation-{observation.id}",
                reclaim=False,
                attempt_id=attempt.id,
                attempt_no=attempt.attempt_no,
            )
            provider_task_id_for_result = batch.provider_task_id or ""
            attempt_id = attempt.id
            observation_id = observation.id
            # result HTTP 前 commit，避免未提交事务跨外部调用
            db.commit()
            try:
                # 重新附着 Attempt，供 result 查询读取 request_json / subtask id
                attempt = db.get(CollectionAttempt, attempt_id)
                if attempt is None:
                    continue
                platform_answer = await _fetch_molizhishu_subtask_answer_for_observation(
                    runtime,
                    snapshot=snapshot,
                    item=item,
                    attempt=attempt,
                    provider_task_id=provider_task_id_for_result,
                    api_key=api_key,
                )
                persist_observation_success(snapshot, platform_answer)
                subtask_snapshots.append(
                    {
                        "observation_id": observation_id,
                        "subtask_id": attempt.provider_subtask_id,
                        "status": "success",
                    }
                )
            except MolizhishuPendingError as exc:
                pending_any = True
                attempt = db.get(CollectionAttempt, attempt_id)
                observation = db.get(Observation, observation_id)
                if attempt is None or observation is None:
                    continue
                request_json = dict(attempt.request_json or {})
                request_json.update(exc.pending_metadata)
                attempt.request_json = request_json
                attempt.provider_status = str(
                    exc.pending_metadata.get("molizhishu_status") or "pending"
                )
                if observation.status == "pending":
                    observation.status = "running"
                subtask_snapshots.append(
                    {
                        "observation_id": observation_id,
                        "subtask_id": attempt.provider_subtask_id,
                        "status": attempt.provider_status,
                    }
                )
            except AdapterError as exc:
                now = now_store()
                attempt = db.get(CollectionAttempt, attempt_id)
                observation = db.get(Observation, observation_id)
                if attempt is None or observation is None:
                    continue
                pending_metadata = getattr(exc, "pending_metadata", None)
                if isinstance(pending_metadata, dict):
                    request_json = dict(attempt.request_json or {})
                    request_json.update(pending_metadata)
                    attempt.request_json = request_json
                attempt.provider_status = "failed"
                attempt.error_code = exc.category.value
                attempt.error_message = exc.sanitized_message()
                attempt.finished_at = now
                observation.status = "failed"
                observation.is_valid = False
                observation.invalid_reason = exc.sanitized_message()
                subtask_snapshots.append(
                    {
                        "observation_id": observation_id,
                        "subtask_id": attempt.provider_subtask_id,
                        "status": "failed",
                        "error": exc.sanitized_message(),
                    }
                )

        poll_count = 0
        if batch.provider_task_id and (
            status_response is not None or subtask_snapshots
        ):
            poll_count = _record_provider_batch_poll(
                batch,
                status_response=status_response,
                subtask_snapshots=subtask_snapshots or None,
            )

        refresh_batch_counters(db, batch)
        if batch.status in TERMINAL_BATCH_STATUSES:
            batch.completed_at = now_store()
        db.commit()
        _after_observation_terminal(db, run.id)

        if pending_any:
            if poll_count >= settings.COLLECTION_MOLIZHISHU_MAX_POLLS:
                await _final_sweep_pending_observation_subtasks(
                    db, runtime, batch, items, attempt_by_obs, api_key=api_key
                )
                refresh_batch_counters(db, batch)
                batch.completed_at = now_store()
                db.commit()
                _after_observation_terminal(db, run.id)
                return ProviderBatchExecutionResult()
            return ProviderBatchExecutionResult(
                should_retry=True,
                retry_delay_seconds=settings.COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS,
            )

        await runtime.key_pool.report_success(
            credential.fingerprint,
            platform_code=credential_platform,
        )
        return ProviderBatchExecutionResult()
    except (ValueError, AdapterError) as exc:
        message = (
            exc.sanitized_message()
            if isinstance(exc, AdapterError)
            else str(exc)
        )
        category = (
            exc.category
            if isinstance(exc, AdapterError)
            else ErrorCategory.INVALID_REQUEST
        )
        await runtime.key_pool.report_failure(
            credential.fingerprint,
            AdapterError(message, category=category)
            if not isinstance(exc, AdapterError)
            else exc,
            platform_code=credential_platform,
            request_id=f"provider-batch-{batch.id}",
        )
        now = now_store()
        for attempt in attempts:
            observation = db.get(Observation, attempt.observation_id)
            if observation is None or observation.status == "success":
                continue
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = message
            attempt.provider_status = "failed"
            attempt.error_code = category.value
            attempt.error_message = message
            attempt.finished_at = now
        batch.status = "failed"
        batch.error_message = message
        batch.completed_at = now
        db.commit()
        _after_observation_terminal(db, run.id)
        return ProviderBatchExecutionResult()


async def _fetch_molizhishu_subtask_answer_for_observation(
    runtime: CollectionRuntime,
    *,
    snapshot: ObservationSnapshot,
    item,
    attempt: CollectionAttempt,
    provider_task_id: str,
    api_key: str,
) -> PlatformAnswer:
    from app.geo_monitoring.adapters.molizhishu import (
        MolizhishuPendingError,
        get_molizhishu_subtask_result,
        platform_answer_from_molizhishu_result,
    )

    request_json = attempt.request_json or {}
    last_status = request_json.get("molizhishu_status")
    subtask_id = attempt.provider_subtask_id or request_json.get(
        "molizhishu_subtask_id"
    )
    if not isinstance(subtask_id, str) or not subtask_id.strip():
        raise AdapterError(
            "molizhishu batch attempt missing subTaskId",
            category=ErrorCategory.INVALID_REQUEST,
        )

    result_data = await get_molizhishu_subtask_result(
        provider_task_id,
        subtask_id,
        api_key=api_key,
        base_url=runtime.settings.MOLIZHISHU_BASE_URL,
        timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
        molizhishu_platform=item.molizhishu_platform,
        mode=item.mode,
        last_status=last_status if isinstance(last_status, str) else None,
    )
    payload = result_data.get("data")
    if not isinstance(payload, dict):
        payload = result_data
    status = payload.get("status")
    status_text = status.strip() if isinstance(status, str) else ""
    if status_text in {"pending", "assigned", "processing"}:
        raise MolizhishuPendingError(
            pending_metadata={
                "molizhishu_task_id": provider_task_id,
                "molizhishu_subtask_id": subtask_id,
                "molizhishu_platform": item.molizhishu_platform,
                "molizhishu_mode": item.mode,
                "molizhishu_status": status_text or "unknown",
            }
        )
    pending_metadata = {
        "molizhishu_task_id": provider_task_id,
        "molizhishu_subtask_id": subtask_id,
        "molizhishu_platform": item.molizhishu_platform,
        "molizhishu_mode": item.mode,
        "molizhishu_status": status_text or "unknown",
    }
    if status_text == "stopped":
        raise AdapterError(
            f"molizhishu subtask stopped: {payload.get('errorMessage') or ''}",
            category=ErrorCategory.CANCELLED,
            pending_metadata=pending_metadata,
        )
    if status_text in {"failed", "error"}:
        raise AdapterError(
            f"molizhishu subtask failed: {payload.get('errorMessage') or ''}",
            category=ErrorCategory.INVALID_REQUEST,
            provider_error_message=str(payload.get("errorMessage") or ""),
            pending_metadata=pending_metadata,
        )
    return platform_answer_from_molizhishu_result(
        payload,
        model=snapshot.model_name,
        subtask_id=subtask_id,
        raw_response={"result": result_data},
    )


async def _final_sweep_pending_observation_subtasks(
    db: Session,
    runtime: CollectionRuntime,
    batch: ProviderBatch,
    items: list,
    attempt_by_obs: dict[int, CollectionAttempt],
    *,
    api_key: str,
) -> None:
    now = now_store()
    for item in items:
        attempt = attempt_by_obs.get(item.observation_id)
        observation = db.get(Observation, item.observation_id)
        if attempt is None or observation is None:
            continue
        if observation.status in TERMINAL_TASK_STATUSES:
            continue
        snapshot = ObservationSnapshot(
            observation_id=observation.id,
            run_id=observation.run_id,
            prompt_id=observation.prompt_id,
            platform_code=observation.platform_code,
            prompt_text=item.prompt_text,
            model_name="",
            project_id=observation.project_id,
            collection_source="molizhishu",
            provider_mode=item.mode,
            provider_screenshot=None,
            region_code=None,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            request_id=f"observation-{observation.id}",
            reclaim=False,
            attempt_id=attempt.id,
            attempt_no=attempt.attempt_no,
        )
        try:
            platform_answer = await _fetch_molizhishu_subtask_answer_for_observation(
                runtime,
                snapshot=snapshot,
                item=item,
                attempt=attempt,
                provider_task_id=batch.provider_task_id or "",
                api_key=api_key,
            )
            db.commit()
            persist_observation_success(snapshot, platform_answer)
        except MolizhishuPendingError as exc:
            request_json = dict(attempt.request_json or {})
            request_json.update(exc.pending_metadata)
            attempt.request_json = request_json
            attempt.provider_status = "failed"
            attempt.error_code = ErrorCategory.PENDING.value
            attempt.error_message = "molizhishu batch poll limit exceeded"
            attempt.finished_at = now
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = "molizhishu batch poll limit exceeded"
        except AdapterError as exc:
            attempt.provider_status = "failed"
            attempt.error_code = exc.category.value
            attempt.error_message = exc.sanitized_message()
            attempt.finished_at = now
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = exc.sanitized_message()


def _provider_batch_items_from_tasks(
    tasks: list[QueryTask],
    run: MonitorRun,
) -> list:
    if not tasks:
        return []

    from app.geo_monitoring.services.provider_batches import (
        ProviderBatchItem,
        _resolve_mode,
        _resolve_molizhishu_platform,
    )
    from app.geo_monitoring.services.platforms import load_molizhishu_platform_mappings

    session = object_session(run) or object_session(tasks[0])
    if session is None:
        raise RuntimeError("provider batch tasks must be attached to a Session")
    mappings = load_molizhishu_platform_mappings(session)

    items: list[ProviderBatchItem] = []
    for task in tasks:
        request_json = task.request_json or {}
        prompt_text = str(request_json.get("prompt_text") or "").strip()
        items.append(
            ProviderBatchItem(
                query_task_id=task.id,
                prompt_id=task.prompt_id,
                platform_code=task.platform_code,
                prompt_text=prompt_text,
                molizhishu_platform=_resolve_molizhishu_platform(
                    task.platform_code, mappings
                ),
                mode=_resolve_mode(run, task.platform_code, mappings),
                screenshot=run.provider_screenshot,
            )
        )
    return items


async def _fetch_molizhishu_subtask_answer(
    runtime: CollectionRuntime,
    *,
    snapshot: TaskSnapshot,
    item,
    provider_task_id: str,
    api_key: str,
) -> PlatformAnswer:
    from app.geo_monitoring.adapters.molizhishu import (
        MolizhishuPendingError,
        get_molizhishu_subtask_result,
        platform_answer_from_molizhishu_result,
    )

    request_json = snapshot.request_json or {}
    last_status = request_json.get("molizhishu_status")
    subtask_id = snapshot.request_json.get("molizhishu_subtask_id") if snapshot.request_json else None
    if not isinstance(subtask_id, str) or not subtask_id.strip():
        subtask_id = None
    if subtask_id is None:
        raise AdapterError(
            "molizhishu batch task missing subTaskId",
            category=ErrorCategory.INVALID_REQUEST,
        )

    result_data = await get_molizhishu_subtask_result(
        provider_task_id,
        subtask_id,
        api_key=api_key,
        base_url=runtime.settings.MOLIZHISHU_BASE_URL,
        timeout_seconds=runtime.settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
        molizhishu_platform=item.molizhishu_platform,
        mode=item.mode,
        last_status=last_status if isinstance(last_status, str) else None,
    )
    payload = result_data.get("data")
    if not isinstance(payload, dict):
        payload = result_data
    status = payload.get("status")
    status_text = status.strip() if isinstance(status, str) else ""
    if status_text in {"pending", "assigned", "processing"}:
        raise MolizhishuPendingError(
            pending_metadata={
                "molizhishu_task_id": provider_task_id,
                "molizhishu_subtask_id": subtask_id,
                "molizhishu_platform": item.molizhishu_platform,
                "molizhishu_mode": item.mode,
                "molizhishu_status": status_text or "unknown",
            }
        )
    pending_metadata = {
        "molizhishu_task_id": provider_task_id,
        "molizhishu_subtask_id": subtask_id,
        "molizhishu_platform": item.molizhishu_platform,
        "molizhishu_mode": item.mode,
        "molizhishu_status": status_text or "unknown",
    }
    if status_text == "stopped":
        raise AdapterError(
            f"molizhishu subtask stopped: {payload.get('errorMessage') or ''}",
            category=ErrorCategory.CANCELLED,
            pending_metadata=pending_metadata,
        )
    if status_text in {"failed", "error"}:
        raise AdapterError(
            f"molizhishu subtask failed: {payload.get('errorMessage') or ''}",
            category=ErrorCategory.INVALID_REQUEST,
            provider_error_message=str(payload.get("errorMessage") or ""),
            pending_metadata=pending_metadata,
        )
    return platform_answer_from_molizhishu_result(
        payload,
        model=snapshot.model_name,
        subtask_id=subtask_id,
        raw_response={"result": result_data},
    )


def _record_provider_batch_poll(
    batch: ProviderBatch,
    *,
    status_response: dict[str, Any] | None = None,
    subtask_snapshots: list[dict[str, Any]] | None = None,
) -> int:
    status_json = dict(batch.raw_status_json or {})
    poll_count = int(status_json.get("poll_count") or 0) + 1
    status_json["poll_count"] = poll_count
    if status_response is not None:
        status_json["last_provider_status"] = status_response
    batch.raw_status_json = status_json
    if subtask_snapshots is not None:
        batch.raw_result_json = {
            "poll_count": poll_count,
            "subtasks": subtask_snapshots,
        }
    return poll_count


def _increment_provider_batch_poll_count(batch: ProviderBatch) -> int:
    return _record_provider_batch_poll(batch)


def _mark_task_poll_limit_exceeded(db: Session, task: QueryTask, now: datetime) -> None:
    """单个 subtask 轮询上限仍 pending：标 failed(pending)。

    保留 error_code=pending 与 'batch poll limit exceeded' 语义，便于第三方结果晚到
    时（callback/repair）按该特征恢复为 success（见 _is_poll_limit_failed_task）。
    """
    _sync_molizhishu_provider_fields_from_request_json(task)
    _mark_task_failed(
        db,
        task,
        now,
        error_code=ErrorCategory.PENDING.value,
        error_message="molizhishu batch poll limit exceeded",
    )


async def _final_sweep_pending_subtasks(
    db: Session,
    runtime: CollectionRuntime,
    batch: ProviderBatch,
    tasks: list[QueryTask],
    items: list,
    *,
    api_key: str,
) -> None:
    """达到 COLLECTION_MOLIZHISHU_MAX_POLLS 时，对仍未终态的 subtask 做最后一次 result 查询。

    - result 已有 answerContent → 复用主轮询的归一化与幂等写入回填 Answer/引用/品牌匹配，
      QueryTask 标 success；
    - 仍 pending/assigned/processing → 标 failed(pending)，error_message 保持
      'molizhishu batch poll limit exceeded'，供晚到结果恢复识别；
    - result 显式失败（failed/error/stopped）→ 按该错误标 failed。

    复用 _write_platform_answer_to_session 的幂等保护：重复 sweep 不重复写 Answer。
    """
    now = now_store()
    swept_any = False
    for task in tasks:
        if task.status in TERMINAL_TASK_STATUSES:
            continue
        swept_any = True
        snapshot = _build_snapshot_for_task(db, runtime, task)
        item = next(
            (entry for entry in items if entry.query_task_id == task.id),
            None,
        )
        if snapshot is None or item is None:
            _mark_task_poll_limit_exceeded(db, task, now)
            continue
        try:
            platform_answer = await _fetch_molizhishu_subtask_answer(
                runtime,
                snapshot=snapshot,
                item=item,
                provider_task_id=batch.provider_task_id or "",
                api_key=api_key,
            )
            _write_platform_answer_to_session(
                db,
                snapshot,
                platform_answer,
                require_running=False,
            )
        except MolizhishuPendingError as exc:
            request_json = dict(task.request_json or {})
            request_json.update(exc.pending_metadata)
            task.request_json = request_json
            _sync_molizhishu_provider_fields_from_request_json(
                task, metadata=exc.pending_metadata
            )
            _mark_task_poll_limit_exceeded(db, task, now)
        except AdapterError as exc:
            pending_metadata = getattr(exc, "pending_metadata", None)
            if isinstance(pending_metadata, dict):
                request_json = dict(task.request_json or {})
                request_json.update(pending_metadata)
                task.request_json = request_json
            _sync_molizhishu_provider_fields_from_request_json(
                task,
                metadata=(
                    pending_metadata
                    if isinstance(pending_metadata, dict)
                    else None
                ),
            )
            _mark_task_failed(
                db,
                task,
                now,
                error_code=exc.category.value,
                error_message=exc.sanitized_message(),
                provider_error_message=getattr(exc, "provider_error_message", None),
            )
    # 仅当确实扫到了未终态 subtask 时才落 poll-limit 批级错误（保留原语义用于恢复识别）
    if swept_any:
        batch.error_message = "molizhishu batch poll limit exceeded"


def _mark_provider_batch_cancelled(db: Session, batch: ProviderBatch) -> None:
    now = now_store()
    batch.status = "cancelled"
    batch.completed_at = now
    for task in batch_repo.list_tasks_for_batch(db, batch.id):
        if task.status not in TERMINAL_TASK_STATUSES:
            _mark_task_cancelled(db, task, now)


def _refresh_provider_batch_after_task(db: Session, task: QueryTask) -> None:
    if task.provider_batch_id is None:
        return
    from app.geo_monitoring.services.provider_batches import refresh_batch_counters

    batch = batch_repo.get_by_id(db, task.provider_batch_id)
    if batch is None:
        return
    refresh_batch_counters(db, batch)
    if batch.status in TERMINAL_BATCH_STATUSES and batch.completed_at is None:
        batch.completed_at = now_store()
    db.flush()


# 加锁认领 QueryTask 并构建执行快照，不可执行时返回 None
def _claim_task_for_execution(
    runtime: CollectionRuntime,
    task_id: int,
) -> TaskSnapshot | None:
    now = now_store()
    db = runtime.session_factory()
    try:
        task = db.execute(
            select(QueryTask)
            .where(QueryTask.id == task_id, QueryTask.is_deleted.is_(False))
            .with_for_update()
        ).scalar_one_or_none()
        if task is None:
            return None

        if task.status in TERMINAL_TASK_STATUSES:
            return None

        if task.provider_batch_id is not None:
            return None

        run = db.execute(
            select(MonitorRun).where(
                MonitorRun.id == task.run_id,
                MonitorRun.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if run is None:
            return None

        # 运行或任务已取消则标记 cancelled 并刷新聚合
        if run.status == "cancelled" or task.status == "cancelled":
            _mark_task_cancelled(db, task, now)
            run_id = task.run_id
            db.commit()
            _after_task_terminal(db, run_id)
            return None

        if task.status == "running":
            started_at = _as_utc(task.started_at or task.updated_at or now)
            # running 未超时则跳过，避免重复执行
            if _as_utc(now) - started_at < runtime.running_stale_after:
                return None
            reclaim = True
        elif task.status in {"pending", "queued"}:
            reclaim = False
        else:
            return None

        # 答案已存在则直接将任务标为 success
        if answer_repo.get_by_task_id(db, task.id) is not None:
            task.status = "success"
            task.completed_at = now
            task.finished_at = now
            run_id = task.run_id
            db.commit()
            _after_task_terminal(db, run_id)
            return None

        prompt = db.execute(
            select(Prompt).where(
                Prompt.id == task.prompt_id,
                Prompt.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        platform = db.execute(
            select(AIPlatform).where(
                AIPlatform.platform_code == task.platform_code,
                AIPlatform.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if prompt is None or platform is None or not platform.enabled:
            # 提示词或平台不可用则标记失败
            _mark_task_failed(
                db,
                task,
                now,
                error_code=ErrorCategory.INVALID_REQUEST.value,
                error_message="prompt or platform unavailable",
            )
            run_id = task.run_id
            db.commit()
            _after_task_terminal(db, run_id)
            return None

        # 模力指数单任务提交需附带项目上下文（监控词/别名/竞品）。
        # 必须在标记 running 并 commit 之前加载：认领阶段异常不会被 execute_query_task
        # 的 try 捕获（其 try 从 _collect_platform_answer 才开始）。若放在 commit 之后
        # 加载失败，任务会卡在 running 只能等 stale reclaim；放在 commit 之前失败则会
        # 丢弃尚未提交的 running 状态，任务保持 pending/queued 可被正常重新认领。
        molizhishu_submit_context: dict[str, Any] | None = None
        if run.collection_source == "molizhishu":
            from app.geo_monitoring.services.molizhishu_submit_context import (
                load_molizhishu_submit_context,
            )

            context_fields = load_molizhishu_submit_context(
                db, run.project_id
            ).as_payload_fields()
            molizhishu_submit_context = context_fields or None

        if not reclaim and not _is_provider_pending_poll(task):
            task.attempt_count += 1
        # 更新为 running 并返回执行快照
        task.status = "running"
        task.started_at = now
        task.error_code = None
        task.error_message = None
        db.commit()

        return TaskSnapshot(
            task_id=task.id,
            run_id=task.run_id,
            prompt_id=task.prompt_id,
            platform_code=task.platform_code,
            idempotency_key=task.idempotency_key,
            prompt_text=prompt.prompt_text,
            model_name=_resolve_model(runtime.settings, platform),
            project_id=run.project_id,
            collection_source=run.collection_source,
            provider_mode=_resolve_provider_mode(run, platform),
            provider_screenshot=run.provider_screenshot,
            region_code=run.region_code,
            aidso_thinking_enabled=_resolve_aidso_thinking_enabled(
                run, task.platform_code
            ),
            request_json=task.request_json,
            reclaim=reclaim,
            provider_callback_url=run.provider_callback_url,
            molizhishu_submit_context=molizhishu_submit_context,
        )
    finally:
        db.close()


# 调用平台适配器查询并上报密钥池成功/失败
async def _collect_platform_answer(
    runtime: CollectionRuntime,
    snapshot: TaskSnapshot,
) -> PlatformAnswer:
    adapter = runtime.adapter_registry.get(snapshot.platform_code)
    credential = await runtime.key_pool.acquire(
        snapshot.platform_code,
        request_id=snapshot.idempotency_key,
    )
    request = PlatformQuery(
        prompt=snapshot.prompt_text,
        system_prompt=None,
        model=snapshot.model_name,
        temperature=None,
        request_id=snapshot.idempotency_key,
        metadata=_build_platform_query_metadata(runtime, snapshot),
    )
    try:
        answer = await adapter.query(request, credential=credential)
        await runtime.key_pool.report_success(
            credential.fingerprint,
            platform_code=snapshot.platform_code,
        )
        return answer
    except AdapterError as exc:
        # 失败时通知密钥池以便轮换或退避
        await runtime.key_pool.report_failure(
            credential.fingerprint,
            exc,
            platform_code=snapshot.platform_code,
            request_id=snapshot.idempotency_key,
        )
        raise


# 持久化平台答案、引用、品牌匹配结果并标记任务成功
def _persist_success(
    runtime: CollectionRuntime,
    snapshot: TaskSnapshot,
    platform_answer: PlatformAnswer,
) -> None:
    _persist_platform_answer(
        runtime,
        snapshot,
        platform_answer,
        require_running=True,
    )


def _persist_platform_answer(
    runtime: CollectionRuntime,
    snapshot: TaskSnapshot,
    platform_answer: PlatformAnswer,
    *,
    require_running: bool,
) -> bool:
    """写入答案与引用；返回 True 表示新写入，False 表示重复或跳过。"""
    db = runtime.session_factory()
    try:
        created = _write_platform_answer_to_session(
            db,
            snapshot,
            platform_answer,
            require_running=require_running,
        )
        db.commit()
        task = db.get(QueryTask, snapshot.task_id)
        if task is not None and task.status == "success":
            _after_task_terminal(db, task.run_id)
        return created
    except IntegrityError:
        db.rollback()
        return _recover_duplicate_platform_answer(
            runtime,
            snapshot,
            platform_answer,
            require_running=require_running,
        )
    finally:
        db.close()


def _recover_duplicate_platform_answer(
    runtime: CollectionRuntime,
    snapshot: TaskSnapshot,
    platform_answer: PlatformAnswer,
    *,
    require_running: bool,
) -> bool:
    """唯一约束冲突后按 duplicate 收敛，避免并发写入返回异常。"""
    db = runtime.session_factory()
    try:
        created = _write_platform_answer_to_session(
            db,
            snapshot,
            platform_answer,
            require_running=require_running,
        )
        db.commit()
        task = db.get(QueryTask, snapshot.task_id)
        if task is not None and task.status == "success":
            _after_task_terminal(db, task.run_id)
        return created
    finally:
        db.close()


def _mark_task_success_if_needed(
    db: Session,
    task: QueryTask,
    *,
    platform_answer: PlatformAnswer | None = None,
    snapshot: TaskSnapshot | None = None,
    now: datetime | None = None,
) -> None:
    if task.status == "success":
        return
    now = now or now_store()
    task.status = "success"
    task.completed_at = now
    task.finished_at = now
    if platform_answer is not None:
        task.latency_ms = platform_answer.latency_ms
        task.provider_request_id = platform_answer.provider_request_id
        task.response_http_status = 200
        task.last_error_code = None
        task.last_error_message = None
        if snapshot is not None and snapshot.collection_source == "molizhishu":
            _merge_molizhishu_request_json_from_platform_answer(
                task,
                snapshot=snapshot,
                platform_answer=platform_answer,
            )
        if snapshot is not None:
            _apply_provider_task_fields(task, snapshot, platform_answer)


def _write_platform_answer_to_session(
    db: Session,
    snapshot: TaskSnapshot,
    platform_answer: PlatformAnswer,
    *,
    require_running: bool,
) -> bool:
    """在同一 session 内写入答案；返回 True 表示新写入，False 表示重复或跳过。"""
    now = now_store()
    allowed_citation_nos = {
        citation.get("citation_no") or index
        for index, citation in enumerate(platform_answer.citations, start=1)
    }
    answer_text = re.sub(
        r"\[(?:citation|reference):(\d+)\]",
        lambda match: (
            match.group(0)
            if int(match.group(1)) in allowed_citation_nos
            else ""
        ),
        platform_answer.text,
    )
    normalized_text = normalize_answer_text(answer_text)
    # 并发软删除防御（如停止监测）：用带 is_deleted 过滤的查询而不是 db.get 的身份映射
    # 缓存对象，确保看到其它会话已提交的软删除，避免在已软删除 run / task 下回写新答案。
    task = db.execute(
        select(QueryTask).where(
            QueryTask.id == snapshot.task_id,
            QueryTask.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if task is None:
        return False
    run_active = db.execute(
        select(MonitorRun.id).where(
            MonitorRun.id == task.run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if run_active is None:
        return False
    if require_running and task.status != "running":
        return False
    if (
        not require_running
        and task.status in TERMINAL_TASK_STATUSES
        and task.status != "success"
    ):
        return False

    existing = answer_repo.get_by_task_id(db, task.id)
    if existing is not None:
        _mark_task_success_if_needed(
            db,
            task,
            platform_answer=platform_answer,
            snapshot=snapshot,
            now=now,
        )
        return False

    answer = Answer(
        task_id=task.id,
        platform_code=snapshot.platform_code,
        prompt_id=snapshot.prompt_id,
        raw_text=answer_text,
        normalized_text=normalized_text,
        model_name=platform_answer.model,
        prompt_tokens=int(platform_answer.usage.get("prompt_tokens") or 0),
        completion_tokens=int(platform_answer.usage.get("completion_tokens") or 0),
        total_tokens=int(platform_answer.usage.get("total_tokens") or 0),
        latency_ms=platform_answer.latency_ms,
        raw_response_json=platform_answer.raw_response,
        page_screenshot_url=platform_answer.page_screenshot_url,
        provider_sentiment=platform_answer.provider_sentiment,
        collected_at=now,
    )
    answer_repo.add(db, answer)
    db.flush()

    used_citation_nos: set[int] = set()
    for index, citation in enumerate(platform_answer.citations, start=1):
        normalized_url = normalize_citation_url(citation.get("url"))
        citation_no = citation.get("citation_no") or index
        if citation_no in used_citation_nos:
            # provider index 与位置回退编号可能碰撞，让冲突项落到空闲编号，
            # 避免 (answer_id, citation_no) 唯一约束导致整条 Answer 落库失败。
            while citation_no in used_citation_nos:
                citation_no += 1
        used_citation_nos.add(citation_no)
        answer_repo.add_citation(
            db,
            AnswerCitation(
                answer_id=answer.id,
                citation_no=citation_no,
                title=citation.get("title"),
                url=normalized_url,
                domain=extract_domain(normalized_url),
                source_type=citation.get("source_type"),
                quoted_text=citation.get("quoted_text") or citation.get("snippet"),
                site_name=citation.get("site_name"),
                icon_url=citation.get("icon_url"),
                is_citation=citation.get("is_citation", True),
            ),
        )

    brands, aliases_by_brand = _load_project_brands(db, snapshot.project_id)
    provider_brand_context = build_provider_brand_context(
        _extract_molizhishu_result_payload(platform_answer)
    )
    brand_type_by_id = {brand.id: brand.brand_type for brand in brands}
    provider_sentiment = platform_answer.provider_sentiment
    for match in match_brands_in_text(normalized_text, brands, aliases_by_brand):
        # provider sentiment 仅写入目标品牌，避免把目标品牌 sentiment 复制给竞品
        brand_sentiment = (
            provider_sentiment
            if provider_sentiment and brand_type_by_id.get(match.brand_id) == "target"
            else None
        )
        answer_repo.add_brand_result(
            db,
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=match.brand_id,
                is_mentioned=match.is_mentioned,
                mention_count=match.mention_count,
                first_position=match.first_position,
                sentiment=brand_sentiment,
                context_json=merge_brand_context_with_provider(
                    match.context_json,
                    provider_brand_context,
                ),
            ),
        )

    # 第三方品牌排名结构化落库（仅 molizhishu）：与答案/引用/品牌结果同事务写入。
    # 入口唯一（_write_platform_answer_to_session）受 uq_geo_answer_task 保护，重复
    # callback/轮询在 existing 分支提前返回，不会产生重复排名行。
    if snapshot.collection_source == "molizhishu":
        _persist_provider_brand_rankings(
            db,
            answer=answer,
            platform_answer=platform_answer,
            brands=brands,
            aliases_by_brand=aliases_by_brand,
            provider_name=snapshot.collection_source,
        )

    # 完整推理内容落库到独立表（仅新答案分支，受 answer_id 唯一约束保护避免重复）
    if platform_answer.reasoning_content:
        answer_repo.add_reasoning(
            db,
            AnswerReasoning(
                answer_id=answer.id,
                provider_name=snapshot.collection_source,
                reasoning_summary=platform_answer.reasoning_summary,
                reasoning_content=platform_answer.reasoning_content,
            ),
        )

    _mark_task_success_if_needed(
        db,
        task,
        platform_answer=platform_answer,
        snapshot=snapshot,
        now=now,
    )
    return True


def _handle_adapter_failure(
    runtime: CollectionRuntime,
    task_id: int,
    error: AdapterError,
) -> QueryTaskExecutionResult:
    """记录失败并在可重试时返回重试决策，由调用方在 asyncio.run 结束后入队。"""
    now = now_store()
    db = runtime.session_factory()
    try:
        task = db.get(QueryTask, task_id)
        if task is None or task.status not in {"running", "queued", "pending"}:
            return QueryTaskExecutionResult()

        task.last_error_code = error.category.value
        task.last_error_message = error.sanitized_message()
        task.error_code = error.category.value
        task.error_message = error.sanitized_message()
        pending_poll_count = _persist_pending_metadata(task, error)
        pending_metadata = getattr(error, "pending_metadata", None)
        _sync_molizhishu_provider_fields_from_request_json(
            task,
            metadata=pending_metadata if isinstance(pending_metadata, dict) else None,
        )

        # 可重试且未达上限则重新入队
        if _should_retry_task(runtime, task, error, pending_poll_count):
            task.status = "queued"
            task.retry_count += 1
            task.started_at = None
            retry_delay_seconds = None
            if (
                error.category == ErrorCategory.PENDING
                and _task_uses_molizhishu(task)
            ):
                retry_delay_seconds = (
                    runtime.settings.COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS
                )
            db.commit()
            return QueryTaskExecutionResult(
                should_retry=True,
                retry_delay_seconds=retry_delay_seconds,
            )

        if error.category == ErrorCategory.CANCELLED:
            _mark_task_cancelled(db, task, now)
        else:
            _mark_task_failed(
                db,
                task,
                now,
                error_code=error.category.value,
                error_message=error.sanitized_message(),
                provider_error_message=getattr(error, "provider_error_message", None),
            )
        run_id = task.run_id
        db.commit()
        _after_task_terminal(db, run_id)
        return QueryTaskExecutionResult()
    finally:
        db.close()


def _build_platform_query_metadata(
    runtime: CollectionRuntime,
    snapshot: TaskSnapshot,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        **(snapshot.request_json or {}),
        "collection_source": snapshot.collection_source,
    }
    if snapshot.provider_mode is not None:
        metadata["provider_mode"] = snapshot.provider_mode
    metadata["provider_screenshot"] = snapshot.provider_screenshot
    if snapshot.region_code:
        metadata["region_code"] = snapshot.region_code
    if snapshot.provider_callback_url:
        metadata["provider_callback_url"] = snapshot.provider_callback_url
    if snapshot.molizhishu_submit_context:
        from app.geo_monitoring.adapters.molizhishu import (
            MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY,
        )

        metadata[MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY] = (
            snapshot.molizhishu_submit_context
        )
    if (
        snapshot.collection_source == "aidso"
        and snapshot.platform_code in AIDSO_PLATFORM_MAPPINGS
    ):
        metadata["aidso_thinking_enabled"] = snapshot.aidso_thinking_enabled
    return metadata


def _is_provider_pending_poll(task: QueryTask) -> bool:
    if task.last_error_code != ErrorCategory.PENDING.value:
        return False
    request_json = task.request_json or {}
    if task.platform_code in AIDSO_PLATFORM_MAPPINGS:
        return isinstance(request_json.get("aidso_req_id"), str) and bool(
            request_json.get("aidso_req_id", "").strip()
        )
    if _task_uses_molizhishu(task):
        return isinstance(request_json.get("molizhishu_subtask_id"), str) and bool(
            request_json.get("molizhishu_subtask_id", "").strip()
        )
    return False


def _pending_poll_count_key(task: QueryTask) -> str:
    if _task_uses_molizhishu(task):
        return "molizhishu_poll_count"
    return "aidso_poll_count"


def _pending_max_polls(runtime: CollectionRuntime, task: QueryTask) -> int:
    if _task_uses_molizhishu(task):
        return runtime.settings.COLLECTION_MOLIZHISHU_MAX_POLLS
    return runtime.settings.COLLECTION_AIDSO_MAX_POLLS


def _should_retry_task(
    runtime: CollectionRuntime,
    task: QueryTask,
    error: AdapterError,
    pending_poll_count: int | None,
) -> bool:
    if not is_retryable(error.category):
        return False
    if error.category == ErrorCategory.PENDING:
        if pending_poll_count is None:
            return False
        return pending_poll_count < _pending_max_polls(runtime, task)
    return task.attempt_count < task.max_attempts


def _persist_pending_metadata(task: QueryTask, error: AdapterError) -> int | None:
    pending_metadata = getattr(error, "pending_metadata", None)
    if not isinstance(pending_metadata, dict):
        return None
    request_json = dict(task.request_json or {})
    request_json.update(pending_metadata)
    poll_count = None
    if error.category == ErrorCategory.PENDING:
        poll_key = _pending_poll_count_key(task)
        poll_count = int(request_json.get(poll_key) or 0) + 1
        request_json[poll_key] = poll_count
    task.request_json = request_json
    if not _task_uses_molizhishu(task):
        req_id = pending_metadata.get("aidso_req_id")
        if isinstance(req_id, str) and req_id.strip():
            task.provider_request_id = req_id.strip()
    _sync_molizhishu_provider_fields_from_request_json(
        task,
        metadata=pending_metadata,
    )
    return poll_count


# 将 QueryTask 标记为 failed 并写入错误信息
def _mark_task_failed(
    db: Session,
    task: QueryTask,
    now: datetime,
    *,
    error_code: str,
    error_message: str,
    provider_error_message: str | None = None,
) -> None:
    task.status = "failed"
    task.error_code = error_code
    task.error_message = error_message
    task.last_error_code = error_code
    task.last_error_message = error_message
    if provider_error_message and _task_uses_molizhishu(task):
        task.provider_error_message = provider_error_message
    task.completed_at = now
    task.finished_at = now


def _extract_molizhishu_result_payload(
    platform_answer: PlatformAnswer,
) -> dict[str, Any] | None:
    raw = platform_answer.raw_response
    if not isinstance(raw, dict):
        return None
    result = raw.get("result")
    if not isinstance(result, dict):
        return None
    data = result.get("data")
    return data if isinstance(data, dict) else None


# 构建标准化品牌名/启用别名 → brand_id 的精确匹配索引（禁止 contains 模糊身份映射）
def _build_brand_identity_index(
    brands: list[Brand],
    aliases_by_brand: dict[int, list[BrandAlias]],
) -> dict[str, int]:
    index: dict[str, int] = {}
    for brand in brands:
        norm = normalize_provider_brand_name(brand.brand_name)
        if norm and norm not in index:
            index[norm] = brand.id
        for alias in aliases_by_brand.get(brand.id, ()):
            alias_norm = normalize_provider_brand_name(alias.alias_name)
            if alias_norm and alias_norm not in index:
                index[alias_norm] = brand.id
    return index


# 将模力指数第三方品牌排名合并后写入 geo_answer_provider_brand_ranking（同事务）
def _persist_provider_brand_rankings(
    db: Session,
    *,
    answer: Answer,
    platform_answer: PlatformAnswer,
    brands: list[Brand],
    aliases_by_brand: dict[int, list[BrandAlias]],
    provider_name: str,
) -> None:
    """每个成功落库的 molizhishu Answer 都创建目标品牌排名行（即使未被提及）。

    数据来源为 PlatformAnswer.provider_ranking 结构化载荷，不依赖 raw_response_json。
    重复 callback/轮询在调用方（_write_platform_answer_to_session）的 existing 分支
    提前返回，本函数仅在新答案首次写入时执行一次。
    """
    target = next((brand for brand in brands if brand.brand_type == "target"), None)
    if target is None:
        # 项目无目标品牌：无法建立目标行，跳过以避免无效数据。
        return

    payload = platform_answer.provider_ranking
    if payload is None:
        # 缺结构化载荷（molizhishu adapter 正常总会设置）：用空载荷保证目标行存在。
        payload = ProviderRankingPayload(
            mention_position=None,
            competitor_rankings=(),
            all_rankings=(),
        )

    brand_id_by_name = _build_brand_identity_index(brands, aliases_by_brand)
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=brand_id_by_name,
        target_brand_id=target.id,
        target_brand_name=target.brand_name,
    )
    for item in items:
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name=provider_name,
                brand_id=item.brand_id,
                provider_brand_name=item.provider_brand_name,
                normalized_brand_name=item.normalized_brand_name,
                is_target=item.is_target,
                in_competitor_rankings=item.in_competitor_rankings,
                in_all_rankings=item.in_all_rankings,
                mention_position=item.mention_position,
                competitor_rank=item.competitor_rank,
                all_rank=item.all_rank,
                effective_rank=item.effective_rank,
                effective_rank_source=item.effective_rank_source,
                rank_conflict=item.rank_conflict,
                normalization_version=NORMALIZATION_VERSION,
            )
        )


def _merge_molizhishu_request_json_from_platform_answer(
    task: QueryTask,
    *,
    snapshot: TaskSnapshot | None,
    platform_answer: PlatformAnswer,
) -> dict[str, Any]:
    """从 submit/result raw_response 与 provider_request_id 补全 request_json。"""
    request_json = dict(task.request_json or {})
    if snapshot is not None:
        request_json.update(snapshot.request_json or {})
    metadata: dict[str, Any] = {}
    raw = platform_answer.raw_response
    if isinstance(raw, dict):
        submit = raw.get("submit")
        if isinstance(submit, dict):
            from app.geo_monitoring.adapters.molizhishu import (
                _extract_subtask_id,
                _extract_task_id,
            )

            try:
                metadata["molizhishu_task_id"] = _extract_task_id(submit)
                metadata["molizhishu_subtask_id"] = _extract_subtask_id(submit)
                payload = submit.get("data") if isinstance(submit.get("data"), dict) else {}
                subtasks = payload.get("subTaskList") if isinstance(payload, dict) else None
                if isinstance(subtasks, list) and subtasks:
                    first = subtasks[0]
                    if isinstance(first, dict):
                        platform = first.get("platform")
                        if isinstance(platform, str) and platform.strip():
                            metadata["molizhishu_platform"] = platform.strip()
            except AdapterError:
                pass
        result = raw.get("result")
        if isinstance(result, dict):
            result_data = (
                result.get("data") if isinstance(result.get("data"), dict) else result
            )
            if isinstance(result_data, dict):
                status = result_data.get("status")
                if isinstance(status, str) and status.strip():
                    metadata["molizhishu_status"] = status.strip()
    subtask_id = platform_answer.provider_request_id
    if isinstance(subtask_id, str) and subtask_id.strip():
        metadata.setdefault("molizhishu_subtask_id", subtask_id.strip())
    if snapshot is not None:
        if snapshot.provider_mode:
            metadata.setdefault("molizhishu_mode", snapshot.provider_mode)
        platform_code = (snapshot.request_json or {}).get("molizhishu_platform")
        if isinstance(platform_code, str) and platform_code.strip():
            metadata.setdefault("molizhishu_platform", platform_code.strip())
    request_json.update(metadata)
    task.request_json = request_json
    return metadata


def _apply_provider_task_fields(
    task: QueryTask,
    snapshot: TaskSnapshot,
    platform_answer: PlatformAnswer,
) -> None:
    if snapshot.collection_source != "molizhishu":
        return
    request_json = dict(snapshot.request_json or {})
    request_json.update(task.request_json or {})
    task.provider_name = "molizhishu"
    task_id = request_json.get("molizhishu_task_id")
    if isinstance(task_id, str) and task_id.strip():
        task.provider_task_id = task_id.strip()
    subtask_id = platform_answer.provider_request_id or request_json.get(
        "molizhishu_subtask_id"
    )
    if isinstance(subtask_id, str) and subtask_id.strip():
        task.provider_subtask_id = subtask_id.strip()
    platform_code = request_json.get("molizhishu_platform")
    if isinstance(platform_code, str) and platform_code.strip():
        task.provider_platform_code = platform_code.strip()
    mode = snapshot.provider_mode or request_json.get("molizhishu_mode")
    if isinstance(mode, str) and mode.strip():
        task.provider_mode = mode.strip()
    payload = _extract_molizhishu_result_payload(platform_answer)
    if isinstance(payload, dict):
        status = payload.get("status")
        if isinstance(status, str) and status.strip():
            task.provider_status = status.strip()
        task.provider_result_json = payload
    _sync_molizhishu_provider_fields_from_request_json(task, metadata=request_json)


def find_attempt_by_provider_ids(
    db: Session,
    *,
    provider_task_id: str,
    provider_subtask_id: str,
    provider_mode: str | None = None,
) -> CollectionAttempt | None:
    """按唯一 Provider key 查找 CollectionAttempt；多行歧义时抛错，禁止 LIMIT 1 取最新。"""
    from app.geo_monitoring.adapters.molizhishu import molizhishu_provider_lookup_filters

    filters = molizhishu_provider_lookup_filters(
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
        provider_mode=provider_mode,
    )
    stmt = select(CollectionAttempt).where(*filters)
    rows = list(db.execute(stmt).scalars().all())
    if not rows:
        return None
    if len(rows) > 1:
        raise ValueError(
            "ambiguous collection attempt match for "
            f"provider_task_id={provider_task_id} "
            f"provider_subtask_id={provider_subtask_id}"
        )
    return rows[0]


def resolve_provider_target(
    db: Session,
    *,
    provider_task_id: str,
    provider_subtask_id: str,
    provider_mode: str | None = None,
) -> ResolvedProviderTarget | None:
    """先查 Attempt，未命中再回落 legacy QueryTask；禁止旧回调误绑新 Run。"""
    attempt = find_attempt_by_provider_ids(
        db,
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
        provider_mode=provider_mode,
    )
    if attempt is not None:
        return ResolvedProviderTarget(
            provider_task_id=provider_task_id,
            provider_subtask_id=provider_subtask_id,
            provider_mode=attempt.provider_mode or provider_mode,
            observation_id=attempt.observation_id,
            attempt_id=attempt.id,
        )
    task = find_query_task_by_molizhishu_ids(
        db,
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
    )
    if task is None:
        return None
    return ResolvedProviderTarget(
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
        provider_mode=provider_mode,
        query_task_id=task.id,
    )


def route_provider_result(
    db: Session,
    resolved: ResolvedProviderTarget,
    payload: dict[str, Any],
) -> MolizhishuCallbackResult:
    if resolved.observation_id is not None:
        return apply_observation_provider_result(db, resolved, payload)
    return apply_legacy_query_task_result(db, resolved, payload)


def apply_legacy_query_task_result(
    db: Session,
    resolved: ResolvedProviderTarget,
    payload: dict[str, Any],
) -> MolizhishuCallbackResult:
    """旧路径：委托现有单条 subTask callback 处理。"""
    return _handle_molizhishu_legacy_query_task_callback(db, payload)


def apply_observation_provider_result(
    db: Session,
    resolved: ResolvedProviderTarget,
    payload: dict[str, Any],
) -> MolizhishuCallbackResult:
    """新 schema：把 provider 结果写入 Observation + Attempt。"""
    from app.geo_monitoring.adapters.molizhishu import (
        _PENDING_STATUSES,
        _TERMINAL_FAILURE_STATUSES,
        molizhishu_callback_result_status,
        parse_molizhishu_callback_payload,
        platform_answer_from_molizhishu_result,
    )

    try:
        provider_task_id, provider_subtask_id, result_data = (
            parse_molizhishu_callback_payload(payload)
        )
    except ValueError as exc:
        return MolizhishuCallbackResult(outcome="invalid_payload", message=str(exc))

    observation = db.execute(
        select(Observation)
        .where(Observation.id == resolved.observation_id)
        .with_for_update()
    ).scalar_one_or_none()
    if observation is None:
        return MolizhishuCallbackResult(outcome="task_not_found")

    attempt = None
    if resolved.attempt_id is not None:
        attempt = db.get(CollectionAttempt, resolved.attempt_id)
    if attempt is None:
        attempt = find_attempt_by_provider_ids(
            db,
            provider_task_id=provider_task_id,
            provider_subtask_id=provider_subtask_id,
            provider_mode=resolved.provider_mode,
        )
    if attempt is None:
        return MolizhishuCallbackResult(outcome="task_not_found")

    callback_run = db.get(MonitorRun, observation.run_id)
    if callback_run is None or callback_run.is_deleted:
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=observation.id,
            message="run soft deleted",
        )

    if observation.status == "success" and observation.raw_text is not None:
        return MolizhishuCallbackResult(outcome="duplicate", task_id=observation.id)

    status = molizhishu_callback_result_status(result_data)
    now = now_store()
    if status in _PENDING_STATUSES:
        attempt.provider_status = status
        attempt.provider_task_id = provider_task_id
        attempt.provider_subtask_id = provider_subtask_id
        request_json = dict(attempt.request_json or {})
        request_json.update(
            {
                "molizhishu_task_id": provider_task_id,
                "molizhishu_subtask_id": provider_subtask_id,
                "molizhishu_status": status,
            }
        )
        attempt.request_json = request_json
        if observation.status == "pending":
            observation.status = "running"
        db.commit()
        return MolizhishuCallbackResult(outcome="ignored", task_id=observation.id)

    if status in _TERMINAL_FAILURE_STATUSES or status == "stopped":
        error_message = str(result_data.get("errorMessage") or f"status={status}")
        attempt.provider_status = status
        attempt.provider_task_id = provider_task_id
        attempt.provider_subtask_id = provider_subtask_id
        attempt.error_message = error_message
        attempt.finished_at = now
        attempt.provider_result_json = result_data
        observation.status = "cancelled" if status == "stopped" else "failed"
        observation.is_valid = False
        observation.invalid_reason = error_message
        run_id = observation.run_id
        db.commit()
        _after_observation_terminal(db, run_id)
        return MolizhishuCallbackResult(outcome="failed_task", task_id=observation.id)

    if status != "completed":
        db.commit()
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=observation.id,
            message=f"unsupported status: {status or 'unknown'}",
        )

    runtime = get_runtime()
    platform = db.execute(
        select(AIPlatform).where(
            AIPlatform.platform_code == observation.platform_code,
            AIPlatform.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    model_name = _resolve_model(runtime.settings, platform) if platform else None
    try:
        platform_answer = platform_answer_from_molizhishu_result(
            result_data,
            model=model_name,
            subtask_id=provider_subtask_id,
            raw_response={"callback": payload, "result": {"data": result_data}},
        )
    except AdapterError as exc:
        return MolizhishuCallbackResult(
            outcome="invalid_payload",
            task_id=observation.id,
            message=exc.sanitized_message(),
        )

    # late recovery：轮询上限误判 failed
    recovered = (
        observation.status == "failed"
        and (attempt.error_code == ErrorCategory.PENDING.value)
        and "batch poll limit exceeded" in (attempt.error_message or "")
    )
    if observation.status not in {"running", "pending"} and not recovered:
        if observation.status == "success":
            return MolizhishuCallbackResult(outcome="duplicate", task_id=observation.id)
        # 非可恢复失败：忽略
        return MolizhishuCallbackResult(outcome="ignored", task_id=observation.id)

    snapshot = ObservationSnapshot(
        observation_id=observation.id,
        run_id=observation.run_id,
        prompt_id=observation.prompt_id,
        platform_code=observation.platform_code,
        prompt_text="",
        model_name=model_name or "",
        project_id=observation.project_id,
        collection_source=callback_run.collection_source if callback_run else "molizhishu",
        provider_mode=attempt.provider_mode,
        provider_screenshot=callback_run.provider_screenshot if callback_run else None,
        region_code=callback_run.region_code if callback_run else None,
        fact_schema_version=int(
            callback_run.fact_schema_version or CURRENT_FACT_SCHEMA_VERSION
        )
        if callback_run
        else CURRENT_FACT_SCHEMA_VERSION,
        request_id=f"observation-{observation.id}",
        reclaim=False,
        attempt_id=attempt.id,
        attempt_no=attempt.attempt_no,
    )
    if observation.status != "running":
        observation.status = "running"
    attempt.provider_task_id = provider_task_id
    attempt.provider_subtask_id = provider_subtask_id
    attempt.provider_status = "running"
    if recovered:
        attempt.error_code = None
        attempt.error_message = None
    db.flush()

    # 复用短事务写回（独立会话），先提交锁定状态
    db.commit()
    persist_observation_success(snapshot, platform_answer)
    if attempt.provider_batch_id is not None:
        batch = db.get(ProviderBatch, attempt.provider_batch_id)
        if batch is not None:
            from app.geo_monitoring.services.provider_batches import refresh_batch_counters

            refresh_batch_counters(db, batch)
            db.commit()
    return MolizhishuCallbackResult(outcome="success", task_id=observation.id)


def find_query_task_by_molizhishu_ids(
    db: Session,
    *,
    provider_task_id: str,
    provider_subtask_id: str,
) -> QueryTask | None:
    """根据模力指数 taskId/subTaskId 查找本地 QueryTask。"""
    task = db.execute(
        select(QueryTask).where(
            QueryTask.is_deleted.is_(False),
            QueryTask.provider_task_id == provider_task_id,
            QueryTask.provider_subtask_id == provider_subtask_id,
        )
    ).scalar_one_or_none()
    if task is not None:
        return task

    candidates = list(
        db.execute(
            select(QueryTask)
            .join(AIPlatform, QueryTask.platform_code == AIPlatform.platform_code)
            .where(
                QueryTask.is_deleted.is_(False),
                AIPlatform.adapter_type == "molizhishu",
                AIPlatform.is_deleted.is_(False),
                QueryTask.provider_task_id == provider_task_id,
            )
        )
        .scalars()
        .all()
    )
    for candidate in candidates:
        request_json = candidate.request_json or {}
        subtask_id = request_json.get("molizhishu_subtask_id")
        if candidate.provider_subtask_id == provider_subtask_id or (
            isinstance(subtask_id, str) and subtask_id.strip() == provider_subtask_id
        ):
            return candidate

    candidates = list(
        db.execute(
            select(QueryTask)
            .join(AIPlatform, QueryTask.platform_code == AIPlatform.platform_code)
            .where(
                QueryTask.is_deleted.is_(False),
                AIPlatform.adapter_type == "molizhishu",
                AIPlatform.is_deleted.is_(False),
                QueryTask.provider_task_id.is_(None),
                QueryTask.status.notin_(tuple(TERMINAL_TASK_STATUSES)),
            )
        )
        .scalars()
        .all()
    )
    for candidate in candidates:
        request_json = candidate.request_json or {}
        task_id = request_json.get("molizhishu_task_id")
        subtask_id = request_json.get("molizhishu_subtask_id")
        if (
            isinstance(task_id, str)
            and task_id.strip() == provider_task_id
            and isinstance(subtask_id, str)
            and subtask_id.strip() == provider_subtask_id
        ):
            return candidate
    return None


def _build_snapshot_for_task(
    db: Session,
    runtime: CollectionRuntime,
    task: QueryTask,
) -> TaskSnapshot | None:
    run = db.execute(
        select(MonitorRun).where(
            MonitorRun.id == task.run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    prompt = db.execute(
        select(Prompt).where(
            Prompt.id == task.prompt_id,
            Prompt.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    platform = db.execute(
        select(AIPlatform).where(
            AIPlatform.platform_code == task.platform_code,
            AIPlatform.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if run is None or prompt is None or platform is None:
        return None
    return TaskSnapshot(
        task_id=task.id,
        run_id=task.run_id,
        prompt_id=task.prompt_id,
        platform_code=task.platform_code,
        idempotency_key=task.idempotency_key,
        prompt_text=prompt.prompt_text,
        model_name=_resolve_model(runtime.settings, platform),
        project_id=run.project_id,
        collection_source=run.collection_source,
        provider_mode=_resolve_provider_mode(run, platform),
        provider_screenshot=run.provider_screenshot,
        region_code=run.region_code,
        aidso_thinking_enabled=_resolve_aidso_thinking_enabled(run, task.platform_code),
        request_json=task.request_json,
        reclaim=False,
        provider_callback_url=run.provider_callback_url,
    )


def _aggregate_molizhishu_callback_outcomes(
    outcomes: list[MolizhishuCallbackResult],
) -> MolizhishuCallbackResult:
    if not outcomes:
        return MolizhishuCallbackResult(outcome="ignored")
    if any(item.outcome == "processed" for item in outcomes):
        task_id = next(
            item.task_id for item in outcomes if item.outcome == "processed"
        )
        return MolizhishuCallbackResult(outcome="processed", task_id=task_id)
    if any(item.outcome == "failed_task" for item in outcomes):
        task_id = next(
            item.task_id for item in outcomes if item.outcome == "failed_task"
        )
        return MolizhishuCallbackResult(outcome="failed_task", task_id=task_id)
    if all(item.outcome == "duplicate" for item in outcomes):
        return MolizhishuCallbackResult(
            outcome="duplicate",
            task_id=outcomes[0].task_id,
        )
    if all(item.outcome == "ignored" for item in outcomes):
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=outcomes[0].task_id,
        )
    return MolizhishuCallbackResult(
        outcome="ignored",
        task_id=outcomes[0].task_id,
        message="batch callback mixed outcomes",
    )


def _dispatch_molizhishu_batch_callback(
    db: Session,
    payload: dict[str, Any],
    *,
    provider_task_id: str,
    subtask_list: list[dict[str, Any]],
) -> MolizhishuCallbackResult:
    """处理 batch 形态 callback：按 subTaskList 逐条复用单任务入库逻辑。"""
    from app.geo_monitoring.services.provider_batches import refresh_batch_counters

    batch = batch_repo.get_by_provider_task_id(db, provider_task_id)
    if batch is not None:
        batch.raw_result_json = {"callback": payload}
        db.flush()

    outcomes: list[MolizhishuCallbackResult] = []
    for subtask_data in subtask_list:
        subtask_id = subtask_data.get("subTaskId")
        if not isinstance(subtask_id, str) or not subtask_id.strip():
            continue
        synthetic_payload = {
            **subtask_data,
            "taskId": provider_task_id,
            "subTaskId": subtask_id.strip(),
        }
        outcomes.append(
            _handle_molizhishu_single_subtask_callback(db, synthetic_payload)
        )

    if batch is not None:
        refresh_batch_counters(db, batch)
        if batch.status in TERMINAL_BATCH_STATUSES and batch.completed_at is None:
            batch.completed_at = now_store()
        db.commit()

    return _aggregate_molizhishu_callback_outcomes(outcomes)


def _task_provider_subtask_id(task: QueryTask) -> str | None:
    """读取任务的 provider subtask id（优先结构化字段，回退 request_json）。"""
    sub = task.provider_subtask_id
    if isinstance(sub, str) and sub.strip():
        return sub.strip()
    request_json = task.request_json or {}
    fallback = request_json.get("molizhishu_subtask_id")
    if isinstance(fallback, str) and fallback.strip():
        return fallback.strip()
    return None


def _is_poll_limit_failed_task(task: QueryTask, provider_subtask_id: str) -> bool:
    """任务是否为「轮询上限误判 failed、可由晚到结果恢复」的目标。

    判据：status==failed、error_code==pending、error_message 含 'batch poll limit
    exceeded'、且 provider_subtask_id 与命中的子任务一致。满足时晚到结果（callback/
    repair）可将其恢复为 success 并回填 Answer。
    """
    if task.status != "failed":
        return False
    if task.error_code != ErrorCategory.PENDING.value:
        return False
    if "batch poll limit exceeded" not in (task.error_message or ""):
        return False
    return _task_provider_subtask_id(task) == provider_subtask_id


def _reset_task_for_late_result_recovery(task: QueryTask) -> None:
    """把因轮询上限误判 failed 的任务重置为可重新写入答案的状态。

    清理 pending/failed 错误字段并回到 running，使幂等写入 ``_write_platform_answer_to_session``
    能正常落 Answer 并标 success；调用方负责后续 refresh_run_aggregation 与按需重算触发。
    """
    now = now_store()
    task.status = "running"
    task.error_code = None
    task.error_message = None
    task.last_error_code = None
    task.last_error_message = None
    task.completed_at = None
    task.finished_at = None
    if task.started_at is None:
        task.started_at = now


def _handle_molizhishu_single_subtask_callback(
    db: Session,
    payload: dict[str, Any],
) -> MolizhishuCallbackResult:
    """处理单条 subTask callback：先 Attempt 再 legacy QueryTask。"""
    from app.geo_monitoring.adapters.molizhishu import parse_molizhishu_callback_payload

    try:
        provider_task_id, provider_subtask_id, result_data = (
            parse_molizhishu_callback_payload(payload)
        )
    except ValueError as exc:
        logger.warning("molizhishu callback invalid payload: %s", exc)
        return MolizhishuCallbackResult(outcome="invalid_payload", message=str(exc))

    provider_mode = None
    if isinstance(result_data, dict):
        mode_value = result_data.get("mode") or result_data.get("providerMode")
        if isinstance(mode_value, str) and mode_value.strip():
            provider_mode = mode_value.strip()

    try:
        resolved = resolve_provider_target(
            db,
            provider_task_id=provider_task_id,
            provider_subtask_id=provider_subtask_id,
            provider_mode=provider_mode,
        )
    except ValueError as exc:
        logger.warning("molizhishu callback ambiguous attempt: %s", exc)
        return MolizhishuCallbackResult(outcome="invalid_payload", message=str(exc))

    if resolved is None:
        logger.warning(
            "molizhishu callback task not found task_id=%s subtask_id=%s",
            provider_task_id,
            provider_subtask_id,
        )
        return MolizhishuCallbackResult(outcome="task_not_found")
    return route_provider_result(db, resolved, payload)


def _handle_molizhishu_legacy_query_task_callback(
    db: Session,
    payload: dict[str, Any],
) -> MolizhishuCallbackResult:
    """处理单条 subTask callback（供 batch dispatch 与 HTTP 入口复用）。"""
    from app.geo_monitoring.adapters.molizhishu import (
        _PENDING_STATUSES,
        _TERMINAL_FAILURE_STATUSES,
        molizhishu_callback_result_status,
        parse_molizhishu_callback_payload,
        platform_answer_from_molizhishu_result,
    )

    runtime = get_runtime()
    try:
        provider_task_id, provider_subtask_id, result_data = (
            parse_molizhishu_callback_payload(payload)
        )
    except ValueError as exc:
        logger.warning("molizhishu callback invalid payload: %s", exc)
        return MolizhishuCallbackResult(outcome="invalid_payload", message=str(exc))

    task = find_query_task_by_molizhishu_ids(
        db,
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
    )
    if task is None:
        logger.warning(
            "molizhishu callback task not found task_id=%s subtask_id=%s",
            provider_task_id,
            provider_subtask_id,
        )
        return MolizhishuCallbackResult(outcome="task_not_found")

    locked_task = db.execute(
        select(QueryTask)
        .where(QueryTask.id == task.id, QueryTask.is_deleted.is_(False))
        .with_for_update()
    ).scalar_one_or_none()
    if locked_task is None:
        return MolizhishuCallbackResult(outcome="task_not_found")

    # run 已软删除（如停止监测后）：late callback 仅记录，不恢复任务、不写答案、
    # 不触发 run 聚合与分析入队。assigned 子任务可能仍在第三方完成并计费，但本地流程不再推进。
    callback_run = db.get(MonitorRun, locked_task.run_id)
    if callback_run is None or callback_run.is_deleted:
        logger.info(
            "molizhishu callback ignored run soft-deleted run_id=%s task_id=%s subtask_id=%s",
            locked_task.run_id,
            provider_task_id,
            provider_subtask_id,
        )
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=locked_task.id,
            message="run soft deleted",
        )

    if answer_repo.get_by_task_id(db, locked_task.id) is not None:
        was_success = locked_task.status == "success"
        _mark_task_success_if_needed(db, locked_task)
        db.commit()
        if not was_success:
            _after_task_terminal(db, locked_task.run_id)
        logger.info(
            "molizhishu callback duplicate task_id=%s subtask_id=%s query_task_id=%s",
            provider_task_id,
            provider_subtask_id,
            locked_task.id,
        )
        return MolizhishuCallbackResult(outcome="duplicate", task_id=locked_task.id)

    status = molizhishu_callback_result_status(result_data)
    if status in _PENDING_STATUSES:
        request_json = dict(locked_task.request_json or {})
        request_json.update(
            {
                "molizhishu_task_id": provider_task_id,
                "molizhishu_subtask_id": provider_subtask_id,
                "molizhishu_status": status,
            }
        )
        locked_task.request_json = request_json
        _sync_molizhishu_provider_fields_from_request_json(
            locked_task,
            metadata={
                "molizhishu_task_id": provider_task_id,
                "molizhishu_subtask_id": provider_subtask_id,
                "molizhishu_status": status,
            },
        )
        db.commit()
        return MolizhishuCallbackResult(outcome="ignored", task_id=locked_task.id)

    snapshot = _build_snapshot_for_task(db, runtime, locked_task)
    if snapshot is None:
        db.rollback()
        return MolizhishuCallbackResult(
            outcome="task_not_found", task_id=locked_task.id
        )

    if status in _TERMINAL_FAILURE_STATUSES or status == "stopped":
        now = now_store()
        error_message = str(result_data.get("errorMessage") or f"status={status}")
        callback_metadata = {
            "molizhishu_task_id": provider_task_id,
            "molizhishu_subtask_id": provider_subtask_id,
            "molizhishu_status": status,
        }
        request_json = dict(locked_task.request_json or {})
        request_json.update(callback_metadata)
        locked_task.request_json = request_json
        _sync_molizhishu_provider_fields_from_request_json(
            locked_task,
            metadata=callback_metadata,
        )
        if status == "stopped":
            _mark_task_cancelled(db, locked_task, now)
        else:
            _mark_task_failed(
                db,
                locked_task,
                now,
                error_code=ErrorCategory.INVALID_REQUEST.value,
                error_message=error_message,
                provider_error_message=error_message,
            )
        locked_task.provider_result_json = result_data
        run_id = locked_task.run_id
        db.commit()
        _refresh_provider_batch_after_task(db, locked_task)
        _after_task_terminal(db, run_id)
        return MolizhishuCallbackResult(outcome="failed_task", task_id=locked_task.id)

    if status != "completed":
        db.commit()
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=locked_task.id,
            message=f"unsupported status: {status or 'unknown'}",
        )

    try:
        platform_answer = platform_answer_from_molizhishu_result(
            result_data,
            model=snapshot.model_name,
            subtask_id=provider_subtask_id,
            raw_response={"callback": payload, "result": {"data": result_data}},
        )
    except AdapterError as exc:
        logger.warning(
            "molizhishu callback normalize failed task_id=%s subtask_id=%s message=%s",
            provider_task_id,
            provider_subtask_id,
            exc.sanitized_message(),
        )
        db.rollback()
        return MolizhishuCallbackResult(
            outcome="invalid_payload",
            task_id=locked_task.id,
            message=exc.sanitized_message(),
        )

    request_json = dict(locked_task.request_json or {})
    request_json.update(
        {
            "molizhishu_task_id": provider_task_id,
            "molizhishu_subtask_id": provider_subtask_id,
            "molizhishu_status": status,
        }
    )
    locked_task.request_json = request_json
    locked_task.provider_task_id = provider_task_id
    locked_task.provider_subtask_id = provider_subtask_id

    # 晚到结果恢复：若任务因轮询上限被误判 failed（且 subtask 匹配），先记录恢复前的
    # run 状态，再把任务重置为可写入状态，交由下方幂等写入回填 Answer 并标 success。
    pre_recovery_run = db.get(MonitorRun, snapshot.run_id)
    pre_recovery_status = pre_recovery_run.status if pre_recovery_run else None
    recovered_from_poll_limit = _is_poll_limit_failed_task(
        locked_task, provider_subtask_id
    )
    if recovered_from_poll_limit:
        _reset_task_for_late_result_recovery(locked_task)

    try:
        created = _write_platform_answer_to_session(
            db,
            snapshot,
            platform_answer,
            require_running=False,
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = answer_repo.get_by_task_id(db, task.id)
        if existing is None:
            raise
        locked_task = db.get(QueryTask, task.id)
        if locked_task is not None:
            _mark_task_success_if_needed(
                db,
                locked_task,
                platform_answer=platform_answer,
                snapshot=snapshot,
            )
            db.commit()
        created = False

    _refresh_provider_batch_after_task(db, locked_task)
    _after_task_terminal(db, snapshot.run_id)
    # 仅当恢复前 run 早已终态（首次过渡不会再触发分析）时，才 force 重算刷新洞察；
    # run 仍在采集中时由上方 _after_task_terminal 的自然终态过渡负责入队分析。
    if recovered_from_poll_limit:
        from app.geo_monitoring.services.runs import (
            RUN_TERMINAL_STATUSES,
            retrigger_run_analysis_after_recovery,
        )

        if pre_recovery_status in RUN_TERMINAL_STATUSES:
            retrigger_run_analysis_after_recovery(db, snapshot.run_id)
    outcome = "processed" if created else "duplicate"
    logger.info(
        "molizhishu callback %s task_id=%s subtask_id=%s query_task_id=%s",
        outcome,
        provider_task_id,
        provider_subtask_id,
        locked_task.id,
    )
    return MolizhishuCallbackResult(outcome=outcome, task_id=locked_task.id)


def handle_molizhishu_callback(
    db: Session,
    payload: dict[str, Any],
) -> MolizhishuCallbackResult:
    """处理模力指数完成回调，与轮询共用归一化与入库逻辑。"""
    from app.geo_monitoring.adapters.molizhishu import (
        try_parse_molizhishu_batch_callback_payload,
    )

    batch_parsed = try_parse_molizhishu_batch_callback_payload(payload)
    if batch_parsed is not None:
        provider_task_id, subtask_list = batch_parsed
        return _dispatch_molizhishu_batch_callback(
            db,
            payload,
            provider_task_id=provider_task_id,
            subtask_list=subtask_list,
        )
    return _handle_molizhishu_single_subtask_callback(db, payload)


# 将 QueryTask 标记为 cancelled
def _mark_task_cancelled(db: Session, task: QueryTask, now: datetime) -> None:
    task.status = "cancelled"
    task.completed_at = now
    task.finished_at = now


async def _stop_single_molizhishu_provider_task(
    run_id: int,
    task_id: str,
    subtask_ids: list[str | None],
    *,
    adapter: Any,
    credential: Any,
    platform_code: str,
    runtime: CollectionRuntime,
) -> bool:
    for subtask_id in subtask_ids:
        logger.info(
            "molizhishu stop requested run_id=%s task_id=%s subtask_id=%s",
            run_id,
            task_id,
            subtask_id,
        )
    try:
        await adapter.stop_task(task_id, credential=credential)
        await runtime.key_pool.report_success(
            credential.fingerprint, platform_code=platform_code
        )
        return True
    except AdapterError as exc:
        await runtime.key_pool.report_failure(
            credential.fingerprint,
            exc,
            platform_code=platform_code,
        )
        logger.warning(
            "molizhishu stop failed run_id=%s task_id=%s category=%s message=%s",
            run_id,
            task_id,
            exc.category.value,
            exc.sanitized_message(),
        )
        return False


async def _stop_molizhishu_provider_tasks_async(
    run_id: int,
    task_subtasks: dict[str, list[str | None]],
) -> int:
    runtime = get_runtime()
    from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter

    platform_code = None
    adapter = None
    for registered_code in runtime.adapter_registry.registered_codes():
        candidate = runtime.adapter_registry.get(registered_code)
        if isinstance(candidate, MolizhishuAdapter):
            platform_code = registered_code
            adapter = candidate
            break
    if platform_code is None or adapter is None:
        logger.warning(
            "molizhishu stop skipped run_id=%s: adapter unavailable",
            run_id,
        )
        return 0
    try:
        credential = await runtime.key_pool.acquire(platform_code)
    except NoAvailableCredentialError:
        logger.warning(
            "molizhishu stop skipped run_id=%s: no credential available",
            run_id,
        )
        return 0

    results = await asyncio.gather(
        *[
            _stop_single_molizhishu_provider_task(
                run_id,
                task_id,
                subtask_ids,
                adapter=adapter,
                credential=credential,
                platform_code=platform_code,
                runtime=runtime,
            )
            for task_id, subtask_ids in sorted(task_subtasks.items())
        ]
    )
    return sum(1 for succeeded in results if succeeded)


def collect_molizhishu_provider_stop_targets(
    db: Session, run_id: int
) -> dict[str, list[str | None]]:
    """收集取消前需要 provider stop 的唯一 taskId（仅未终态且已有 provider_task_id）。"""
    from app.geo_monitoring.repositories import runs as run_repo

    run = run_repo.get_by_id(db, run_id)
    if run is None or run.collection_source != "molizhishu":
        return {}

    rows = db.execute(
        select(QueryTask.provider_task_id, QueryTask.provider_subtask_id).where(
            QueryTask.run_id == run_id,
            QueryTask.status.in_(CLAIMABLE_TASK_STATUSES),
            QueryTask.provider_task_id.isnot(None),
            QueryTask.is_deleted.is_(False),
        )
    ).all()

    task_subtasks: dict[str, list[str | None]] = {}
    for task_id, subtask_id in rows:
        if not isinstance(task_id, str) or not task_id.strip():
            continue
        normalized_task_id = task_id.strip()
        task_subtasks.setdefault(normalized_task_id, []).append(subtask_id)
    return task_subtasks


def collect_molizhishu_run_stop_targets(
    db: Session, run_id: int
) -> dict[str, list[str | None]]:
    """收集停止监测需要 provider stop 的唯一 taskId。

    优先覆盖 ``ProviderBatch.provider_task_id``（生产批量提交的主任务），同时兼容
    ``QueryTask.provider_task_id``；按 taskId 去重，同一 taskId 后续只 stop 一次
    （由 ``_stop_molizhishu_provider_tasks_async`` 的 dict 天然保证）。
    仅读 DB，不在事务内做外部 HTTP。
    """
    from app.geo_monitoring.repositories import runs as run_repo

    run = run_repo.get_by_id(db, run_id)
    if run is None or run.collection_source != "molizhishu":
        return {}

    task_subtasks: dict[str, list[str | None]] = {}

    # 1) ProviderBatch.provider_task_id（非终态批，批量提交的主任务）
    batch_rows = db.execute(
        select(ProviderBatch.provider_task_id).where(
            ProviderBatch.run_id == run_id,
            ProviderBatch.provider_name == "molizhishu",
            ProviderBatch.provider_task_id.isnot(None),
            ProviderBatch.status.notin_(TERMINAL_BATCH_STATUSES),
            ProviderBatch.is_deleted.is_(False),
        )
    ).all()
    for (task_id,) in batch_rows:
        if isinstance(task_id, str) and task_id.strip():
            task_subtasks.setdefault(task_id.strip(), [])

    # 2) QueryTask.provider_task_id（非终态任务，与 cancel 同口径）
    task_rows = db.execute(
        select(QueryTask.provider_task_id, QueryTask.provider_subtask_id).where(
            QueryTask.run_id == run_id,
            QueryTask.status.in_(CLAIMABLE_TASK_STATUSES),
            QueryTask.provider_task_id.isnot(None),
            QueryTask.is_deleted.is_(False),
        )
    ).all()
    for task_id, subtask_id in task_rows:
        if isinstance(task_id, str) and task_id.strip():
            task_subtasks.setdefault(task_id.strip(), []).append(subtask_id)

    # 3) CollectionAttempt.provider_task_id（新 schema Observation 路径）
    attempt_rows = db.execute(
        select(
            CollectionAttempt.provider_task_id,
            CollectionAttempt.provider_subtask_id,
        )
        .join(Observation, Observation.id == CollectionAttempt.observation_id)
        .where(
            Observation.run_id == run_id,
            Observation.status.in_(("pending", "running")),
            CollectionAttempt.provider_task_id.isnot(None),
        )
    ).all()
    for task_id, subtask_id in attempt_rows:
        if isinstance(task_id, str) and task_id.strip():
            task_subtasks.setdefault(task_id.strip(), []).append(subtask_id)

    return task_subtasks


def _refresh_run_or_compensate_provider_stop(
    db: Session, batch: ProviderBatch
) -> MonitorRun | None:
    """重新查询 run 是否仍未软删除；若已被停止监测软删除，用 ``batch.provider_task_id``
    补偿调度一次 provider stop，避免第三方任务无人停止 / 继续计费。

    覆盖 ``execute_provider_batch`` 的窄窗口：submit 已在第三方创建任务、但
    ``provider_task_id`` 尚未提交，``stop_monitoring`` 收集不到该 taskId（READ COMMITTED
    下看不到未提交数据）。此处用内存中的 taskId 直接调度 stop 兜底。返回活跃 run；
    返回 None 表示 run 已软删除（调用方应立即退出，不再回写本地数据）。
    """
    run = db.execute(
        select(MonitorRun).where(
            MonitorRun.id == batch.run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if run is None and batch.provider_task_id:
        schedule_molizhishu_provider_stop(batch.run_id, {batch.provider_task_id: []})
    return run


def stop_molizhishu_provider_tasks(
    run_id: int, task_subtasks: dict[str, list[str | None]]
) -> int:
    """对已收集的 taskId 并发调用 provider stop（供后台线程与测试使用）。"""
    if not task_subtasks:
        return 0
    if not _molizhishu_configured(get_runtime().settings):
        logger.warning(
            "molizhishu stop skipped run_id=%s: provider not configured",
            run_id,
        )
        return 0
    return asyncio.run(_stop_molizhishu_provider_tasks_async(run_id, task_subtasks))


def schedule_molizhishu_provider_stop(
    run_id: int, task_subtasks: dict[str, list[str | None]]
) -> bool:
    """后台调度 provider stop，不阻塞取消 API。"""
    import threading

    if not task_subtasks:
        return False
    thread = threading.Thread(
        target=stop_molizhishu_provider_tasks,
        args=(run_id, task_subtasks),
        name=f"molizhishu-stop-run-{run_id}",
        daemon=True,
    )
    thread.start()
    return True


def stop_molizhishu_provider_tasks_for_run(db: Session, run_id: int) -> int:
    """同步收集并 stop（保留给脚本或测试；取消 API 应使用 schedule）。"""
    task_subtasks = collect_molizhishu_provider_stop_targets(db, run_id)
    return stop_molizhishu_provider_tasks(run_id, task_subtasks)


# 加载项目活跃品牌及按品牌分组的启用别名
def _load_project_brands(
    db: Session,
    project_id: int,
) -> tuple[list[Brand], dict[int, list[BrandAlias]]]:
    brands = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.status == "active",
                Brand.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    if not brands:
        return [], {}

    brand_ids = [brand.id for brand in brands]
    aliases = list(
        db.execute(
            select(BrandAlias).where(
                BrandAlias.brand_id.in_(brand_ids),
                BrandAlias.enabled.is_(True),
                BrandAlias.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    aliases_by_brand: dict[int, list[BrandAlias]] = {
        brand_id: [] for brand_id in brand_ids
    }
    for alias in aliases:
        aliases_by_brand.setdefault(alias.brand_id, []).append(alias)
    return brands, aliases_by_brand


# 解析平台实际使用的模型名（平台配置或环境变量）
def _resolve_model(runtime_settings: Settings, platform: AIPlatform) -> str:
    if platform.model_name:
        return platform.model_name
    prefix = platform.platform_code.upper()
    return str(getattr(runtime_settings, f"{prefix}_MODEL", "") or "")


# 规范化引用 URL（小写 scheme/host、去除默认端口与 fragment）
def normalize_citation_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url.strip())
    if not parsed.scheme or not parsed.netloc:
        return url.strip()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is not None:
        if (parsed.scheme == "http" and port == 80) or (
            parsed.scheme == "https" and port == 443
        ):
            port = None
    netloc = host if port is None else f"{host}:{port}"
    return urlunparse(
        (
            parsed.scheme.lower(),
            netloc,
            parsed.path or "",
            parsed.params,
            parsed.query,
            "",
        )
    )


# 从 URL 提取小写域名
def extract_domain(url: str | None) -> str | None:
    if not url:
        return None
    host = urlparse(url).hostname
    from app.geo_monitoring.analysis.sources import normalize_domain

    return normalize_domain(host)


# 将 datetime 统一转为 UTC aware（读取存储时间时使用）
def _as_utc(value: datetime) -> datetime:
    return as_utc(value)
