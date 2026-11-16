"""geo_monitoring_0068 作品引用总/实际双指标迁移测试。

覆盖：新增列与约束、旧值初始化（旧实际口径）、旧版本不被改写、原始来源
事实不变、来源 URL 匹配索引去掉 is_citation 部分谓词，以及 SQLite 可逆性。
"""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


VERSIONS_DIR = Path(__file__).parents[2] / "alembic" / "versions"
MIGRATION_NAME = (
    "20261114_0071-geo_monitoring_0068_work_citation_total_actual_metrics.py"
)


def _migration_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0068_work_citation_total_actual_metrics",
        VERSIONS_DIR / MIGRATION_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_migration(engine, operation: str) -> None:
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            with context.begin_transaction(_per_migration=True):
                getattr(_migration_module(), operation)()


def _create_legacy_schema(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE geo_work_citation_event (
                    id INTEGER PRIMARY KEY,
                    matched_citation_count INTEGER NOT NULL,
                    projection_version INTEGER NOT NULL,
                    source_fact_schema_version INTEGER NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_work_citation_daily (
                    id INTEGER PRIMARY KEY,
                    citation_count INTEGER NOT NULL,
                    matched_citation_count INTEGER NOT NULL,
                    daily_citing_prompt_count INTEGER NOT NULL,
                    first_cited_at DATETIME NOT NULL,
                    last_cited_at DATETIME NOT NULL,
                    projection_version INTEGER NOT NULL,
                    rebuilt_at DATETIME NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_work_citation_work_projection_state (
                    id INTEGER PRIMARY KEY,
                    work_id BIGINT NOT NULL,
                    projection_version INTEGER NOT NULL,
                    completed_generation INTEGER NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_observation_citation (
                    id INTEGER PRIMARY KEY,
                    is_citation BOOLEAN NOT NULL,
                    url_match_version INTEGER,
                    url_match_hash VARCHAR(64),
                    observation_id BIGINT NOT NULL,
                    normalized_url TEXT
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE INDEX ix_geo_observation_citation_match_hash_observation "
                "ON geo_observation_citation "
                "(url_match_version, url_match_hash, observation_id) "
                "WHERE is_citation = 1 AND url_match_hash IS NOT NULL"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX ix_geo_observation_citation_legacy_url_observation "
                "ON geo_observation_citation "
                "(substr(normalized_url, 1, 256), observation_id) "
                "WHERE is_citation = 1 AND url_match_version IS NULL "
                "AND url_match_hash IS NULL AND normalized_url IS NOT NULL"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_work_citation_event "
                "(id, matched_citation_count, projection_version, "
                "source_fact_schema_version) "
                "VALUES (1, 3, 1, 5), (2, 1, 1, 5)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_work_citation_daily "
                "(id, citation_count, matched_citation_count, "
                "daily_citing_prompt_count, first_cited_at, last_cited_at, "
                "projection_version, rebuilt_at) VALUES "
                "(1, 2, 5, 2, '2026-08-10 10:00:00', '2026-08-10 12:00:00', 1, "
                "'2026-08-10 13:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_work_citation_work_projection_state "
                "(id, work_id, projection_version, completed_generation) "
                "VALUES (1, 101, 1, 1), (2, 102, 1, 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_observation_citation "
                "(id, is_citation, url_match_version, url_match_hash, "
                "observation_id, normalized_url) VALUES "
                "(1, 1, 1, 'hash-true', 11, 'https://example.com/true'), "
                "(2, 0, 1, 'hash-false', 12, 'https://example.com/false')"
            )
        )


def _index_sql(engine) -> dict[str, str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'index' AND name LIKE 'ix_geo_observation_citation_%'"
            )
        ).all()
    return {str(name): str(sql or "") for name, sql in rows}


def test_upgrade_initializes_old_actual_values_without_bumping_version():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)

    _run_migration(engine, "upgrade")

    with engine.connect() as conn:
        event_rows = conn.execute(
            text(
                "SELECT id, matched_citation_count, actual_matched_citation_count, "
                "projection_version FROM geo_work_citation_event ORDER BY id"
            )
        ).all()
        daily = conn.execute(
            text(
                "SELECT citation_count, actual_citation_count, "
                "matched_citation_count, actual_matched_citation_count, "
                "daily_citing_prompt_count, actual_daily_citing_prompt_count, "
                "first_cited_at, actual_first_cited_at, last_cited_at, "
                "actual_last_cited_at, projection_version "
                "FROM geo_work_citation_daily"
            )
        ).one()
        states = conn.execute(
            text(
                "SELECT work_id, projection_version, completed_generation, "
                "completed_projection_version, coverage_through_at "
                "FROM geo_work_citation_work_projection_state ORDER BY work_id"
            )
        ).all()
        citations = conn.execute(
            text(
                "SELECT id, is_citation FROM geo_observation_citation ORDER BY id"
            )
        ).all()

    assert event_rows == [(1, 3, 3, 1), (2, 1, 1, 1)]
    assert tuple(daily) == (2, 2, 5, 5, 2, 2, "2026-08-10 10:00:00",
                            "2026-08-10 10:00:00", "2026-08-10 12:00:00",
                            "2026-08-10 12:00:00", 1)
    # 旧成功快照版本记录在 completed_projection_version；请求版本与覆盖上界不伪造
    assert states == [(101, 1, 1, 1, None), (102, 1, 0, None, None)]
    # 原始来源事实不被重写
    assert citations == [(1, 1), (2, 0)]


def test_upgrade_expands_match_indexes_to_all_sources():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)

    _run_migration(engine, "upgrade")

    index_sql = _index_sql(engine)
    hash_sql = index_sql["ix_geo_observation_citation_match_hash_observation"]
    legacy_sql = index_sql["ix_geo_observation_citation_legacy_url_observation"]
    assert "is_citation" not in hash_sql
    assert "url_match_hash IS NOT NULL" in hash_sql
    assert "is_citation" not in legacy_sql
    assert "url_match_version IS NULL" in legacy_sql
    # false 来源仍保留，并在新索引定义下可被匹配
    with engine.connect() as conn:
        false_count = conn.execute(
            text(
                "SELECT COUNT(*) FROM geo_observation_citation "
                "WHERE is_citation = 0"
            )
        ).scalar_one()
    assert false_count == 1


def test_upgrade_enforces_total_actual_constraints_on_sqlite():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)
    _run_migration(engine, "upgrade")

    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "UPDATE geo_work_citation_event "
                    "SET actual_matched_citation_count = matched_citation_count + 1 "
                    "WHERE id = 1"
                )
            )
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "UPDATE geo_work_citation_daily "
                    "SET actual_citation_count = 1, "
                    "actual_matched_citation_count = 1, "
                    "actual_daily_citing_prompt_count = 1, "
                    "actual_first_cited_at = NULL, actual_last_cited_at = NULL"
                )
            )


def test_downgrade_restores_legacy_columns_and_match_indexes():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)
    _run_migration(engine, "upgrade")

    _run_migration(engine, "downgrade")

    inspector = inspect(engine)
    event_columns = {
        column["name"]
        for column in inspector.get_columns("geo_work_citation_event")
    }
    daily_columns = {
        column["name"]
        for column in inspector.get_columns("geo_work_citation_daily")
    }
    state_columns = {
        column["name"]
        for column in inspector.get_columns(
            "geo_work_citation_work_projection_state"
        )
    }
    assert "actual_matched_citation_count" not in event_columns
    assert "actual_citation_count" not in daily_columns
    assert "actual_first_cited_at" not in daily_columns
    assert "completed_projection_version" not in state_columns
    assert "coverage_through_at" not in state_columns

    index_sql = _index_sql(engine)
    assert "is_citation = 1" in index_sql[
        "ix_geo_observation_citation_match_hash_observation"
    ]
    assert "is_citation = 1" in index_sql[
        "ix_geo_observation_citation_legacy_url_observation"
    ]
    with engine.connect() as conn:
        remaining = conn.execute(
            text("SELECT COUNT(*) FROM geo_work_citation_event")
        ).scalar_one()
    assert remaining == 2
