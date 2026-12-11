"""0065 评价词引用溯源迁移与模型契约（SQLite 在线执行）。

迁移只新增可空编号来源列、解析元数据列与一张关联表：

- 旧引用行 ``provider_index`` / ``citation_no_source`` 保持 NULL，不回填、
  不把历史编号提升为可信编号；
- 旧评价词行 ``citation_resolution_json`` 保持 NULL（未处理）；
- 关联表 ``(phrase_id, citation_id)`` 唯一，12 位事实 ID 检查与无物理外键
  约定与既有事实表一致；
- 按项目约定拒绝自动 downgrade。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20261031_0068-geo_monitoring_0065_sentiment_sources.py"
)


def _load_migration(path=_MIGRATION_PATH):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_pre_0065_tables(connection) -> None:
    metadata = sa.MetaData()
    sa.Table(
        "geo_observation_citation",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("citation_no", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(500), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
    )
    sa.Table(
        "geo_brand_sentiment_phrase",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("observation_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("sentiment", sa.String(20), nullable=False),
        sa.Column("normalized_phrase", sa.String(100), nullable=False),
        sa.Column("evidence_text", sa.Text(), nullable=False),
    )
    metadata.create_all(connection)


def test_0065_adds_nullable_columns_and_preserves_old_rows(monkeypatch):
    migration = _load_migration()
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        _create_pre_0065_tables(connection)
        connection.execute(
            sa.text(
                "INSERT INTO geo_observation_citation "
                "(id, observation_id, citation_no, title, url) "
                "VALUES (100000000001, 100000000002, 3, '旧引用', "
                "'https://example.com/old')"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO geo_brand_sentiment_phrase "
                "(id, observation_brand_id, sentiment, normalized_phrase, "
                "evidence_text) VALUES "
                "(100000000003, 100000000004, 'positive', '很好', "
                "'很好[citation:3]')"
            )
        )
        operations = Operations(MigrationContext.configure(connection))
        monkeypatch.setattr(migration, "op", operations)
        migration.upgrade()

        inspector = sa.inspect(connection)
        citation_columns = {
            column["name"]: column
            for column in inspector.get_columns("geo_observation_citation")
        }
        phrase_columns = {
            column["name"]: column
            for column in inspector.get_columns("geo_brand_sentiment_phrase")
        }
        assert citation_columns["provider_index"]["nullable"] is True
        assert citation_columns["citation_no_source"]["nullable"] is True
        assert phrase_columns["citation_resolution_json"]["nullable"] is True

        old_citation = connection.execute(
            sa.text(
                "SELECT provider_index, citation_no_source "
                "FROM geo_observation_citation WHERE id = 100000000001"
            )
        ).one()
        assert old_citation.provider_index is None
        assert old_citation.citation_no_source is None
        old_phrase = connection.execute(
            sa.text(
                "SELECT citation_resolution_json FROM geo_brand_sentiment_phrase "
                "WHERE id = 100000000003"
            )
        ).one()
        assert old_phrase.citation_resolution_json is None

        association_columns = {
            column["name"]
            for column in inspector.get_columns(
                "geo_brand_sentiment_phrase_citation"
            )
        }
        assert association_columns == {
            "id",
            "tenant_id",
            "project_id",
            "phrase_id",
            "citation_id",
            "observation_id",
            "match_method",
            "marker_no",
            "marker_kind",
            "evidence_hash",
            "answer_text_hash",
            "marker_occurrences_json",
            "resolver_version",
            "generation",
            "created_at",
        }
        unique_names = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints(
                "geo_brand_sentiment_phrase_citation"
            )
        }
        assert "uq_geo_brand_sentiment_phrase_citation_pair" in unique_names
        index_names = {
            index["name"]
            for index in inspector.get_indexes(
                "geo_brand_sentiment_phrase_citation"
            )
        }
        assert {
            "ix_geo_brand_sentiment_phrase_citation_citation",
            "ix_geo_brand_sentiment_phrase_citation_project_observation",
            "ix_geo_brand_sentiment_phrase_citation_phrase",
        } <= index_names


def test_0066_allows_null_tenant_and_preserves_existing_links(monkeypatch):
    initial = _load_migration()
    migration = _load_migration(
        _MIGRATION_PATH.with_name(
            "20261103_0069-geo_monitoring_0066_sentiment_source_nullable_tenant.py"
        )
    )
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        _create_pre_0065_tables(connection)
        operations = Operations(MigrationContext.configure(connection))
        monkeypatch.setattr(initial, "op", operations)
        monkeypatch.setattr(migration, "op", operations)
        initial.upgrade()
        table_name = "geo_brand_sentiment_phrase_citation"
        insert = sa.text(
            f"INSERT INTO {table_name} "
            "(id, tenant_id, project_id, phrase_id, citation_id, observation_id, "
            "match_method, marker_no, marker_kind, evidence_hash, answer_text_hash, "
            "marker_occurrences_json, resolver_version, generation, created_at) "
            "VALUES (:id, :tenant, 1, :id, 100000000003, 100000000004, "
            "'evidence_marker', 3, 'citation', 'hash', 'hash', '[]', "
            "'evidence_marker_v1', 1, CURRENT_TIMESTAMP)"
        )
        connection.execute(insert, {"id": 100000000001, "tenant": 100})
        migration.upgrade()
        connection.execute(insert, {"id": 100000000002, "tenant": None})

        assert connection.execute(
            sa.text(f"SELECT tenant_id FROM {table_name} ORDER BY id")
        ).scalars().all() == [100, None]
        inspector = sa.inspect(connection)
        assert ["phrase_id", "citation_id"] in [
            item["column_names"]
            for item in inspector.get_unique_constraints(table_name)
        ]
        assert ["project_id", "observation_id"] in [
            item["column_names"] for item in inspector.get_indexes(table_name)
        ]


def test_0065_downgrade_refuses(monkeypatch):
    migration = _load_migration()
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        _create_pre_0065_tables(connection)
        operations = Operations(MigrationContext.configure(connection))
        monkeypatch.setattr(migration, "op", operations)
        try:
            migration.downgrade()
        except RuntimeError as exc:
            assert "restore the pre-release database backup" in str(exc)
        else:
            raise AssertionError("downgrade must refuse with RuntimeError")


def test_phrase_citation_model_registered_with_expected_constraints():
    from sqlalchemy import CheckConstraint

    from app.core.database import Base
    from app.geo_monitoring.observation_models import (
        BrandSentimentPhrase,
        ObservationCitation,
    )
    from app.geo_monitoring.source_article_models import (
        BrandSentimentPhraseCitation,
    )
    from app.models.segment_id import SegmentIdBaseModel

    table = BrandSentimentPhraseCitation.__table__
    assert table.name == "geo_brand_sentiment_phrase_citation"
    assert Base.metadata.tables["geo_brand_sentiment_phrase_citation"] is table
    assert issubclass(BrandSentimentPhraseCitation, SegmentIdBaseModel)
    assert not table.foreign_key_constraints
    assert table.c.tenant_id.nullable

    check_sql = {
        str(constraint.sqltext).replace(" ", "").lower()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert "idbetween100000000000and999999999999" in check_sql
    for column in ("phrase_id", "citation_id", "observation_id"):
        assert f"{column}between100000000000and999999999999" in check_sql

    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert ("phrase_id", "citation_id") in unique_columns

    assert "provider_index" in ObservationCitation.__table__.c
    assert "citation_no_source" in ObservationCitation.__table__.c
    assert "citation_resolution_json" in BrandSentimentPhrase.__table__.c
