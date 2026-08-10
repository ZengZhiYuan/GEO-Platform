"""同步 12 位号段 ID 生成器边界、跨段与并发语义。"""

from __future__ import annotations

import inspect
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.id_generator import (
    BIZ_TAG_GEO_FACT_V1,
    MAX_FACT_ID,
    MAX_NAMESPACE,
    MIN_FACT_ID,
    MIN_NAMESPACE,
    NAMESPACE_FACTOR,
    SEGMENT_SIZE,
    SegmentIdGenerator,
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
from app.models.segment_id import SegmentIdBaseModel


TEST_NAMESPACE = 12
TEST_RANGE_START = TEST_NAMESPACE * NAMESPACE_FACTOR
TEST_RANGE_END = TEST_RANGE_START + NAMESPACE_FACTOR - 1


def _build_session_factory():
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


def _seed_segment(
    session_factory,
    *,
    namespace: int = TEST_NAMESPACE,
    next_value: int | None = None,
    range_start: int | None = None,
    range_end: int | None = None,
    segment_size: int = SEGMENT_SIZE,
    biz_tag: str = BIZ_TAG_GEO_FACT_V1,
) -> None:
    start = range_start if range_start is not None else namespace * NAMESPACE_FACTOR
    end = range_end if range_end is not None else start + NAMESPACE_FACTOR - 1
    value = start if next_value is None else next_value
    with session_factory() as session:
        session.add(
            IdSegmentAllocation(
                biz_tag=biz_tag,
                namespace=namespace,
                range_start=start,
                range_end=end,
                next_value=value,
                segment_size=segment_size,
                version=0,
            )
        )
        session.commit()


@pytest.fixture
def session_factory_pair():
    factory, engine = _build_session_factory()
    try:
        yield factory, engine
    finally:
        engine.dispose()


@pytest.fixture
def segment_generator(session_factory_pair):
    factory, _engine = session_factory_pair
    _seed_segment(factory)
    shutdown_id_generator()
    generator = initialize_id_generator(factory, namespace=TEST_NAMESPACE)
    try:
        yield generator
    finally:
        shutdown_id_generator()


@pytest.fixture
def generator_factory(tmp_path):
    # 文件库 + 多连接，覆盖 SQLite 下并发领取的事务结果语义（非 PostgreSQL 原子性替代）。
    db_path = tmp_path / "id_segment_concurrent.sqlite"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    with engine.begin() as connection:
        connection.execute(text("PRAGMA journal_mode=WAL"))
    IdSegmentAllocation.__table__.create(engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    _seed_segment(factory)

    def _factory(*, namespace: int = TEST_NAMESPACE) -> SegmentIdGenerator:
        return SegmentIdGenerator(
            namespace=namespace,
            session_factory=factory,
        )

    try:
        yield _factory
    finally:
        engine.dispose()


def test_segment_ids_stay_in_namespace(segment_generator):
    ids = segment_generator.next_ids(10_001)
    assert ids[0] == 120_000_000_000
    assert ids[-1] == 120_000_010_000
    assert len(ids) == len(set(ids))
    assert all(120_000_000_000 <= value <= 129_999_999_999 for value in ids)


def test_concurrent_generators_reserve_disjoint_segments(generator_factory):
    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(generator_factory(namespace=12).next_ids, 10_000)
        right = pool.submit(generator_factory(namespace=12).next_ids, 10_000)
    assert set(left.result()).isdisjoint(right.result())


def test_next_ids_rejects_non_positive_count(segment_generator):
    with pytest.raises(ValueError, match="count must be positive"):
        segment_generator.next_ids(0)
    with pytest.raises(ValueError, match="count must be positive"):
        segment_generator.next_ids(-1)


def test_next_id_matches_single_next_ids(segment_generator):
    assert segment_generator.next_id() == 120_000_000_000
    assert segment_generator.next_ids(1) == [120_000_000_001]


def test_last_segment_then_exhausted(session_factory_pair):
    factory, _engine = session_factory_pair
    last_start = TEST_RANGE_END - SEGMENT_SIZE + 1
    _seed_segment(factory, next_value=last_start)
    generator = SegmentIdGenerator(namespace=TEST_NAMESPACE, session_factory=factory)

    ids = generator.next_ids(SEGMENT_SIZE)
    assert ids[0] == last_start
    assert ids[-1] == TEST_RANGE_END

    with pytest.raises(RuntimeError, match="exhausted"):
        generator.next_id()


def test_business_rollback_does_not_recycle_ids(segment_generator, session_factory_pair):
    factory, _engine = session_factory_pair
    allocated = segment_generator.next_id()
    with factory() as session:
        session.execute(text("SELECT 1"))
        session.rollback()
    assert segment_generator.next_id() == allocated + 1


def test_unused_local_remainder_is_not_recycled_by_new_generator(session_factory_pair):
    factory, _engine = session_factory_pair
    _seed_segment(factory)
    first = SegmentIdGenerator(namespace=TEST_NAMESPACE, session_factory=factory)
    first_id = first.next_id()
    second = SegmentIdGenerator(namespace=TEST_NAMESPACE, session_factory=factory)
    second_id = second.next_id()
    assert first_id == TEST_RANGE_START
    assert second_id == TEST_RANGE_START + SEGMENT_SIZE


def test_range_start_namespace_formula_check_rejects_insert(session_factory_pair):
    """SQLite 表级 CHECK：range_start 必须等于 namespace × 10_000_000_000。"""
    from sqlalchemy.exc import IntegrityError

    factory, _engine = session_factory_pair
    bad_start = TEST_RANGE_START + 1
    with pytest.raises(IntegrityError, match="ck_geo_id_segment_range_start_namespace"):
        _seed_segment(
            factory,
            namespace=TEST_NAMESPACE,
            range_start=bad_start,
            range_end=bad_start + NAMESPACE_FACTOR - 1,
            next_value=bad_start,
        )


def test_namespace_range_mismatch_rejects_validate_row():
    """应用层仍拒绝公式不一致行（不依赖可持久化坏数据）。"""
    from app.core.id_generator_runtime import _validate_row

    bad_start = TEST_RANGE_START + 1
    row = IdSegmentAllocation(
        biz_tag=BIZ_TAG_GEO_FACT_V1,
        namespace=TEST_NAMESPACE,
        range_start=bad_start,
        range_end=bad_start + NAMESPACE_FACTOR - 1,
        next_value=bad_start,
        segment_size=SEGMENT_SIZE,
        version=0,
    )
    with pytest.raises(RuntimeError, match="namespace"):
        _validate_row(row, TEST_NAMESPACE)


def test_segment_id_base_model_id_is_non_autoincrement():
    class _SegmentIdProbe(SegmentIdBaseModel):
        __tablename__ = "_test_segment_id_probe"

    try:
        column = _SegmentIdProbe.__table__.c.id
        assert column.primary_key is True
        assert column.autoincrement is False
        assert column.nullable is False
        assert column.server_default is None
        assert column.default is None
    finally:
        from app.core.database import Base

        Base.metadata.remove(_SegmentIdProbe.__table__)


def test_id_segment_allocation_composite_primary_key():
    pk = {column.name for column in IdSegmentAllocation.__table__.primary_key.columns}
    assert pk == {"biz_tag", "namespace"}
    assert IdSegmentAllocation.__tablename__ == "geo_id_segment"
    assert not IdSegmentAllocation.__table__.foreign_keys


def test_constants_match_design_contract():
    assert MIN_NAMESPACE == 10
    assert MAX_NAMESPACE == 99
    assert NAMESPACE_FACTOR == 10_000_000_000
    assert SEGMENT_SIZE == 10_000
    assert MIN_FACT_ID == 100_000_000_000
    assert MAX_FACT_ID == 999_999_999_999
    assert BIZ_TAG_GEO_FACT_V1 == "geo_fact_v1"


def test_module_level_next_apis_are_synchronous(segment_generator):
    assert next_segment_id() == 120_000_000_000
    assert next_segment_ids(2) == [120_000_000_001, 120_000_000_002]
    assert get_id_generator() is segment_generator


def test_no_async_next_production_apis():
    import app.core.id_generator as id_generator_module
    import app.core.id_generator_runtime as runtime_module

    for module in (id_generator_module, runtime_module):
        for name, obj in inspect.getmembers(module):
            if not name.startswith("next"):
                continue
            assert not inspect.iscoroutinefunction(obj), name
            if inspect.isfunction(obj) or inspect.ismethod(obj):
                assert not inspect.isasyncgenfunction(obj), name


def test_reserve_uses_independent_committed_transaction(session_factory_pair):
    factory, _engine = session_factory_pair
    _seed_segment(factory)
    generator = SegmentIdGenerator(namespace=TEST_NAMESPACE, session_factory=factory)
    first = generator.next_id()

    with factory() as session:
        row = session.execute(
            select(IdSegmentAllocation).where(
                IdSegmentAllocation.biz_tag == BIZ_TAG_GEO_FACT_V1,
                IdSegmentAllocation.namespace == TEST_NAMESPACE,
            )
        ).scalar_one()
        assert row.next_value == TEST_RANGE_START + SEGMENT_SIZE
        assert row.version == 1
        assert first == TEST_RANGE_START


@pytest.mark.integration
def test_postgres_update_returning_concurrent_reserve():
    """Gate A：PostgreSQL 并发 UPDATE...RETURNING 原子领取证据。

    需要可达的 ``MIGRATION_TEST_DATABASE_URL``；未设置时 skip，不得用 SQLite
    结果冒充 PostgreSQL 原子性通过。
    """
    database_url = os.environ.get("MIGRATION_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip(
            "MIGRATION_TEST_DATABASE_URL unset — Gate A still requires PostgreSQL "
            "concurrent UPDATE...RETURNING evidence when a reachable PG URL is available"
        )

    engine = create_engine(database_url, future=True)
    IdSegmentAllocation.__table__.create(engine, checkfirst=True)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    try:
        with factory() as session:
            session.execute(
                text("DELETE FROM geo_id_segment WHERE biz_tag = :tag AND namespace = :ns"),
                {"tag": BIZ_TAG_GEO_FACT_V1, "ns": TEST_NAMESPACE},
            )
            session.commit()
        _seed_segment(factory)

        def _take() -> list[int]:
            return SegmentIdGenerator(
                namespace=TEST_NAMESPACE,
                session_factory=factory,
            ).next_ids(SEGMENT_SIZE)

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(_take)
            right = pool.submit(_take)
        assert set(left.result()).isdisjoint(right.result())
    finally:
        with factory() as session:
            session.execute(
                text("DELETE FROM geo_id_segment WHERE biz_tag = :tag AND namespace = :ns"),
                {"tag": BIZ_TAG_GEO_FACT_V1, "ns": TEST_NAMESPACE},
            )
            session.commit()
        engine.dispose()
