"""Scheduler 进程号段初始化：注册任务前 init，失败非零退出。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.id_generator_runtime import id_generator_health, shutdown_id_generator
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


def test_scheduler_initializes_generator_before_registering_jobs(monkeypatch):
    from app.scheduler import main as scheduler_main

    factory, engine = _session_factory_with_segment_table()
    calls: list[str] = []

    def fake_initialize(session_factory, **kwargs):
        calls.append("init")
        assert id_generator_health()["status"] == "not_ready"
        from app.core.id_generator_runtime import initialize_id_generator

        return initialize_id_generator(session_factory, namespace=TEST_NAMESPACE)

    class FakeScheduler:
        def add_job(self, *args, **kwargs):
            calls.append("add_job")

        def start(self):
            calls.append("start")
            raise SystemExit(0)

        def shutdown(self, wait=False):
            calls.append("shutdown")

    def fake_create_scheduler(session_factory=None):
        calls.append("create")
        assert id_generator_health()["status"] == "ready"
        return FakeScheduler()

    try:
        monkeypatch.setattr(scheduler_main, "SessionLocal", factory)
        monkeypatch.setattr(scheduler_main, "initialize_id_generator", fake_initialize)
        monkeypatch.setattr(scheduler_main, "create_scheduler", fake_create_scheduler)
        monkeypatch.setattr(scheduler_main.settings, "SCHEDULER_ENABLED", True)
        monkeypatch.setattr(
            scheduler_main.signal,
            "signal",
            lambda *args, **kwargs: None,
        )

        exit_code = scheduler_main.main()

        assert exit_code == 0
        assert calls[0] == "init"
        assert "create" in calls
        assert calls.index("init") < calls.index("create")
        assert id_generator_health()["status"] == "not_ready"
    finally:
        engine.dispose()


def test_scheduler_exits_nonzero_when_namespace_range_mismatches(monkeypatch):
    from app.scheduler import main as scheduler_main

    def boom(*args, **kwargs):
        raise RuntimeError(
            "id segment namespace range mismatch with configured ID_SEGMENT_NAMESPACE"
        )

    monkeypatch.setattr(scheduler_main, "initialize_id_generator", boom, raising=False)
    monkeypatch.setattr(scheduler_main.settings, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(
        scheduler_main.signal,
        "signal",
        lambda *args, **kwargs: None,
    )

    def fail_create(*args, **kwargs):
        raise AssertionError("must not register jobs after init failure")

    monkeypatch.setattr(scheduler_main, "create_scheduler", fail_create)

    exit_code = scheduler_main.main()

    assert exit_code == 1
    assert id_generator_health()["status"] == "not_ready"


def test_scheduler_refuses_start_when_disabled(monkeypatch):
    from app.scheduler import main as scheduler_main

    monkeypatch.setattr(scheduler_main.settings, "SCHEDULER_ENABLED", False)
    assert scheduler_main.main() == 1
