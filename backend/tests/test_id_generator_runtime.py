"""号段运行时初始化、健康状态与模块级入口。"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.id_generator import (
    BIZ_TAG_GEO_FACT_V1,
    NAMESPACE_FACTOR,
    SEGMENT_SIZE,
)
from app.core.id_generator_runtime import (
    get_id_generator,
    id_generator_health,
    initialize_id_generator,
    next_segment_id,
    next_segment_ids,
    shutdown_id_generator,
)
from app.models.id_segment import IdSegmentAllocation


TEST_NAMESPACE = 12


def _factory_with_table():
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


def test_initialize_creates_namespace_row_when_missing():
    factory, engine = _factory_with_table()
    try:
        generator = initialize_id_generator(factory, namespace=TEST_NAMESPACE)
        assert generator.next_id() == TEST_NAMESPACE * NAMESPACE_FACTOR
        with factory() as session:
            row = session.execute(
                select(IdSegmentAllocation).where(
                    IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                    IdSegmentAllocation.namespace == TEST_NAMESPACE,
                )
            ).scalar_one()
            assert row.range_start == TEST_NAMESPACE * NAMESPACE_FACTOR
            assert row.range_end == row.range_start + NAMESPACE_FACTOR - 1
            assert row.segment_size == SEGMENT_SIZE
            assert row.next_value == row.range_start + SEGMENT_SIZE
        health = id_generator_health()
        assert health["status"] == "ready"
        assert health["namespace"] == TEST_NAMESPACE
        assert health["biz_tag"] == BIZ_TAG_GEO_FACT_V1
    finally:
        engine.dispose()


def test_concurrent_initializers_create_one_namespace_row(tmp_path):
    """首次启动的独立连接都应成功，且只能创建一条正确的命名空间记录。"""
    database_path = tmp_path / "concurrent-id-segment.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    IdSegmentAllocation.__table__.create(engine)
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    insert_barrier = Barrier(2)

    @event.listens_for(engine, "before_cursor_execute")
    def _synchronize_initial_inserts(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        if statement.lstrip().upper().startswith("INSERT INTO GEO_ID_SEGMENT"):
            insert_barrier.wait(timeout=10)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    initialize_id_generator,
                    factory,
                    namespace=TEST_NAMESPACE,
                )
                for _ in range(2)
            ]
            generators = [future.result(timeout=20) for future in futures]

        assert len(generators) == 2
        with factory() as session:
            rows = session.execute(select(IdSegmentAllocation)).scalars().all()
        assert len(rows) == 1
        row = rows[0]
        assert row.biz_tag == BIZ_TAG_GEO_FACT_V1
        assert row.namespace == TEST_NAMESPACE
        assert row.range_start == TEST_NAMESPACE * NAMESPACE_FACTOR
        assert row.range_end == row.range_start + NAMESPACE_FACTOR - 1
        assert row.next_value == row.range_start
        assert row.segment_size == SEGMENT_SIZE
        assert row.version == 0
    finally:
        engine.dispose()


def test_initialize_rejects_existing_row_with_wrong_range():
    factory, engine = _factory_with_table()
    bad_start = TEST_NAMESPACE * NAMESPACE_FACTOR + 1
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA ignore_check_constraints = ON")
            connection.exec_driver_sql(
                """
                INSERT INTO geo_id_segment (
                    biz_tag, namespace, range_start, range_end, next_value,
                    segment_size, version, updated_at
                ) VALUES (
                    'geo_fact_v1', 12, :range_start, :range_end, :next_value,
                    10000, 0, CURRENT_TIMESTAMP
                )
                """,
                {
                    "range_start": bad_start,
                    "range_end": bad_start + NAMESPACE_FACTOR - 1,
                    "next_value": bad_start,
                },
            )
            connection.exec_driver_sql("PRAGMA ignore_check_constraints = OFF")

        with pytest.raises(RuntimeError, match="namespace range mismatch"):
            initialize_id_generator(factory, namespace=TEST_NAMESPACE)
    finally:
        engine.dispose()


@pytest.mark.integration
def test_postgres_concurrent_initializers_create_one_namespace_row():
    """配置 PostgreSQL 测试库时复验 ON CONFLICT 的真实并发语义。"""
    database_url = os.environ.get("MIGRATION_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(
            "MIGRATION_TEST_DATABASE_URL unset — PostgreSQL concurrent "
            "initialization runs only when a reachable test database is configured"
        )

    namespace = 98
    engine = create_engine(database_url, future=True)
    IdSegmentAllocation.__table__.create(engine, checkfirst=True)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    insert_barrier = Barrier(2)

    @event.listens_for(engine, "before_cursor_execute")
    def _synchronize_initial_inserts(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        if statement.lstrip().upper().startswith("INSERT INTO GEO_ID_SEGMENT"):
            insert_barrier.wait(timeout=10)

    try:
        with factory() as session:
            session.execute(
                delete(IdSegmentAllocation).where(
                    IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                    IdSegmentAllocation.namespace == namespace,
                )
            )
            session.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(initialize_id_generator, factory, namespace=namespace)
                for _ in range(2)
            ]
            generators = [future.result(timeout=20) for future in futures]

        assert len(generators) == 2
        with factory() as session:
            rows = session.execute(
                select(IdSegmentAllocation).where(
                    IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                    IdSegmentAllocation.namespace == namespace,
                )
            ).scalars().all()
        assert len(rows) == 1
        assert rows[0].range_start == namespace * NAMESPACE_FACTOR
        assert rows[0].range_end == rows[0].range_start + NAMESPACE_FACTOR - 1
        assert rows[0].next_value == rows[0].range_start
        assert rows[0].segment_size == SEGMENT_SIZE
        assert rows[0].version == 0
    finally:
        with factory() as session:
            session.execute(
                delete(IdSegmentAllocation).where(
                    IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                    IdSegmentAllocation.namespace == namespace,
                )
            )
            session.commit()
        engine.dispose()


def test_get_id_generator_requires_initialize():
    with pytest.raises(RuntimeError, match="not initialized"):
        get_id_generator()
    assert id_generator_health()["status"] == "not_ready"


def test_module_next_helpers_use_initialized_generator():
    factory, engine = _factory_with_table()
    try:
        initialize_id_generator(factory, namespace=TEST_NAMESPACE)
        assert next_segment_id() == TEST_NAMESPACE * NAMESPACE_FACTOR
        assert next_segment_ids(2) == [
            TEST_NAMESPACE * NAMESPACE_FACTOR + 1,
            TEST_NAMESPACE * NAMESPACE_FACTOR + 2,
        ]
        assert get_id_generator() is not None
    finally:
        engine.dispose()


def test_health_not_ready_after_exhaustion():
    factory, engine = _factory_with_table()
    try:
        range_start = TEST_NAMESPACE * NAMESPACE_FACTOR
        range_end = range_start + NAMESPACE_FACTOR - 1
        with factory() as session:
            session.add(
                IdSegmentAllocation(
                    biz_tag=BIZ_TAG_GEO_FACT_V1,
                    namespace=TEST_NAMESPACE,
                    range_start=range_start,
                    range_end=range_end,
                    next_value=range_end + 1,
                    segment_size=SEGMENT_SIZE,
                    version=0,
                )
            )
            session.commit()
        initialize_id_generator(factory, namespace=TEST_NAMESPACE)
        with pytest.raises(RuntimeError, match="exhausted"):
            next_segment_id()
        assert id_generator_health()["status"] == "not_ready"
    finally:
        engine.dispose()


def test_shutdown_clears_generator():
    factory, engine = _factory_with_table()
    try:
        initialize_id_generator(factory, namespace=TEST_NAMESPACE)
        shutdown_id_generator()
        with pytest.raises(RuntimeError, match="not initialized"):
            get_id_generator()
        assert id_generator_health()["status"] == "not_ready"
    finally:
        engine.dispose()
