"""号段运行时初始化、健康状态与模块级入口。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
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
