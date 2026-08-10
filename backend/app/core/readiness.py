"""Readiness probes for infrastructure dependencies."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine, text

from app.core.config import _url_target_summary, settings


# 探测 PostgreSQL 是否可连接（执行 SELECT 1）
def check_database_ready(
    *,
    engine: Engine,
    database_url: str | None = None,
) -> dict[str, Any]:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {
        "ok": True,
        "target": _url_target_summary(database_url or settings.DATABASE_URL),
    }


# 探测 Redis 是否可 ping 通
def check_redis_ready(
    *,
    redis_url: str | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    url = redis_url or settings.REDIS_URL
    if client_factory is None:
        from redis import Redis

        client_factory = Redis.from_url

    client = client_factory(url, socket_connect_timeout=2, socket_timeout=2)
    try:
        client.ping()
    finally:
        client.close()

    return {"ok": True, "target": _url_target_summary(url)}


# 探测 Nacos 配置中心是否就绪（未启用时直接返回 ok）
def check_nacos_ready(
    *,
    enabled: bool | None = None,
    server_addresses: str | None = None,
    client_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    is_enabled = settings.NACOS_ENABLED if enabled is None else enabled
    addresses = (
        settings.NACOS_SERVER_ADDRESSES if server_addresses is None else server_addresses
    )
    if not is_enabled:
        return {"ok": True, "enabled": False, "target": None}

    if client_factory is None:
        raise RuntimeError("Nacos readiness requires an explicit client_factory")

    client = client_factory()
    if hasattr(client, "is_ready"):
        client.is_ready()
    return {"ok": True, "enabled": True, "target": addresses}


def check_analytics_cache_ready(
    *,
    enabled: bool | None = None,
    target: dict[str, Any] | None = None,
    client_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """可选 analytics 缓存探针；失败不改变整体 ready。"""
    from app.geo_monitoring.services.analytics_cache import (
        get_analytics_cache,
        redacted_analytics_cache_target,
    )

    is_enabled = settings.ANALYTICS_CACHE_ENABLED if enabled is None else enabled
    redacted = target if target is not None else redacted_analytics_cache_target()
    if not is_enabled:
        return {
            "ok": True,
            "enabled": False,
            "optional": True,
            "target": None,
        }

    client = None
    try:
        if client_factory is not None:
            client = client_factory()
        else:
            client = get_analytics_cache().client
        client.ping()
        return {
            "ok": True,
            "enabled": True,
            "optional": True,
            "target": redacted,
        }
    except Exception:  # noqa: BLE001
        return {
            "ok": False,
            "enabled": True,
            "optional": True,
            "target": redacted,
        }
    finally:
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


# 聚合数据库、Redis 与号段生成器就绪状态，返回 ready / degraded / not_ready
def check_readiness() -> dict[str, Any]:
    from app.core.database import engine
    from app.core.id_generator_runtime import id_generator_health

    database = check_database_ready(engine=engine)
    redis = check_redis_ready()
    analytics_cache = check_analytics_cache_ready()
    id_generator = id_generator_health()

    if not (database["ok"] and redis["ok"]):
        status = "not_ready"
    elif id_generator.get("status") == "not_ready":
        status = "not_ready"
    elif id_generator.get("status") == "degraded":
        status = "degraded"
    else:
        status = "ready"

    return {
        "status": status,
        "database": database,
        "redis": redis,
        "analytics_cache": analytics_cache,
        "id_generator": id_generator,
    }


def check_platform_runtime_diagnostics(db: Any) -> dict[str, Any]:
    """返回各 AI 平台 DB / 运行时 / 凭证 / adapter 脱敏诊断。"""
    try:
        from app.geo_monitoring.services.collection import platform_runtime_diagnostics

        return platform_runtime_diagnostics(db)
    except Exception as exc:  # noqa: BLE001
        return {
            "collection_ready": False,
            "platforms": [],
            "error": str(exc),
        }
