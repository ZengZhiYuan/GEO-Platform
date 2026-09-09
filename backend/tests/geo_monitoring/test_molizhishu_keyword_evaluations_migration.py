"""0059 模力指数 keywordEvaluations 结构化列迁移契约测试（SQLite 在线执行）。

0059 增加 ``geo_observation.provider_keyword_evaluations_json`` 可空 JSON 列，并将
``geo_brand_sentiment_phrase.confidence`` 放宽为可空。迁移不扫描历史
``raw_response_json``、不更新旧行；downgrade 拒绝。用最小前置表验证在线 upgrade
路径（SQLite 走 batch alter）。
"""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260901_0059_geo_monitoring_molizhishu_keyword_evaluations.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0059", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_pre_0059_tables(connection) -> None:
    metadata = sa.MetaData()
    sa.Table(
        "geo_observation",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("raw_response_json", sa.JSON(), nullable=True),
    )
    sa.Table(
        "geo_brand_sentiment_phrase",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("confidence", sa.Numeric(8, 4), nullable=False),
    )
    metadata.create_all(connection)


def test_0059_adds_provider_json_and_makes_confidence_nullable(monkeypatch):
    migration = _load_migration()
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        _create_pre_0059_tables(connection)
        connection.execute(
            sa.text(
                "INSERT INTO geo_observation (id, raw_response_json) "
                "VALUES (100000000001, :raw)"
            ),
            {"raw": '{"data":{"keywordEvaluations":[]}}'},
        )
        operations = Operations(MigrationContext.configure(connection))
        monkeypatch.setattr(migration, "op", operations)
        migration.upgrade()

        inspector = sa.inspect(connection)
        observation = {c["name"]: c for c in inspector.get_columns("geo_observation")}
        phrases = {c["name"]: c for c in inspector.get_columns("geo_brand_sentiment_phrase")}
        assert observation["provider_keyword_evaluations_json"]["nullable"] is True
        assert phrases["confidence"]["nullable"] is True
        old_row = connection.execute(
            sa.text(
                "SELECT provider_keyword_evaluations_json "
                "FROM geo_observation WHERE id = 100000000001"
            )
        ).one()
        assert old_row[0] is None


def test_0059_downgrade_refuses(monkeypatch):
    migration = _load_migration()
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        _create_pre_0059_tables(connection)
        operations = Operations(MigrationContext.configure(connection))
        monkeypatch.setattr(migration, "op", operations)
        try:
            migration.downgrade()
        except RuntimeError as exc:
            assert "restore the pre-release database backup" in str(exc)
        else:
            raise AssertionError("downgrade must refuse with RuntimeError")
