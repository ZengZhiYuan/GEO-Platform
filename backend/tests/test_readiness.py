import concurrent.futures
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.id_generator_runtime import (
    id_generator_health,
    initialize_id_generator,
    next_segment_id,
    shutdown_id_generator,
)
from app.core.readiness import (
    check_analytics_cache_ready,
    check_database_ready,
    check_nacos_ready,
    check_readiness,
    check_redis_ready,
)
from app.models.id_segment import IdSegmentAllocation


TEST_NAMESPACE = 12


def _segment_session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    IdSegmentAllocation.__table__.create(engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    return factory, engine


@pytest.fixture(autouse=True)
def _reset_id_generator_runtime():
    shutdown_id_generator()
    yield
    shutdown_id_generator()


class FakeConnection:
    def __init__(self):
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, statement):
        self.statements.append(str(statement))


class FakeEngine:
    def __init__(self):
        self.connection = FakeConnection()

    def connect(self):
        return self.connection


class FakeRedis:
    def __init__(self, url):
        self.url = url
        self.closed = False
        self.pinged = False

    def ping(self):
        self.pinged = True

    def close(self):
        self.closed = True


def test_database_readiness_executes_probe_and_returns_target_summary():
    engine = FakeEngine()

    result = check_database_ready(
        engine=engine,
        database_url="postgresql+psycopg2://user:password@db.example.test:5432/app",
    )

    assert result == {
        "ok": True,
        "target": "postgresql+psycopg2://db.example.test:5432/app",
    }
    assert engine.connection.statements == ["SELECT 1"]


def test_redis_readiness_pings_configured_target_without_leaking_password():
    created = []

    def client_factory(url, socket_connect_timeout, socket_timeout):
        client = FakeRedis(url)
        created.append((client, socket_connect_timeout, socket_timeout))
        return client

    result = check_redis_ready(
        redis_url="redis://:secret@redis.example.test:6379/0",
        client_factory=client_factory,
    )

    assert result == {
        "ok": True,
        "target": "redis://redis.example.test:6379/0",
    }
    assert created[0][0].pinged is True
    assert created[0][0].closed is True
    assert "secret" not in repr(result)


def test_nacos_readiness_is_independent_and_non_blocking_when_disabled():
    result = check_nacos_ready(
        enabled=False,
        server_addresses=None,
        client_factory=lambda: (_ for _ in ()).throw(AssertionError("network call")),
    )

    assert result == {"ok": True, "enabled": False, "target": None}


def test_analytics_cache_readiness_disabled_is_optional_ok():
    result = check_analytics_cache_ready(enabled=False)

    assert result == {
        "ok": True,
        "enabled": False,
        "optional": True,
        "target": None,
    }


def test_analytics_cache_readiness_failure_is_optional_and_redacted(monkeypatch):
    class FailingClient:
        def ping(self):
            raise ConnectionError("boom")

        def close(self):
            return None

    result = check_analytics_cache_ready(
        enabled=True,
        target={
            "host": "cache.example.test",
            "port": 6379,
            "database": 0,
            "ssl": False,
        },
        client_factory=lambda: FailingClient(),
    )

    assert result == {
        "ok": False,
        "enabled": True,
        "optional": True,
        "target": {
            "host": "cache.example.test",
            "port": 6379,
            "database": 0,
            "ssl": False,
        },
    }
    assert "password" not in repr(result).lower()
    assert "secret" not in repr(result).lower()


def test_check_readiness_includes_optional_analytics_cache_without_changing_status(
    monkeypatch,
):
    monkeypatch.setattr(
        "app.core.readiness.check_database_ready",
        lambda **kwargs: {"ok": True, "target": "postgresql://db.example.test:5432/app"},
    )
    monkeypatch.setattr(
        "app.core.readiness.check_redis_ready",
        lambda **kwargs: {"ok": True, "target": "redis://redis.example.test:6379/0"},
    )
    monkeypatch.setattr(
        "app.core.readiness.check_analytics_cache_ready",
        lambda **kwargs: {
            "ok": False,
            "enabled": True,
            "optional": True,
            "target": {
                "host": "cache.example.test",
                "port": 6379,
                "database": 0,
                "ssl": False,
            },
        },
    )

    monkeypatch.setattr(
        "app.core.id_generator_runtime.id_generator_health",
        lambda: {
            "status": "ready",
            "biz_tag": "geo_fact_v1",
            "namespace": TEST_NAMESPACE,
            "segment_size": 10_000,
            "remaining_local": 0,
        },
        raising=False,
    )

    payload = check_readiness()

    assert payload["status"] == "ready"
    assert payload["analytics_cache"]["ok"] is False
    assert payload["analytics_cache"]["optional"] is True
    assert payload["analytics_cache"]["enabled"] is True
    assert payload["id_generator"]["status"] == "ready"


def test_check_readiness_is_not_ready_when_id_generator_exhausted(monkeypatch):
    monkeypatch.setattr(
        "app.core.readiness.check_database_ready",
        lambda **kwargs: {"ok": True, "target": "postgresql://db.example.test:5432/app"},
    )
    monkeypatch.setattr(
        "app.core.readiness.check_redis_ready",
        lambda **kwargs: {"ok": True, "target": "redis://redis.example.test:6379/0"},
    )
    monkeypatch.setattr(
        "app.core.readiness.check_analytics_cache_ready",
        lambda **kwargs: {
            "ok": True,
            "enabled": False,
            "optional": True,
            "target": None,
        },
    )
    monkeypatch.setattr(
        "app.core.id_generator_runtime.id_generator_health",
        lambda: {
            "status": "not_ready",
            "reason": "exhausted",
            "biz_tag": "geo_fact_v1",
            "namespace": TEST_NAMESPACE,
            "segment_size": 10_000,
            "remaining_local": 0,
        },
        raising=False,
    )

    payload = check_readiness()

    assert payload["status"] == "not_ready"
    assert payload["id_generator"]["status"] == "not_ready"
    assert payload["id_generator"]["reason"] == "exhausted"


def test_check_readiness_is_degraded_when_id_generator_degraded(monkeypatch):
    monkeypatch.setattr(
        "app.core.readiness.check_database_ready",
        lambda **kwargs: {"ok": True, "target": "postgresql://db.example.test:5432/app"},
    )
    monkeypatch.setattr(
        "app.core.readiness.check_redis_ready",
        lambda **kwargs: {"ok": True, "target": "redis://redis.example.test:6379/0"},
    )
    monkeypatch.setattr(
        "app.core.readiness.check_analytics_cache_ready",
        lambda **kwargs: {
            "ok": True,
            "enabled": False,
            "optional": True,
            "target": None,
        },
    )
    monkeypatch.setattr(
        "app.core.id_generator_runtime.id_generator_health",
        lambda: {
            "status": "degraded",
            "reason": "database unavailable",
            "biz_tag": "geo_fact_v1",
            "namespace": TEST_NAMESPACE,
            "segment_size": 10_000,
            "remaining_local": 42,
        },
        raising=False,
    )

    payload = check_readiness()

    assert payload["status"] == "degraded"
    assert payload["id_generator"]["status"] == "degraded"
    assert payload["database"]["ok"] is True


def test_id_generator_health_is_degraded_when_local_remaining_but_store_unavailable():
    factory, engine = _segment_session_factory()
    try:
        initialize_id_generator(factory, namespace=TEST_NAMESPACE)
        next_segment_id()
        assert get_remaining() > 0

        def broken_factory():
            raise ConnectionError("segment store unavailable")

        from app.core import id_generator_runtime as runtime

        runtime._session_factory = broken_factory  # noqa: SLF001
        get_id_generator = __import__(
            "app.core.id_generator_runtime", fromlist=["get_id_generator"]
        ).get_id_generator
        get_id_generator()._session_factory = broken_factory  # noqa: SLF001

        health = id_generator_health()
        assert health["status"] == "degraded"
        assert health["remaining_local"] > 0
    finally:
        engine.dispose()


def get_remaining() -> int:
    from app.core.id_generator_runtime import get_id_generator

    return get_id_generator().remaining_local


def test_ready_endpoint_returns_503_when_id_generator_exhausted(monkeypatch):
    from app.main import create_app

    monkeypatch.setattr(
        "app.main.check_readiness",
        lambda: {
            "status": "not_ready",
            "database": {"ok": True, "target": "sqlite:///:memory:"},
            "redis": {"ok": True, "target": "redis://redis.test:6379/0"},
            "analytics_cache": {
                "ok": True,
                "enabled": False,
                "optional": True,
                "target": None,
            },
            "id_generator": {
                "status": "not_ready",
                "reason": "exhausted",
                "biz_tag": "geo_fact_v1",
                "namespace": TEST_NAMESPACE,
                "segment_size": 10_000,
                "remaining_local": 0,
            },
        },
    )
    monkeypatch.setattr(
        "app.main.check_platform_runtime_diagnostics",
        lambda _db: {"collection_ready": True, "platforms": []},
    )

    app = create_app()
    with TestClient(app) as client:
        response = client.get("/api/geo-monitoring/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["data"]["status"] == "not_ready"
    assert body["data"]["id_generator"]["status"] == "not_ready"


def test_ready_endpoint_allows_degraded_id_generator(monkeypatch):
    from app.main import create_app

    monkeypatch.setattr(
        "app.main.check_readiness",
        lambda: {
            "status": "degraded",
            "database": {"ok": True, "target": "sqlite:///:memory:"},
            "redis": {"ok": True, "target": "redis://redis.test:6379/0"},
            "analytics_cache": {
                "ok": True,
                "enabled": False,
                "optional": True,
                "target": None,
            },
            "id_generator": {
                "status": "degraded",
                "reason": "database unavailable",
                "biz_tag": "geo_fact_v1",
                "namespace": TEST_NAMESPACE,
                "segment_size": 10_000,
                "remaining_local": 42,
            },
        },
    )
    monkeypatch.setattr(
        "app.main.check_platform_runtime_diagnostics",
        lambda _db: {"collection_ready": True, "platforms": []},
    )

    app = create_app()
    with TestClient(app) as client:
        response = client.get("/api/geo-monitoring/ready")

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "degraded"
    assert response.json()["data"]["id_generator"]["status"] == "degraded"


def test_api_lifespan_initializes_and_shuts_down_id_generator(monkeypatch):
    from app.main import create_app

    factory, engine = _segment_session_factory()
    try:
        monkeypatch.setattr("app.core.database.SessionLocal", factory)
        monkeypatch.setattr("app.main.SessionLocal", factory, raising=False)

        # create_app 内 lifespan 通过延迟 import 取 SessionLocal
        import app.core.database as database_module

        monkeypatch.setattr(database_module, "SessionLocal", factory)

        app = create_app()
        assert id_generator_health()["status"] == "not_ready"

        with TestClient(app):
            assert id_generator_health()["status"] == "ready"

        assert id_generator_health()["status"] == "not_ready"
    finally:
        engine.dispose()


# ── engine timeout guards ──────────────────────────────────────────────


def test_engine_options_includes_pool_timeout_for_postgresql(monkeypatch):
    """连接池耗尽时 pool_timeout=5 防止阻塞默认的 30 秒。"""
    monkeypatch.setattr(
        "app.core.config.settings.DATABASE_URL",
        "postgresql+psycopg2://user:pass@db.example.test:5432/app",
    )

    from app.core.database import _engine_options

    opts = _engine_options()
    assert opts["pool_timeout"] == 5
    assert opts["connect_args"] == {"connect_timeout": 5}


def test_engine_options_skips_pool_timeout_for_sqlite(monkeypatch):
    """SQLite 无连接池，不添加 pool_timeout 和 connect_args。"""
    monkeypatch.setattr(
        "app.core.config.settings.DATABASE_URL",
        "sqlite+pysqlite:///:memory:",
    )

    from app.core.database import _engine_options

    opts = _engine_options()
    assert "pool_timeout" not in opts
    assert "connect_args" not in opts


# ── key pool ping timeout guard ───────────────────────────────────────


def test_key_pool_diagnostics_ping_has_hard_timeout(monkeypatch):
    """_build_key_pool_diagnostics 对 redis ping 有硬超时，
    即使 Redis 客户端未配置 socket_timeout 也不会无限挂起。"""

    class _HangingRedis:
        """模拟无响应 Redis：ping() 无限阻塞。"""

        def ping(self):
            time.sleep(30)
            return True

    from app.geo_monitoring.services.collection import _build_key_pool_diagnostics

    fake_runtime = type(
        "_FakeRuntime",
        (),
        {
            "settings": type(
                "_FakeSettings",
                (),
                {"DRAMATIQ_BROKER": "redis"},
            )(),
            "key_pool": type(
                "_FakeKeyPool",
                (),
                {"_redis": _HangingRedis()},
            )(),
        },
    )()

    start = time.monotonic()
    result = _build_key_pool_diagnostics(fake_runtime)
    elapsed = time.monotonic() - start

    assert result["redis_expected"] is True
    assert result["redis_available"] is False
    assert result["redis_error_code"] == "connection_failed"
    # 硬超时应 <= 3 秒（2s 超时 + 1s 容错）
    assert elapsed < 3.0, f"ping took {elapsed:.1f}s, expected < 3.0s"


# ── /ready endpoint total timeout guard ────────────────────────────────


def test_ready_endpoint_has_soft_timeout_bound(monkeypatch):
    """即使内部探测缓慢，/ready 也应在合理时间内返回响应。"""
    from app.main import create_app

    _slow_called = 0

    def _slow_check():
        nonlocal _slow_called
        _slow_called += 1
        time.sleep(5)
        return {
            "status": "ready",
            "database": {"ok": True, "target": "sqlite:///:memory:"},
            "redis": {"ok": True, "target": "redis://redis.test:6379/0"},
            "analytics_cache": {
                "ok": True,
                "enabled": False,
                "optional": True,
                "target": None,
            },
            "id_generator": {
                "status": "ready",
                "biz_tag": "geo_fact_v1",
                "namespace": TEST_NAMESPACE,
                "segment_size": 10_000,
                "remaining_local": 0,
            },
        }

    monkeypatch.setattr("app.main.check_readiness", _slow_check)
    monkeypatch.setattr(
        "app.main.check_platform_runtime_diagnostics",
        lambda _db: {"collection_ready": True, "platforms": []},
    )

    app = create_app()
    start = time.monotonic()
    with TestClient(app) as client:
        response = client.get("/api/geo-monitoring/ready")
    elapsed = time.monotonic() - start

    assert response.status_code == 200
    # /ready 总耗时应 < 15s（/ready 端点整体超时保护兜底）
    assert elapsed < 15.0, f"/ready took {elapsed:.1f}s, expected < 15.0s"
    assert _slow_called == 1
