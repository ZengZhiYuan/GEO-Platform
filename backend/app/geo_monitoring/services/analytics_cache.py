"""独立 Redis analytics 页面缓存（Cache-Aside）。"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import weakref
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, register_settings_reload_hook, settings as global_settings
from app.core.timezone import to_store
from app.geo_monitoring.models import Brand, MonitorProject
from app.geo_monitoring.services.analysis_scope import AnalysisScope
from app.geo_monitoring.services.observation_scope import ObservationScope

logger = logging.getLogger(__name__)

# v3 = 竞品指标品牌专属分母 / SOV 提及率归一化口径（旧 v2 键不可命中，须回源）
_CACHE_KEY_PREFIX = "geo:analytics:v3"
_LOCK_KEY_PREFIX = f"{_CACHE_KEY_PREFIX}:lock"
_LOCK_VALUE = "1"

# Nacos 热更新：活跃 AnalyticsCache 实例 weak 集合 + hook 幂等注册
_active_cache_instances: weakref.WeakSet = weakref.WeakSet()
_reload_hook_registered = False


def _register_reload_hook_once() -> None:
    """幂等注册 settings reload hook（模块加载时仅注册一次）。"""
    global _reload_hook_registered
    if _reload_hook_registered:
        return
    register_settings_reload_hook(_on_settings_reloaded)
    _reload_hook_registered = True


def _analytics_cache_fingerprint(cfg: Any) -> tuple | None:
    """提取 analytics cache Redis 连接特征指纹；仅用于变更检测。"""
    if not cfg.ANALYTICS_CACHE_ENABLED:
        return None
    password_val = (
        cfg.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value()
        if cfg.ANALYTICS_CACHE_REDIS_PASSWORD is not None
        else None
    )
    return (
        cfg.ANALYTICS_CACHE_REDIS_HOST,
        cfg.ANALYTICS_CACHE_REDIS_PORT,
        cfg.ANALYTICS_CACHE_REDIS_DATABASE,
        cfg.ANALYTICS_CACHE_REDIS_USERNAME,
        password_val,
        cfg.ANALYTICS_CACHE_REDIS_SSL_ENABLED,
    )


def _on_settings_reloaded(old: Settings, new: Settings) -> None:
    """Settings reload hook：Redis 连接目标变化时失效所有活跃 AnalyticsCache 客户端。"""
    if _analytics_cache_fingerprint(old) == _analytics_cache_fingerprint(new):
        return
    for cache in list(_active_cache_instances):
        try:
            cache.reset_client()
        except Exception:  # noqa: BLE001
            logger.warning(
                "analytics cache reset failed: %s", type(exc).__name__
            )


def build_analytics_warm_lock_key(
    *,
    project: MonitorProject,
    window_days: int,
) -> str:
    tenant_id = project.tenant_id if project.tenant_id is not None else 0
    return f"{_LOCK_KEY_PREFIX}:{tenant_id}:{project.id}:{int(window_days)}"


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat(sep="T", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")

CanonicalWindowDays = Literal[7, 30]

# §4.1 标准页面默认参数；非此集合则绕过缓存。
_CANONICAL_ENDPOINT_PARAMS: dict[str, dict[str, Any]] = {
    "dashboard_overview": {"shape": "overview_preview_v3"},
    "competitor_analysis": {"brand_scope": "top5"},
    "competitor_global_rank": {"page": 1, "page_size": 20},
    "conversation_questions": {
        "page": 1,
        "page_size": 10,
        "shape": "answer_row_v1",
    },
    "source_analysis": {"metric": "links", "page": 1, "page_size": 10},
    "provider_brand_rankings": {"page": 1, "page_size": 20},
}


def redacted_analytics_cache_target(
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    cfg = settings or global_settings
    host = (cfg.ANALYTICS_CACHE_REDIS_HOST or "").strip()
    if not host and not cfg.ANALYTICS_CACHE_ENABLED:
        return None
    return {
        "host": host or None,
        "port": cfg.ANALYTICS_CACHE_REDIS_PORT,
        "database": cfg.ANALYTICS_CACHE_REDIS_DATABASE,
        "ssl": bool(cfg.ANALYTICS_CACHE_REDIS_SSL_ENABLED),
    }


def _format_ts(value: datetime) -> str:
    return value.replace(tzinfo=None).isoformat(sep="T", timespec="seconds")


def _normalize_bound_for_compare(value: datetime, timezone_name: str) -> datetime:
    zone = ZoneInfo(timezone_name)
    if value.tzinfo is None:
        aware = value.replace(tzinfo=zone)
    else:
        aware = value.astimezone(zone)
    return to_store(aware)


def standard_window_bounds(
    timezone_name: str,
    window_days: CanonicalWindowDays,
    *,
    now: datetime,
) -> tuple[datetime, datetime]:
    """返回项目本地时区的 aware 边界，供 ``resolve_metric_scope`` 直接使用。

    不得预先 ``to_store``：scope 的 naive 边界会被解释为项目本地墙钟，
    对非 Asia/Shanghai 项目会二次偏移，导致预热与 API cache-aside 窗口不一致。
    """
    zone = ZoneInfo(timezone_name)
    if now.tzinfo is None:
        local_now = now.replace(tzinfo=zone)
    else:
        local_now = now.astimezone(zone)
    today = local_now.date()
    start_date = today - timedelta(days=window_days - 1)
    start = datetime(
        start_date.year, start_date.month, start_date.day, 0, 0, 0, tzinfo=zone
    )
    end = datetime(
        today.year, today.month, today.day, 23, 59, 59, 999999, tzinfo=zone
    )
    return start, end


def canonical_window_days(
    scope: AnalysisScope | ObservationScope,
    *,
    now: datetime,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> CanonicalWindowDays | None:
    if isinstance(scope, ObservationScope):
        timezone_name = None
        # ObservationScope has no timezone; caller should pass bounds for canonicity.
        start = request_start_at
        end = request_end_at
        if start is None or end is None:
            return None
        # Resolve timezone via project id is not available here; use Asia/Shanghai only for
        # bound comparison when project timezone unknown — prefer request_start/end already
        # matching standard_window_bounds output from caller.
        # Without timezone on ObservationScope, require exact match against both 7/30 windows
        # in a caller-provided timezone via comparing normalized ISO-less wall times.
        return None  # Observation path: canonicity decided in cache_aside via request bounds
    if scope.mode not in {"daily_latest", "compatible_cohort"}:
        return None
    if scope.requested_start_at is None or scope.requested_end_at is None:
        return None
    actual_start = _normalize_bound_for_compare(
        scope.requested_start_at, scope.timezone
    )
    actual_end = _normalize_bound_for_compare(scope.requested_end_at, scope.timezone)
    for days in (7, 30):
        expected_start, expected_end = standard_window_bounds(
            scope.timezone, days, now=now  # type: ignore[arg-type]
        )
        if actual_start == _normalize_bound_for_compare(
            expected_start, scope.timezone
        ) and actual_end == _normalize_bound_for_compare(
            expected_end, scope.timezone
        ):
            return days  # type: ignore[return-value]
    return None


def _observation_canonical_window_days(
    *,
    timezone_name: str,
    start_at: datetime | None,
    end_at: datetime | None,
    now: datetime,
) -> CanonicalWindowDays | None:
    if start_at is None or end_at is None:
        return None
    actual_start = _normalize_bound_for_compare(start_at, timezone_name)
    actual_end = _normalize_bound_for_compare(end_at, timezone_name)
    for days in (7, 30):
        expected_start, expected_end = standard_window_bounds(
            timezone_name, days, now=now  # type: ignore[arg-type]
        )
        if actual_start == _normalize_bound_for_compare(
            expected_start, timezone_name
        ) and actual_end == _normalize_bound_for_compare(expected_end, timezone_name):
            return days  # type: ignore[return-value]
    return None


def _params_hash(params: dict[str, Any]) -> str:
    payload = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_canonical_endpoint_params(endpoint: str, params: dict[str, Any]) -> bool:
    expected = _CANONICAL_ENDPOINT_PARAMS.get(endpoint)
    if expected is None:
        return False
    if endpoint == "dashboard_overview":
        # 数据大盘在默认参数之外允许规范化筛选参数（prompt_ids / platform_codes）：
        # 值由 build_dashboard_overview 构造时去重排序（taxonomy_cache_params /
        # sorted(platform_codes)），标准时间窗下参与缓存键，使相同 Prompt 集
        # （参数顺序不同）复用同一规范化键、不同 Prompt 集不互相命中。
        return (
            all(params.get(key) == value for key, value in expected.items())
            and set(params) - set(expected) <= {"prompt_ids", "platform_codes"}
        )
    return params == expected


def build_analytics_cache_key(
    *,
    project: MonitorProject,
    window_days: int,
    revision: str,
    endpoint: str,
    params: dict[str, Any],
    data_fingerprint: str | None = None,
    scope_meta_fingerprint: str | None = None,
) -> str:
    tenant_id = project.tenant_id if project.tenant_id is not None else 0
    digest = _params_hash(params)
    if data_fingerprint is not None and scope_meta_fingerprint is not None:
        return (
            f"{_CACHE_KEY_PREFIX}:{tenant_id}:{project.id}:{window_days}:"
            f"{data_fingerprint}:{scope_meta_fingerprint}:{endpoint}:{digest}"
        )
    return (
        f"{_CACHE_KEY_PREFIX}:{tenant_id}:{project.id}:{window_days}:"
        f"{revision}:{endpoint}:{digest}"
    )


def build_analytics_revision(
    db: Session,
    project: MonitorProject,
    scope: AnalysisScope,
    *,
    settings: Settings | None = None,
) -> str:
    cfg = settings or global_settings
    brands = list(
        db.execute(
            select(Brand)
            .where(
                Brand.project_id == project.id,
                Brand.brand_type.in_(("target", "competitor")),
            )
            .order_by(Brand.id.asc())
        )
        .scalars()
        .all()
    )
    brand_parts = [
        (
            brand.id,
            brand.status,
            bool(brand.is_deleted),
            _format_ts(brand.updated_at),
        )
        for brand in brands
    ]
    material = {
        "selection_fingerprint": scope.selection_fingerprint,
        "project_updated_at": _format_ts(project.updated_at),
        "brands": brand_parts,
        "decay_factor": str(cfg.RANK_COMPETITIVENESS_DECAY_FACTOR),
        "key_version": cfg.ANALYTICS_CACHE_KEY_VERSION,
    }
    raw = json.dumps(material, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AnalyticsCache:
    """独立 analytics Redis 客户端；故障一律 miss/False + 脱敏 warning。"""

    def __init__(
        self,
        *,
        client: Any | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or global_settings
        self._client = client
        self._owns_client = client is None
        self._lock = threading.RLock()
        _active_cache_instances.add(self)
        _register_reload_hook_once()

    @property
    def client(self) -> Any:
        with self._lock:
            if self._client is None:
                self._client = self._build_client()
            return self._client

    def _build_client(self) -> Redis:
        cfg = self._settings
        timeout_seconds = cfg.ANALYTICS_CACHE_REDIS_TIMEOUT_MS / 1000
        password = (
            cfg.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value()
            if cfg.ANALYTICS_CACHE_REDIS_PASSWORD is not None
            else None
        )
        return Redis(
            host=cfg.ANALYTICS_CACHE_REDIS_HOST,
            port=cfg.ANALYTICS_CACHE_REDIS_PORT,
            db=cfg.ANALYTICS_CACHE_REDIS_DATABASE,
            username=cfg.ANALYTICS_CACHE_REDIS_USERNAME,
            password=password,
            decode_responses=True,
            socket_connect_timeout=timeout_seconds,
            socket_timeout=timeout_seconds,
            ssl=cfg.ANALYTICS_CACHE_REDIS_SSL_ENABLED,
        )

    def _warn(self, action: str, exc: BaseException) -> None:
        target = redacted_analytics_cache_target(self._settings)
        logger.warning(
            "analytics cache %s failed (%s): %s",
            action,
            target,
            type(exc).__name__,
        )

    def get_json(self, key: str) -> dict[str, Any] | None:
        try:
            raw = self.client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._warn("get", exc)
            return None
        if raw is None:
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            self._warn("decode", exc)
            return None
        if not isinstance(payload, dict):
            self._warn("decode", TypeError("payload is not an object"))
            return None
        return payload

    def set_json(self, key: str, payload: dict[str, Any]) -> bool:
        try:
            raw = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                default=_json_default,
            )
        except (TypeError, ValueError) as exc:
            self._warn("encode", exc)
            return False
        encoded = raw.encode("utf-8")
        max_bytes = self._settings.ANALYTICS_CACHE_MAX_VALUE_BYTES
        if len(encoded) > max_bytes:
            self._warn(
                "skip_oversized",
                ValueError(f"payload exceeds {max_bytes} bytes"),
            )
            return False
        try:
            self.client.set(
                key,
                raw,
                ex=int(self._settings.ANALYTICS_CACHE_TTL_SECONDS),
            )
        except Exception as exc:  # noqa: BLE001
            self._warn("set", exc)
            return False
        return True

    def acquire_lock(self, key: str, *, ttl: int) -> bool:
        try:
            acquired = self.client.set(key, _LOCK_VALUE, ex=int(ttl), nx=True)
        except Exception as exc:  # noqa: BLE001
            self._warn("lock", exc)
            return False
        return bool(acquired)

    def release_lock(self, key: str) -> None:
        try:
            self.client.delete(key)
        except Exception as exc:  # noqa: BLE001
            self._warn("unlock", exc)

    def reset_client(self) -> None:
        """丢弃当前 Redis 连接，下次使用时按最新 settings 重建（热更新入口）。"""
        old = None
        with self._lock:
            old, self._client = self._client, None
        if old is not None and self._owns_client:
            try:
                old.close()
            except Exception as exc:  # noqa: BLE001
                self._warn("close", exc)

    def close(self) -> None:
        if self._owns_client:
            with self._lock:
                if self._client is None:
                    return
                old, self._client = self._client, None
            try:
                old.close()
            except Exception as exc:  # noqa: BLE001
                self._warn("close", exc)


def get_analytics_cache(settings: Settings | None = None) -> AnalyticsCache:
    return AnalyticsCache(settings=settings or global_settings)


def invalidate_project_scope_cache(project_id: int) -> None:
    """失效项目维度 analytics 缓存键；失败只 warning，不影响门禁提交。"""
    cfg = global_settings
    if not cfg.ANALYTICS_CACHE_ENABLED:
        return
    pattern = f"{_CACHE_KEY_PREFIX}:*:{int(project_id)}:*"
    client: AnalyticsCache | None = None
    try:
        client = get_analytics_cache(cfg)
        redis_client = client.client
        cursor = 0
        while True:
            cursor, keys = redis_client.scan(cursor=cursor, match=pattern, count=200)
            if keys:
                redis_client.delete(*keys)
            if cursor == 0:
                break
    except Exception as exc:  # noqa: BLE001
        target = redacted_analytics_cache_target(cfg)
        logger.warning(
            "analytics cache invalidate failed project_id=%s (%s): %s",
            project_id,
            target,
            type(exc).__name__,
        )
    finally:
        if client is not None:
            client.close()


def cache_aside_get_or_build(
    db: Session,
    *,
    project: MonitorProject,
    scope: AnalysisScope | ObservationScope,
    endpoint: str,
    params: dict[str, Any],
    builder: Callable[[], dict[str, Any]],
    cache: AnalyticsCache | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    request_start_at: datetime | None = None,
    request_end_at: datetime | None = None,
) -> dict[str, Any]:
    """Canonical 窗口 + 默认参数才走 Redis；否则直接 builder。

    ObservationScope 路径：缓存键同时包含 ``data_fingerprint`` 与
    ``scope_meta_fingerprint``，避免 eligible-only key 返回陈旧 excluded_*。
    """
    cfg = settings or global_settings
    if not cfg.ANALYTICS_CACHE_ENABLED:
        return builder()
    if not is_canonical_endpoint_params(endpoint, params):
        return builder()

    timezone_name = (
        scope.timezone
        if isinstance(scope, AnalysisScope)
        else project.timezone
    )
    clock = now or datetime.now(ZoneInfo(timezone_name))
    if isinstance(scope, ObservationScope):
        window = _observation_canonical_window_days(
            timezone_name=timezone_name,
            start_at=request_start_at,
            end_at=request_end_at,
            now=clock,
        )
    else:
        window = canonical_window_days(scope, now=clock)
    if window is None:
        return builder()

    client = cache or get_analytics_cache(cfg)
    if isinstance(scope, ObservationScope):
        data_fp = scope.data_fingerprint
        meta_fp = scope.scope_meta_fingerprint
        revision = f"{data_fp}:{meta_fp}"
        key = build_analytics_cache_key(
            project=project,
            window_days=window,
            revision=revision,
            endpoint=endpoint,
            params=params,
            data_fingerprint=data_fp,
            scope_meta_fingerprint=meta_fp,
        )
    else:
        revision = build_analytics_revision(db, project, scope, settings=cfg)
        key = build_analytics_cache_key(
            project=project,
            window_days=window,
            revision=revision,
            endpoint=endpoint,
            params=params,
        )
    cached = client.get_json(key)
    if cached is not None:
        return cached
    payload = builder()
    client.set_json(key, payload)
    return payload
