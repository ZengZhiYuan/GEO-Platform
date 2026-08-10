"""Dramatiq 子进程号段生命周期：boot 后初始化，不在 import/父进程领取。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.id_generator import NAMESPACE_FACTOR
from app.core.id_generator_runtime import (
    get_id_generator,
    id_generator_health,
    initialize_id_generator,
    next_segment_id,
    shutdown_id_generator,
)
from app.models.id_segment import IdSegmentAllocation


TEST_NAMESPACE = 12


def _session_factory_with_segment_table():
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
def _reset_runtime():
    shutdown_id_generator()
    yield
    shutdown_id_generator()


def test_worker_initializes_generator_after_process_boot(monkeypatch):
    from app.worker.id_generator_middleware import IdGeneratorMiddleware

    factory, engine = _session_factory_with_segment_table()
    try:
        monkeypatch.setattr(
            "app.worker.id_generator_middleware.SessionLocal",
            factory,
        )
        middleware = IdGeneratorMiddleware()
        assert id_generator_health()["status"] == "not_ready"

        middleware.after_process_boot(None)

        assert id_generator_health()["status"] == "ready"
        assert get_id_generator().namespace == TEST_NAMESPACE
    finally:
        engine.dispose()


def test_worker_shutdown_clears_generator(monkeypatch):
    from app.worker.id_generator_middleware import IdGeneratorMiddleware

    factory, engine = _session_factory_with_segment_table()
    try:
        monkeypatch.setattr(
            "app.worker.id_generator_middleware.SessionLocal",
            factory,
        )
        middleware = IdGeneratorMiddleware()
        middleware.after_process_boot(None)
        assert id_generator_health()["status"] == "ready"

        middleware.before_worker_shutdown(None, None)

        assert id_generator_health()["status"] == "not_ready"
        with pytest.raises(RuntimeError, match="not initialized"):
            get_id_generator()
    finally:
        engine.dispose()


def test_broker_module_import_does_not_initialize_generator():
    """Stub broker 的 process_boot 不得在 import 阶段领取号段。"""
    import app.worker.broker  # noqa: F401

    assert id_generator_health()["status"] == "not_ready"


def test_broker_registers_id_generator_middleware():
    from app.worker.broker import broker
    from app.worker.id_generator_middleware import IdGeneratorMiddleware

    assert any(isinstance(item, IdGeneratorMiddleware) for item in broker.middleware)


def test_worker_child_boot_does_not_reuse_parent_cursor(monkeypatch):
    """子进程 boot 重新初始化；不得继续父进程已推进的本地游标。"""
    from app.worker.id_generator_middleware import IdGeneratorMiddleware

    factory, engine = _session_factory_with_segment_table()
    try:
        # 模拟父进程已领取并消耗本地游标
        initialize_id_generator(factory, namespace=TEST_NAMESPACE)
        parent_first = next_segment_id()
        parent_second = next_segment_id()
        assert parent_second == parent_first + 1
        parent_remaining = get_id_generator().remaining_local
        assert parent_remaining > 0

        monkeypatch.setattr(
            "app.worker.id_generator_middleware.SessionLocal",
            factory,
        )
        middleware = IdGeneratorMiddleware()
        # 子进程 boot：shutdown 清游标后再 init，应重新领取新段而非继承父游标
        middleware.after_process_boot(None)
        child_first = next_segment_id()

        assert child_first == TEST_NAMESPACE * NAMESPACE_FACTOR + 10_000
        assert child_first != parent_second + 1
        assert get_id_generator().remaining_local == 10_000 - 1
    finally:
        engine.dispose()
