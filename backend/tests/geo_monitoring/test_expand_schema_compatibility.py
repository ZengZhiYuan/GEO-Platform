"""Expand schema 兼容：MonitorRun 可空字段、0029 revision、离线 SQL 约束。"""

from __future__ import annotations

import re
import re
from importlib.util import find_spec
from pathlib import Path

import pytest


VERSIONS_DIR = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions"
)
MIGRATION_GLOB = "20260730_0029-geo_monitoring_0029_observation_facts.py"


def test_monitor_run_exposes_nullable_fact_version_fields():
    assert find_spec("app.geo_monitoring.models") is not None
    from app.geo_monitoring.models import MonitorRun

    columns = MonitorRun.__table__.c
    for name in (
        "brand_scope_version",
        "fact_schema_version",
        "normalization_version",
        "metric_version",
        "fact_integrity_status",
        "fact_integrity_checked_at",
        "fact_integrity_report_json",
    ):
        assert name in columns
        assert columns[name].nullable is True


def test_alembic_0029_revision_exists_and_chains_from_0028():
    path = VERSIONS_DIR / MIGRATION_GLOB
    assert path.is_file(), f"missing migration {path.name}"
    text = path.read_text(encoding="utf-8")
    assert 'revision = "geo_monitoring_0029"' in text
    assert 'down_revision = "geo_monitoring_0028"' in text


def test_expand_migration_creates_expected_tables_without_fk_or_identity():
    path = VERSIONS_DIR / MIGRATION_GLOB
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    upgrade_body = text.split("def downgrade", 1)[0]

    for table in (
        "geo_id_segment",
        "geo_observation",
        "geo_collection_attempt",
        "geo_brand_identity",
        "geo_brand_identity_alias",
        "geo_run_brand_scope",
        "geo_observation_brand",
        "geo_observation_citation",
        "geo_observation_sentiment_phrase",
        "geo_observation_analysis_state",
        "geo_platform_insight",
    ):
        assert table in upgrade_body

    # 无新库级外键；无 GENERATED ... AS IDENTITY / SERIAL / nextval / autoincrement=True
    assert "ForeignKeyConstraint" not in upgrade_body
    assert "sa.ForeignKey" not in upgrade_body
    assert "op.create_foreign_key" not in upgrade_body
    assert "GENERATED" not in upgrade_body.upper()
    assert " AS IDENTITY" not in upgrade_body.upper()
    assert re.search(r"\bSERIAL\b", upgrade_body.upper()) is None
    assert "nextval" not in upgrade_body.lower()
    assert "autoincrement=True" not in upgrade_body

    # Expand：upgrade 不 drop/rename 旧业务表
    assert "op.drop_table(" not in upgrade_body
    assert "op.rename_table(" not in upgrade_body
    assert "DROP TABLE" not in upgrade_body.upper()
    for old_table in (
        "geo_query_task",
        "geo_answer",
        "geo_answer_citation",
        "geo_brand_sentiment_phrase",
    ):
        assert f'drop_table("{old_table}"' not in text
        assert f"drop_table('{old_table}'" not in text


def test_expand_migration_does_not_seed_namespace_rows():
    path = VERSIONS_DIR / MIGRATION_GLOB
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "op.bulk_insert" not in text
    assert "INSERT INTO geo_id_segment" not in text
    assert "insert into geo_id_segment" not in text.lower()


def test_env_py_imports_observation_models():
    env_path = Path(__file__).resolve().parents[2] / "alembic" / "env.py"
    text = env_path.read_text(encoding="utf-8")
    assert "observation_models" in text
