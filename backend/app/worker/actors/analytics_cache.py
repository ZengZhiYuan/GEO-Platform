"""分析完成后的 analytics 页面缓存预热 Actor。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

import dramatiq

from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.geo_monitoring.models import MonitorProject, MonitorRun
from app.geo_monitoring.services.analytics_cache import (
    AnalyticsCache,
    build_analytics_cache_key,
    build_analytics_warm_lock_key,
    get_analytics_cache,
    standard_window_bounds,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    resolve_observation_scope,
)
from app.geo_monitoring.services.projects import require_active_project
from app.worker import broker as _broker  # noqa: F401

logger = logging.getLogger(__name__)

_session_factory: Callable[[], Session] | None = None

# §4.1 标准预热 endpoint 与 canonical 默认参数。
_WARM_ENDPOINTS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("dashboard_overview", {"shape": "overview_preview_v2"}),
    ("competitor_analysis", {"brand_scope": "top5"}),
    ("competitor_global_rank", {"page": 1, "page_size": 20}),
    ("conversation_questions", {"page": 1, "page_size": 10, "shape": "answer_row_v1"}),
    ("source_analysis", {"metric": "links", "page": 1, "page_size": 10}),
    ("provider_brand_rankings", {"page": 1, "page_size": 20}),
)


def configure_session_factory(factory: Callable[[], Session]) -> None:
    global _session_factory
    _session_factory = factory


def reset_session_factory() -> None:
    global _session_factory
    _session_factory = None


def _open_session() -> Session:
    if _session_factory is not None:
        return _session_factory()
    return SessionLocal()


def _warm_now(timezone_name: str) -> datetime:
    return datetime.now(ZoneInfo(timezone_name))


def _scope_has_molizhishu(scope: ObservationScope) -> bool:
    versions = scope.eligible.versions
    return versions is not None and versions.collection_source == "molizhishu"


def _scope_revision(scope: ObservationScope) -> str:
    return f"{scope.data_fingerprint}:{scope.scope_meta_fingerprint}"


def _build_endpoint_payload(
    db: Session,
    *,
    project_id: int,
    scope: ObservationScope,
    endpoint: str,
    params: dict[str, Any],
    start_at: datetime,
    end_at: datetime,
) -> dict[str, Any]:
    if endpoint == "dashboard_overview":
        from app.geo_monitoring.services.dashboard import (
            _build_dashboard_overview_from_scope,
        )

        return _build_dashboard_overview_from_scope(
            db,
            project_id,
            scope,
            request_start_at=start_at,
            request_end_at=end_at,
        )
    if endpoint == "competitor_analysis":
        from app.geo_monitoring.services.competitor_analysis import (
            _build_competitor_analysis_from_scope,
        )

        return _build_competitor_analysis_from_scope(
            db,
            project_id,
            scope,
            brand_scope=str(params.get("brand_scope") or "top5"),
            request_start_at=start_at,
            request_end_at=end_at,
        )
    if endpoint == "competitor_global_rank":
        from app.geo_monitoring.services.competitor_analysis import (
            _build_global_rank_from_scope,
        )

        return _build_global_rank_from_scope(
            db,
            project_id,
            scope,
            page=int(params["page"]),
            page_size=int(params["page_size"]),
            request_start_at=start_at,
            request_end_at=end_at,
        )
    if endpoint == "conversation_questions":
        from app.geo_monitoring.services.conversations import (
            _build_conversation_questions_from_scope,
        )

        return _build_conversation_questions_from_scope(
            db,
            project_id,
            scope,
            page=int(params["page"]),
            page_size=int(params["page_size"]),
            request_start_at=start_at,
            request_end_at=end_at,
        )
    if endpoint == "source_analysis":
        from app.geo_monitoring.services.source_analysis import (
            _build_source_analysis_from_scope,
        )

        return _build_source_analysis_from_scope(
            db,
            project_id,
            scope,
            metric=str(params.get("metric") or "links"),
            page=int(params["page"]),
            page_size=int(params["page_size"]),
            request_start_at=start_at,
            request_end_at=end_at,
        )
    if endpoint == "provider_brand_rankings":
        from app.geo_monitoring.services.provider_brand_analysis import (
            _build_provider_brand_rankings_from_scope,
        )

        return _build_provider_brand_rankings_from_scope(
            db,
            project_id,
            scope,
            page=int(params["page"]),
            page_size=int(params["page_size"]),
            request_start_at=start_at,
            request_end_at=end_at,
        )
    raise ValueError(f"unsupported warm endpoint: {endpoint}")


def _warm_one_endpoint(
    db: Session,
    *,
    project: MonitorProject,
    project_id: int,
    window_days: int,
    start_at: datetime,
    end_at: datetime,
    endpoint: str,
    params: dict[str, Any],
    cache: AnalyticsCache,
    settings: Settings,
) -> None:
    scope_before = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
        ),
    )
    if endpoint == "provider_brand_rankings" and not _scope_has_molizhishu(
        scope_before
    ):
        return

    revision_before = _scope_revision(scope_before)
    payload = _build_endpoint_payload(
        db,
        project_id=project_id,
        scope=scope_before,
        endpoint=endpoint,
        params=params,
        start_at=start_at,
        end_at=end_at,
    )

    db.refresh(project)
    scope_after = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=start_at,
            end_at=end_at,
        ),
    )
    revision_after = _scope_revision(scope_after)
    if revision_after != revision_before:
        logger.info(
            "discard stale analytics warm payload project_id=%s window=%s "
            "endpoint=%s revision_before=%s revision_after=%s",
            project_id,
            window_days,
            endpoint,
            revision_before[:12],
            revision_after[:12],
        )
        return

    key = build_analytics_cache_key(
        project=project,
        window_days=window_days,
        revision=revision_after,
        endpoint=endpoint,
        params=params,
        data_fingerprint=scope_after.data_fingerprint,
        scope_meta_fingerprint=scope_after.scope_meta_fingerprint,
    )
    cache.set_json(key, payload)


def warm_standard_project_windows(
    db: Session,
    *,
    project_id: int,
    trigger_run_id: int,
    window_days: Sequence[int] = (7, 30),
    cache: AnalyticsCache | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> None:
    """预热项目近 7/30 天 §4.1 标准页面 payload。"""
    cfg = settings or get_settings()
    if not cfg.ANALYTICS_CACHE_ENABLED:
        return

    project = require_active_project(db, project_id)
    trigger = db.get(MonitorRun, trigger_run_id)
    if trigger is None or trigger.project_id != project_id or trigger.is_deleted:
        logger.warning(
            "analytics warm skipped: invalid trigger_run_id=%s project_id=%s",
            trigger_run_id,
            project_id,
        )
        return

    clock = now or _warm_now(project.timezone)
    client = cache or get_analytics_cache(cfg)
    owns_cache = cache is None
    try:
        for days in window_days:
            if days not in (7, 30):
                logger.warning(
                    "analytics warm skip unsupported window_days=%s project_id=%s",
                    days,
                    project_id,
                )
                continue
            lock_key = build_analytics_warm_lock_key(project=project, window_days=days)
            if not client.acquire_lock(
                lock_key, ttl=int(cfg.ANALYTICS_CACHE_LOCK_SECONDS)
            ):
                logger.info(
                    "analytics warm skip: lock not acquired project_id=%s "
                    "trigger_run_id=%s window=%s",
                    project_id,
                    trigger_run_id,
                    days,
                )
                continue
            try:
                start_at, end_at = standard_window_bounds(
                    project.timezone,
                    days,  # type: ignore[arg-type]
                    now=clock,
                )
                for endpoint, params in _WARM_ENDPOINTS:
                    try:
                        _warm_one_endpoint(
                            db,
                            project=project,
                            project_id=project_id,
                            window_days=days,
                            start_at=start_at,
                            end_at=end_at,
                            endpoint=endpoint,
                            params=params,
                            cache=client,
                            settings=cfg,
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "analytics warm endpoint failed project_id=%s "
                            "trigger_run_id=%s window=%s endpoint=%s",
                            project_id,
                            trigger_run_id,
                            days,
                            endpoint,
                        )
            finally:
                client.release_lock(lock_key)
    finally:
        if owns_cache:
            client.close()


@dramatiq.actor(
    queue_name="analytics_cache",
    max_retries=3,
    min_backoff=5000,
    max_backoff=60000,
    time_limit=900000,
)
def warm_project_analytics(project_id: int, trigger_run_id: int) -> None:
    """消费预热任务：为项目写入 7/30 天标准 analytics 缓存。"""
    with _open_session() as db:
        warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7, 30),
        )
