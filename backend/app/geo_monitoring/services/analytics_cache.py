"""独立 Redis analytics 页面缓存（Cache-Aside）。"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, settings as global_settings
from app.core.timezone import to_store
from app.geo_monitoring.models import Brand, MonitorProject
from app.geo_monitoring.services.analysis_scope import AnalysisScope

logger = logging.getLogger(__name__)

_CACHE_KEY_PREFIX = "geo:analytics:v1"
_LOCK_KEY_PREFIX = f"{_CACHE_KEY_PREFIX}:lock"
_LOCK_VALUE = "1"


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
    "dashboard_overview": {"shape": "overview_preview_v2"},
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
    scope: AnalysisScope,
    *,
    now: datetime,
) -> CanonicalWindowDays | None:
    if scope.mode != "daily_latest":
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
        # 请求边界与标准窗口均规范到存储时区后再比较，兼容 aware/naive 入参。
        if actual_start == _normalize_bound_for_compare(
            expected_start, scope.timezone
        ) and actual_end == _normalize_bound_for_compare(
            expected_end, scope.timezone
        ):
            return days  # type: ignore[return-value]
    return None


def _params_hash(params: dict[str, Any]) -> str:
    payload = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_canonical_endpoint_params(endpoint: str, params: dict[str, Any]) -> bool:
    expected = _CANONICAL_ENDPOINT_PARAMS.get(endpoint)
    if expected is None:
        return False
    return params == expected


def build_analytics_cache_key(
    *,
    project: MonitorProject,
    window_days: int,
    revision: str,
    endpoint: str,
    params: dict[str, Any],
) -> str:
    tenant_id = project.tenant_id if project.tenant_id is not None else 0
    digest = _params_hash(params)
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

    @property
    def client(self) -> Any:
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

    def close(self) -> None:
        if self._client is not None and self._owns_client:
            try:
                self._client.close()
            except Exception as exc:  # noqa: BLE001
                self._warn("close", exc)
            finally:
                self._client = None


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
    scope: AnalysisScope,
    endpoint: str,
    params: dict[str, Any],
    builder: Callable[[], dict[str, Any]],
    cache: AnalyticsCache | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Canonical 窗口 + 默认参数才走 Redis；否则直接 builder。"""
    cfg = settings or global_settings
    if not cfg.ANALYTICS_CACHE_ENABLED:
        return builder()
    if not is_canonical_endpoint_params(endpoint, params):
        return builder()
    clock = now or datetime.now(ZoneInfo(scope.timezone))
    window = canonical_window_days(scope, now=clock)
    if window is None:
        return builder()

    client = cache or get_analytics_cache(cfg)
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
