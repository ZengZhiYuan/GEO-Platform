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

    def fake_create_scheduler(session_factory=None, **kwargs):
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


def test_main_registers_only_bootstrap_and_table_jobs(session_factory):
    """表控调度：除 bootstrap 外只允许 geo_schedule:* Job（设计 §14）。"""
    from app.scheduler.main import create_scheduler

    scheduler = create_scheduler(session_factory)
    try:
        ids = {job.id for job in scheduler.get_jobs()}
    finally:
        # create_scheduler 不启动 scheduler；未启动时 shutdown 抛错
        if scheduler.running:
            scheduler.shutdown(wait=False)
    assert "system:sync_geo_schedules" in ids
    assert all(
        job_id == "system:sync_geo_schedules" or job_id.startswith("geo_schedule:")
        for job_id in ids
    )


def test_main_source_contains_no_domain_registration():
    """main.py 不再出现任何领域 register_* 与作品引用静态 Job（设计 §14）。"""
    from pathlib import Path

    source = Path("backend/app/scheduler/main.py").read_text(encoding="utf-8")
    assert "register_optimization" not in source
    assert "register_skeleton" not in source
    assert "work_citation" not in source
    assert "competitive_subscription" not in source


def test_scheduler_releases_id_generator_when_create_scheduler_fails(monkeypatch):
    """启动同步失败（数据库不可访问/表缺失/注册表失败）→ 释放号段并返回 1。"""
    from app.scheduler import main as scheduler_main

    factory, engine = _session_factory_with_segment_table()
    try:
        monkeypatch.setattr(scheduler_main, "SessionLocal", factory)
        monkeypatch.setattr(scheduler_main.settings, "SCHEDULER_ENABLED", True)
        monkeypatch.setattr(
            scheduler_main.signal,
            "signal",
            lambda *args, **kwargs: None,
        )

        def boom_create(*args, **kwargs):
            raise RuntimeError("database unavailable during startup sync")

        monkeypatch.setattr(scheduler_main, "create_scheduler", boom_create)

        exit_code = scheduler_main.main()

        assert exit_code == 1
        assert id_generator_health()["status"] == "not_ready"
    finally:
        engine.dispose()
