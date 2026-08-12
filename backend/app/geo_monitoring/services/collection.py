"""采集队列编排与 Observation 执行服务。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import as_utc, now_store
from app.geo_monitoring.adapters.base import PlatformAnswer, PlatformQuery
from app.geo_monitoring.adapters.errors import (
    AdapterError,
    ErrorCategory,
    NoAvailableCredentialError,
    sanitize_message,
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
    MonitorRun,
    Prompt,
    ProviderBatch,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CollectionAttempt,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.repositories import provider_batches as batch_repo
from app.geo_monitoring.services.brand_matcher import (
    normalize_answer_text,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.platforms import (
    AIDSO_PLATFORM_MAPPINGS,
    MOLIZHISHU_PLATFORM_MAPPINGS,
    serialize_molizhishu_platform_mapping,
)

logger = logging.getLogger(__name__)

TERMINAL_TASK_STATUSES = frozenset({"success", "failed", "cancelled"})
_KEY_POOL_REDIS_UNSET = object()
_OFFICIAL_API_KEY_PLATFORM_PREFIXES: tuple[tuple[str, str], ...] = (
    ("doubao", "DOUBAO"),
    ("qwen", "QWEN"),
    ("deepseek", "DEEPSEEK"),
    ("kimi", "KIMI"),
)


@dataclass(frozen=True)
class ProviderBatchExecutionResult:
    should_retry: bool = False
    retry_delay_seconds: int | None = None


@dataclass(frozen=True)
class ResolvedProviderTarget:
    """Provider 回调/轮询解析后的目标：Observation。"""

    provider_task_id: str
    provider_subtask_id: str
    provider_mode: str | None = None
    observation_id: int | None = None
    attempt_id: int | None = None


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


def _run_accepts_collection_writes(
    run: MonitorRun | None, *, allow_finalized_backfill: bool = False
) -> bool:
    """Return whether a locked Run still accepts collection-side mutations."""
    backfill_runtime = (
        (run.result_json or {}).get("collection_backfill_runtime")
        if run is not None
        else None
    )
    finalized_backfill_active = bool(
        allow_finalized_backfill
        and isinstance(backfill_runtime, dict)
        and backfill_runtime.get("status") == "running"
    )
    return bool(
        run is not None
        and not run.is_deleted
        and run.status != "cancelled"
        and (run.workflow_finalized_at is None or finalized_backfill_active)
    )


def _lock_run_for_collection_write(
    db: Session,
    run_id: int,
    *,
    allow_cancelled_claim: bool = False,
    allow_finalized_backfill: bool = False,
) -> MonitorRun | None:
    run = db.execute(
        select(MonitorRun)
        .where(MonitorRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if _run_accepts_collection_writes(
        run, allow_finalized_backfill=allow_finalized_backfill
    ) or (
        allow_cancelled_claim
        and run is not None
        and not run.is_deleted
        and run.status == "cancelled"
        and run.workflow_finalized_at is None
    ):
        return run
    logger.info(
        "collection write ignored after run barrier run_id=%s",
        run_id,
    )
    return None


def _lock_observation_write_context(
    db: Session,
    observation_id: int,
    *,
    allow_cancelled_run: bool = False,
    allow_finalized_backfill: bool = False,
) -> tuple[MonitorRun, Observation] | None:
    """Lock Run before Observation; claim may enter only to persist cancellation."""
    run_id = db.scalar(
        select(Observation.run_id).where(Observation.id == observation_id)
    )
    if run_id is None:
        return None
    run = _lock_run_for_collection_write(
        db,
        int(run_id),
        allow_cancelled_claim=allow_cancelled_run,
        allow_finalized_backfill=allow_finalized_backfill,
    )
    if run is None:
        return None
    observation = db.execute(
        select(Observation)
        .where(
            Observation.id == observation_id,
            Observation.run_id == run.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if observation is None:
        return None
    return run, observation


def _lock_batch_write_context(
    db: Session,
    batch_id: int,
    *,
    allow_finalized_backfill: bool = False,
) -> tuple[MonitorRun, ProviderBatch] | None:
    """Discover ownership, then lock Run before the mutable ProviderBatch."""
    run_id = db.scalar(
        select(ProviderBatch.run_id).where(
            ProviderBatch.id == batch_id,
            ProviderBatch.is_deleted.is_(False),
        )
    )
    if run_id is None:
        return None
    run = _lock_run_for_collection_write(
        db, int(run_id), allow_finalized_backfill=allow_finalized_backfill
    )
    if run is None:
        return None
    batch = db.execute(
        select(ProviderBatch)
        .where(
            ProviderBatch.id == batch_id,
            ProviderBatch.run_id == run.id,
            ProviderBatch.is_deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if batch is None:
        return None
    return run, batch


def _lock_batch_collection_graph(
    db: Session,
    batch_id: int,
) -> tuple[
    MonitorRun,
    ProviderBatch,
    list[CollectionAttempt],
    dict[int, Observation],
] | None:
    """Lock Run, Batch, Observations, then Attempts for one batch mutation."""
    context = _lock_batch_write_context(db, batch_id)
    if context is None:
        return None
    run, batch = context
    attempt_refs = list(
        db.execute(
            select(CollectionAttempt.id, CollectionAttempt.observation_id)
            .where(CollectionAttempt.provider_batch_id == batch.id)
            .order_by(CollectionAttempt.observation_id, CollectionAttempt.id)
        ).all()
    )
    observation_ids = sorted({int(row.observation_id) for row in attempt_refs})
    observations = list(
        db.execute(
            select(Observation)
            .where(
                Observation.id.in_(observation_ids),
                Observation.run_id == run.id,
            )
            .order_by(Observation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    ) if observation_ids else []
    observation_by_id = {item.id: item for item in observations}
    attempts = list(
        db.execute(
            select(CollectionAttempt)
            .where(CollectionAttempt.provider_batch_id == batch.id)
            .order_by(CollectionAttempt.observation_id, CollectionAttempt.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    attempts = [
        attempt
        for attempt in attempts
        if attempt.observation_id in observation_by_id
    ]
    return run, batch, attempts, observation_by_id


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


def _fail_run_missing_provider_batch(db: Session, run_id: int, reason: str) -> None:
    """ProviderBatch 开启但无法创建 batch 时，明确失败 Run 与 pending Observation。"""
    now = now_store()
    run = _lock_run_for_collection_write(db, run_id)
    if run is None:
        db.rollback()
        return
    observations = list(
        db.execute(
            select(Observation)
            .where(
                Observation.run_id == run_id,
                Observation.status.in_(("pending", "running")),
            )
            .order_by(Observation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    for observation in observations:
        observation.status = "failed"
        observation.is_valid = False
        observation.invalid_reason = reason
    run.status = "failed"
    run.collection_status = "failed"
    run.error_summary = reason
    run.completed_at = now
    run.finished_at = now
    db.commit()
    _after_observation_terminal(db, run_id)


def _enqueue_run_provider_batches(run_id: int, *, db: Session | None = None) -> int:
    runtime = get_runtime()
    batch_ids: list[int] = []
    owns_session = db is None
    if owns_session:
        db = runtime.session_factory()

    try:
        batches = batch_repo.list_by_run_id(db, run_id)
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




def enqueue_run_observations(run_id: int, *, db: Session | None = None) -> int:
    """将 pending Observation 入队；molizhishu + ProviderBatch 走 batch actor。"""
    runtime = get_runtime()
    owns_session = db is None
    if owns_session:
        db = runtime.session_factory()

    try:
        run = _lock_run_for_collection_write(db, run_id)
        if run is None:
            db.rollback()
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
        # Release the Run lock before broker dispatch.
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
        context = _lock_observation_write_context(
            db,
            observation_id,
            allow_cancelled_run=True,
        )
        if context is None:
            return None
        run, observation = context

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
) -> CollectionAttempt | None:
    """短事务写入新 CollectionAttempt（12 位号段 ID）。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        context = _lock_observation_write_context(db, snapshot.observation_id)
        if context is None:
            return None
        run, observation = context
        if run.id != snapshot.run_id or observation.status != "running":
            return None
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
    *,
    allow_finalized_backfill: bool = False,
) -> bool:
    """短事务写回 Observation 成功结果与 Attempt 终态。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        context = _lock_observation_write_context(
            db,
            snapshot.observation_id,
            allow_finalized_backfill=allow_finalized_backfill,
        )
        if context is None:
            return False
        run, observation = context
        if run.id != snapshot.run_id or observation.status != "running":
            return False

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
            attempt = db.execute(
                select(CollectionAttempt)
                .where(
                    CollectionAttempt.id == snapshot.attempt_id,
                    CollectionAttempt.observation_id == observation.id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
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
                match_key = build_citation_url_match_key(normalized_url)
                db.add(
                    ObservationCitation(
                        id=citation_id,
                        observation_id=observation.id,
                        citation_no=citation_no,
                        title=citation.get("title"),
                        url=normalized_url,
                        domain=extract_domain(normalized_url),
                        normalized_url=(
                            match_key.normalized_url if match_key else normalized_url
                        ),
                        normalized_domain=extract_domain(normalized_url),
                        url_match_version=match_key.version if match_key else None,
                        url_match_hash=match_key.sha256 if match_key else None,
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
        return True
    finally:
        db.close()


def persist_observation_failure(
    snapshot: ObservationSnapshot,
    error: CollectionError,
) -> bool:
    """短事务写回 Observation 失败与 Attempt 错误。"""
    runtime = get_runtime()
    now = now_store()
    db = runtime.session_factory()
    try:
        context = _lock_observation_write_context(db, snapshot.observation_id)
        if context is None:
            return False
        run, observation = context
        if run.id != snapshot.run_id:
            return False
        if observation.status not in {"running", "pending"}:
            return False

        observation.status = "failed"
        observation.is_valid = False
        if not observation.invalid_reason:
            observation.invalid_reason = error.error_code

        if snapshot.attempt_id is not None:
            attempt = db.execute(
                select(CollectionAttempt)
                .where(
                    CollectionAttempt.id == snapshot.attempt_id,
                    CollectionAttempt.observation_id == observation.id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if attempt is not None:
                attempt.provider_status = "failed"
                attempt.error_code = error.error_code
                attempt.error_message = error.message
                attempt.response_http_status = error.status_code
                attempt.finished_at = now

        run_id = observation.run_id
        db.commit()
        _after_observation_terminal(db, run_id)
        return True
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
    if attempt is None:
        return ObservationExecutionResult(outcome="ignored")
    snapshot = replace(snapshot, attempt_id=attempt.id, attempt_no=attempt.attempt_no)

    try:
        answer = await collect_platform_answer_for_observation(snapshot)
    except Exception as exc:
        persisted = persist_observation_failure(snapshot, normalize_collection_error(exc))
        return ObservationExecutionResult(
            outcome="failed" if persisted else "ignored"
        )

    persisted = persist_observation_success(snapshot, answer)
    return ObservationExecutionResult(outcome="success" if persisted else "ignored")


def _after_observation_terminal(db: Session, run_id: int) -> None:
    from app.geo_monitoring.services.runs import on_observation_terminal

    on_observation_terminal(db, run_id)


async def execute_provider_batch(batch_id: int) -> ProviderBatchExecutionResult:
    """执行 ProviderBatch：合并提交、轮询子任务并回写 Observation + Attempt。"""
    runtime = get_runtime()
    db = runtime.session_factory()
    try:
        graph = _lock_batch_collection_graph(db, batch_id)
        if graph is None:
            return ProviderBatchExecutionResult()
        run, batch, attempts, observation_by_id = graph
        if batch.status in TERMINAL_BATCH_STATUSES:
            return ProviderBatchExecutionResult()

        return await _execute_observation_provider_batch(
            db,
            runtime,
            batch,
            run,
            locked_attempts=attempts,
            locked_observations=observation_by_id,
        )
    finally:
        db.close()


async def _execute_observation_provider_batch(
    db: Session,
    runtime: CollectionRuntime,
    batch: ProviderBatch,
    run: MonitorRun,
    *,
    locked_attempts: list[CollectionAttempt] | None = None,
    locked_observations: dict[int, Observation] | None = None,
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

    attempts = (
        locked_attempts
        if locked_attempts is not None
        else list_attempts_for_batch(db, batch.id)
    )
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
    # Key-pool acquisition may touch Redis. Release all row locks first;
    # every subsequent local write reacquires the same Run-first graph.
    db.commit()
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
            graph = _lock_batch_collection_graph(db, batch_id)
            if graph is None:
                db.rollback()
                run_state = db.execute(
                    select(MonitorRun.is_deleted, MonitorRun.status).where(
                        MonitorRun.id == run_id
                    )
                ).one_or_none()
                db.rollback()
                if run_state is not None and (
                    bool(run_state.is_deleted) or run_state.status == "cancelled"
                ):
                    schedule_molizhishu_provider_stop(
                        run_id,
                        {provider_task_id.strip(): []},
                    )
                return ProviderBatchExecutionResult()
            run, batch, attempts, observation_by_id = graph
            attempt_by_obs = {attempt.observation_id: attempt for attempt in attempts}
            now = now_store()
            for item in items:
                attempt = attempt_by_obs.get(item.observation_id)
                observation = observation_by_id.get(item.observation_id)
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

        batch_context = _lock_batch_write_context(db, batch_id)
        if batch_context is None:
            db.rollback()
            return ProviderBatchExecutionResult()
        run, batch = batch_context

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
            graph = _lock_batch_collection_graph(db, batch_id)
            if graph is None:
                db.rollback()
                return ProviderBatchExecutionResult()
            run, batch, attempts, observation_by_id = graph
            attempt_by_obs = {attempt.observation_id: attempt for attempt in attempts}
            provider_main_status = extract_molizhishu_task_status_payload(
                status_response
            )
            if provider_main_status == "failed":
                now = now_store()
                for attempt in attempts:
                    observation = observation_by_id.get(attempt.observation_id)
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
                    observation = observation_by_id.get(attempt.observation_id)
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

        pending_any = False
        subtask_snapshots: list[dict[str, Any]] = []
        for item in items:
            attempt = attempt_by_obs.get(item.observation_id)
            observation = observation_by_id.get(item.observation_id)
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
            detached_attempt = db.get(CollectionAttempt, attempt_id)
            if detached_attempt is None:
                continue
            db.expunge(detached_attempt)
            # result HTTP 前 commit，避免未提交事务跨外部调用
            db.commit()
            try:
                platform_answer = await _fetch_molizhishu_subtask_answer_for_observation(
                    runtime,
                    snapshot=snapshot,
                    item=item,
                    attempt=detached_attempt,
                    provider_task_id=provider_task_id_for_result,
                    api_key=api_key,
                )
                if not persist_observation_success(snapshot, platform_answer):
                    return ProviderBatchExecutionResult()
                subtask_snapshots.append(
                    {
                        "observation_id": observation_id,
                        "subtask_id": detached_attempt.provider_subtask_id,
                        "status": "success",
                    }
                )
            except MolizhishuPendingError as exc:
                pending_any = True
                graph = _lock_batch_collection_graph(db, batch_id)
                if graph is None:
                    db.rollback()
                    return ProviderBatchExecutionResult()
                run, batch, attempts, observation_by_id = graph
                attempt_by_obs = {
                    item.observation_id: item for item in attempts
                }
                attempt = next((item for item in attempts if item.id == attempt_id), None)
                observation = observation_by_id.get(observation_id)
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
                db.commit()
            except AdapterError as exc:
                now = now_store()
                graph = _lock_batch_collection_graph(db, batch_id)
                if graph is None:
                    db.rollback()
                    return ProviderBatchExecutionResult()
                run, batch, attempts, observation_by_id = graph
                attempt_by_obs = {
                    item.observation_id: item for item in attempts
                }
                attempt = next((item for item in attempts if item.id == attempt_id), None)
                observation = observation_by_id.get(observation_id)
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
                db.commit()

        graph = _lock_batch_collection_graph(db, batch_id)
        if graph is None:
            db.rollback()
            return ProviderBatchExecutionResult()
        run, batch, attempts, observation_by_id = graph
        attempt_by_obs = {attempt.observation_id: attempt for attempt in attempts}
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
                if not await _final_sweep_pending_observation_subtasks(
                    db, runtime, batch, items, attempt_by_obs, api_key=api_key
                ):
                    return ProviderBatchExecutionResult()
                graph = _lock_batch_collection_graph(db, batch_id)
                if graph is None:
                    db.rollback()
                    return ProviderBatchExecutionResult()
                run, batch, attempts, observation_by_id = graph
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
        graph = _lock_batch_collection_graph(db, batch_id)
        if graph is None:
            db.rollback()
            return ProviderBatchExecutionResult()
        run, batch, attempts, observation_by_id = graph
        now = now_store()
        for attempt in attempts:
            observation = observation_by_id.get(attempt.observation_id)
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
) -> bool:
    batch_id = batch.id
    provider_task_id = batch.provider_task_id or ""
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
        detached_attempt = db.get(CollectionAttempt, attempt.id)
        if detached_attempt is None:
            continue
        db.expunge(detached_attempt)
        db.commit()
        try:
            platform_answer = await _fetch_molizhishu_subtask_answer_for_observation(
                runtime,
                snapshot=snapshot,
                item=item,
                attempt=detached_attempt,
                provider_task_id=provider_task_id,
                api_key=api_key,
            )
            if not persist_observation_success(snapshot, platform_answer):
                return False
        except MolizhishuPendingError as exc:
            graph = _lock_batch_collection_graph(db, batch_id)
            if graph is None:
                db.rollback()
                return False
            _, batch, attempts, observation_by_id = graph
            attempt_by_obs = {
                graph_attempt.observation_id: graph_attempt
                for graph_attempt in attempts
            }
            attempt = attempt_by_obs.get(item.observation_id)
            observation = observation_by_id.get(item.observation_id)
            if attempt is None or observation is None:
                db.commit()
                continue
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
            db.commit()
        except AdapterError as exc:
            graph = _lock_batch_collection_graph(db, batch_id)
            if graph is None:
                db.rollback()
                return False
            _, batch, attempts, observation_by_id = graph
            attempt_by_obs = {
                graph_attempt.observation_id: graph_attempt
                for graph_attempt in attempts
            }
            attempt = attempt_by_obs.get(item.observation_id)
            observation = observation_by_id.get(item.observation_id)
            if attempt is None or observation is None:
                db.commit()
                continue
            attempt.provider_status = "failed"
            attempt.error_code = exc.category.value
            attempt.error_message = exc.sanitized_message()
            attempt.finished_at = now
            observation.status = "failed"
            observation.is_valid = False
            observation.invalid_reason = exc.sanitized_message()
            db.commit()
    return True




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
    """按唯一 Provider key 解析 CollectionAttempt；未命中返回 None。"""
    attempt = find_attempt_by_provider_ids(
        db,
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
        provider_mode=provider_mode,
    )
    if attempt is None:
        return None
    return ResolvedProviderTarget(
        provider_task_id=provider_task_id,
        provider_subtask_id=provider_subtask_id,
        provider_mode=attempt.provider_mode or provider_mode,
        observation_id=attempt.observation_id,
        attempt_id=attempt.id,
    )


def route_provider_result(
    db: Session,
    resolved: ResolvedProviderTarget,
    payload: dict[str, Any],
    *,
    allow_finalized_backfill: bool = False,
) -> MolizhishuCallbackResult:
    assert resolved.observation_id is not None
    return apply_observation_provider_result(
        db,
        resolved,
        payload,
        allow_finalized_backfill=allow_finalized_backfill,
    )


def apply_observation_provider_result(
    db: Session,
    resolved: ResolvedProviderTarget,
    payload: dict[str, Any],
    *,
    allow_finalized_backfill: bool = False,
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

    context = _lock_observation_write_context(
        db,
        resolved.observation_id,
        allow_finalized_backfill=allow_finalized_backfill,
    )
    if context is None:
        db.rollback()
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=resolved.observation_id,
            message="run workflow finalized",
        )
    callback_run, observation = context

    if observation is None:
        return MolizhishuCallbackResult(outcome="task_not_found")

    attempt = None
    if resolved.attempt_id is not None:
        attempt = db.execute(
            select(CollectionAttempt)
            .where(
                CollectionAttempt.id == resolved.attempt_id,
                CollectionAttempt.observation_id == observation.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    if attempt is None:
        filters = []
        from app.geo_monitoring.adapters.molizhishu import (
            molizhishu_provider_lookup_filters,
        )

        filters.extend(
            molizhishu_provider_lookup_filters(
                provider_task_id=provider_task_id,
                provider_subtask_id=provider_subtask_id,
                provider_mode=resolved.provider_mode,
            )
        )
        attempts = list(
            db.execute(
                select(CollectionAttempt)
                .where(
                    *filters,
                    CollectionAttempt.observation_id == observation.id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalars()
        )
        if len(attempts) > 1:
            return MolizhishuCallbackResult(
                outcome="invalid_payload",
                message="ambiguous collection attempt match",
            )
        attempt = attempts[0] if attempts else None
    if attempt is None:
        return MolizhishuCallbackResult(outcome="task_not_found")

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
        # provider 业务失败消息可能携带 Authorization/Cookie 等敏感内容，
        # 统一脱敏后持久化，避免进入 Attempt/Observation 与 Run.error_summary（P1）
        error_message = sanitize_message(
            str(result_data.get("errorMessage") or f"status={status}")
        )
        attempt.provider_status = status
        attempt.provider_task_id = provider_task_id
        attempt.provider_subtask_id = provider_subtask_id
        # 覆盖补录场景遗留的 poll-limit 假失败标记，反映真实上游终态
        attempt.error_code = (
            ErrorCategory.CANCELLED.value
            if status == "stopped"
            else ErrorCategory.INVALID_REQUEST.value
        )
        attempt.error_message = error_message
        attempt.finished_at = now
        # 原始失败 payload 也可能携带凭证（如 errorMessage 内含 Bearer/API Key），
        # 持久化前对 errorMessage 字段脱敏，避免敏感信息落库（P1）
        sanitized_result = dict(result_data)
        raw_error = sanitized_result.get("errorMessage")
        if isinstance(raw_error, str):
            sanitized_result["errorMessage"] = sanitize_message(raw_error)
        attempt.provider_result_json = sanitized_result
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
    persisted = persist_observation_success(
        snapshot,
        platform_answer,
        allow_finalized_backfill=allow_finalized_backfill,
    )
    if not persisted:
        return MolizhishuCallbackResult(
            outcome="ignored",
            task_id=observation.id,
            message="run workflow finalized",
        )
    if attempt.provider_batch_id is not None:
        batch_context = _lock_batch_write_context(
            db,
            attempt.provider_batch_id,
            allow_finalized_backfill=allow_finalized_backfill,
        )
        if batch_context is not None:
            _, batch = batch_context
            from app.geo_monitoring.services.provider_batches import refresh_batch_counters

            refresh_batch_counters(db, batch)
            db.commit()
    return MolizhishuCallbackResult(outcome="success", task_id=observation.id)




def _aggregate_molizhishu_callback_outcomes(
    outcomes: list[MolizhishuCallbackResult],
) -> MolizhishuCallbackResult:
    if not outcomes:
        return MolizhishuCallbackResult(outcome="ignored")
    if any(item.outcome == "success" for item in outcomes):
        task_id = next(
            item.task_id for item in outcomes if item.outcome == "success"
        )
        return MolizhishuCallbackResult(outcome="success", task_id=task_id)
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
    allow_finalized_backfill: bool = False,
) -> MolizhishuCallbackResult:
    """处理 batch 形态 callback：按 subTaskList 逐条复用单任务入库逻辑。"""
    from app.geo_monitoring.services.provider_batches import refresh_batch_counters

    batch = batch_repo.get_by_provider_task_id(db, provider_task_id)
    batch_id = batch.id if batch is not None else None
    if batch_id is not None:
        batch_context = _lock_batch_write_context(
            db, batch_id, allow_finalized_backfill=allow_finalized_backfill
        )
        if batch_context is None:
            db.rollback()
            return MolizhishuCallbackResult(
                outcome="ignored",
                message="run workflow finalized",
            )
        _, batch = batch_context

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
            _handle_molizhishu_single_subtask_callback(
                db,
                synthetic_payload,
                allow_finalized_backfill=allow_finalized_backfill,
            )
        )

    if batch_id is not None:
        batch_context = _lock_batch_write_context(
            db, batch_id, allow_finalized_backfill=allow_finalized_backfill
        )
        if batch_context is None:
            db.rollback()
            return MolizhishuCallbackResult(
                outcome="ignored",
                message="run workflow finalized",
            )
        _, batch = batch_context
        batch.raw_result_json = {"callback": payload}
        refresh_batch_counters(db, batch)
        if batch.status in TERMINAL_BATCH_STATUSES and batch.completed_at is None:
            batch.completed_at = now_store()
        db.commit()

    return _aggregate_molizhishu_callback_outcomes(outcomes)



def _handle_molizhishu_single_subtask_callback(
    db: Session,
    payload: dict[str, Any],
    *,
    allow_finalized_backfill: bool = False,
) -> MolizhishuCallbackResult:
    """处理单条 subTask callback：按唯一 Provider key 解析 CollectionAttempt。"""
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
    return route_provider_result(
        db,
        resolved,
        payload,
        allow_finalized_backfill=allow_finalized_backfill,
    )



def handle_molizhishu_callback(
    db: Session,
    payload: dict[str, Any],
    *,
    allow_finalized_backfill: bool = False,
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
            allow_finalized_backfill=allow_finalized_backfill,
        )
    return _handle_molizhishu_single_subtask_callback(
        db,
        payload,
        allow_finalized_backfill=allow_finalized_backfill,
    )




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
    ``CollectionAttempt.provider_task_id``（新 schema Observation 路径）；
    按 taskId 去重，同一 taskId 后续只 stop 一次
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

    # 2) CollectionAttempt.provider_task_id（新 schema Observation 路径）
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
