"""geo_monitoring_0070 小红书标题匹配迁移测试。

覆盖：新增派生字段与新列、旧标题/旧行不变、控制状态旧值 url_v1/0/0、
规则与代次约束、标题前缀索引，以及 SQLite 可逆性。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

VERSIONS_DIR = Path(__file__).parents[2] / "alembic" / "versions"
MIGRATION_NAME = (
    "20261210_0073-geo_monitoring_0070_xhs_title_matching.py"
)


def _migration_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0070_xhs_title_matching",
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
                CREATE TABLE geo_tracked_work (
                    id INTEGER PRIMARY KEY,
                    project_id BIGINT NOT NULL,
                    title TEXT NOT NULL,
                    is_deleted BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_observation_citation (
                    id INTEGER PRIMARY KEY,
                    observation_id BIGINT NOT NULL,
                    title VARCHAR(500)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_work_citation_project_projection_state (
                    id INTEGER PRIMARY KEY,
                    project_id BIGINT NOT NULL,
                    source_generation INTEGER NOT NULL DEFAULT 0
                )
                """
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_tracked_work (id, project_id, title, is_deleted) "
                "VALUES (1, 7, '杭州  宋城（游记）', 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_observation_citation "
                "(id, observation_id, title) VALUES (1, 11, '杭州 宋城(游记)')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_work_citation_project_projection_state "
                "(id, project_id, source_generation) VALUES (1, 7, 3)"
            )
        )


def test_upgrade_adds_derived_columns_and_control_defaults() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)
    try:
        _run_migration(engine, "upgrade")
        inspector = inspect(engine)
        work_columns = {
            column["name"] for column in inspector.get_columns("geo_tracked_work")
        }
        citation_columns = {
            column["name"]
            for column in inspector.get_columns("geo_observation_citation")
        }
        state_columns = {
            column["name"]
            for column in inspector.get_columns(
                "geo_work_citation_project_projection_state"
            )
        }
        assert "title_match_value" in work_columns
        assert "title_match_value" in citation_columns
        assert {
            "matching_policy_code",
            "matching_generation",
            "matching_published_generation",
        } <= state_columns

        with engine.connect() as conn:
            work_title, work_derived = conn.execute(
                text(
                    "SELECT title, title_match_value FROM geo_tracked_work "
                    "WHERE id = 1"
                )
            ).one()
            assert work_title == "杭州  宋城（游记）"
            assert work_derived is None
            citation_title, citation_derived = conn.execute(
                text(
                    "SELECT title, title_match_value "
                    "FROM geo_observation_citation WHERE id = 1"
                )
            ).one()
            assert citation_title == "杭州 宋城(游记)"
            assert citation_derived is None
            policy, generation, published, source_generation = conn.execute(
                text(
                    "SELECT matching_policy_code, matching_generation, "
                    "matching_published_generation, source_generation "
                    "FROM geo_work_citation_project_projection_state "
                    "WHERE id = 1"
                )
            ).one()
            assert (policy, generation, published) == ("url_v1", 0, 0)
            assert source_generation == 3

        index_names = {
            row[0]
            for row in engine.connect().execute(
                text("SELECT name FROM sqlite_master WHERE type = 'index'")
            )
        }
        assert "ix_geo_tracked_work_project_title_match" in index_names
        assert (
            "ix_geo_observation_citation_title_match_observation"
            in index_names
        )
    finally:
        engine.dispose()


def test_matching_constraints_reject_invalid_state_and_long_titles_are_allowed() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)
    try:
        _run_migration(engine, "upgrade")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO geo_tracked_work "
                    "(id, project_id, title, is_deleted) VALUES (2, 7, :title, 0)"
                ),
                {"title": "长标题" * 500},
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE geo_work_citation_project_projection_state "
                        "SET matching_policy_code = 'other' WHERE id = 1"
                    )
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE geo_work_citation_project_projection_state "
                        "SET matching_generation = 1, "
                        "matching_published_generation = 2 WHERE id = 1"
                    )
                )
    finally:
        engine.dispose()


def test_downgrade_restores_legacy_structure_without_losing_original_titles() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_legacy_schema(engine)
    try:
        _run_migration(engine, "upgrade")
        _run_migration(engine, "downgrade")
        inspector = inspect(engine)
        assert "title_match_value" not in {
            column["name"] for column in inspector.get_columns("geo_tracked_work")
        }
        assert "title_match_value" not in {
            column["name"]
            for column in inspector.get_columns("geo_observation_citation")
        }
        assert "matching_policy_code" not in {
            column["name"]
            for column in inspector.get_columns(
                "geo_work_citation_project_projection_state"
            )
        }
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT title FROM geo_tracked_work WHERE id = 1")
            ).scalar_one() == "杭州  宋城（游记）"
            assert conn.execute(
                text("SELECT source_generation FROM "
                     "geo_work_citation_project_projection_state WHERE id = 1")
            ).scalar_one() == 3
        # 可再次升级（中断重试/回退后恢复结构）
        _run_migration(engine, "upgrade")
        assert "title_match_value" in {
            column["name"] for column in inspect(engine).get_columns(
                "geo_tracked_work"
            )
        }
    finally:
        engine.dispose()
