"""Expand schema 兼容：MonitorRun 可空字段、0029/0030 revision、离线 SQL 约束。"""

from __future__ import annotations

import re
from importlib.util import find_spec
from pathlib import Path

import pytest


VERSIONS_DIR = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions"
)
MIGRATION_0029 = "20260730_0029-geo_monitoring_0029_observation_facts.py"
MIGRATION_0030 = "20260730_0030-geo_monitoring_0030_cutover_support.py"
MIGRATION_GLOB = MIGRATION_0029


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


def test_alembic_0030_revision_exists_and_chains_from_0029():
    path = VERSIONS_DIR / MIGRATION_0030
    assert path.is_file(), f"missing migration {path.name}"
    text = path.read_text(encoding="utf-8")
    assert 'revision = "geo_monitoring_0030"' in text
    assert 'down_revision = "geo_monitoring_0029"' in text


def test_cutover_0030_only_adds_eligible_index_without_destructive_ops():
    path = VERSIONS_DIR / MIGRATION_0030
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    upgrade_body = text.split("def downgrade", 1)[0]

    assert "ix_geo_monitor_run_fact_eligible" in upgrade_body
    assert 'op.create_index(' in upgrade_body
    assert "geo_monitor_run" in upgrade_body
    assert "fact_integrity_status = 'passed'" in upgrade_body
    assert "completed_at IS NOT NULL" in upgrade_body

    # 0030 非破坏：无 drop/rename/外键；不得创建 0031 或删旧表
    assert "op.drop_table(" not in upgrade_body
    assert "op.rename_table(" not in upgrade_body
    assert "op.drop_column(" not in upgrade_body
    assert "DROP TABLE" not in upgrade_body.upper()
    assert "ForeignKeyConstraint" not in upgrade_body
    assert "sa.ForeignKey" not in upgrade_body
    assert "op.create_foreign_key" not in upgrade_body
    assert "geo_monitoring_0031" not in text

    # 只允许这一个新索引名出现在 create_index 目标中
    created = re.findall(
        r'op\.create_index\(\s*["\']([^"\']+)["\']',
        upgrade_body,
    )
    assert created == ["ix_geo_monitor_run_fact_eligible"]


def test_cutover_0030_preserves_legacy_tables_after_0029():
    """0029→0030 后旧业务表仍应存在于 Expand 链中（0030 不删表）。"""
    text_0029 = (VERSIONS_DIR / MIGRATION_0029).read_text(encoding="utf-8")
    text_0030 = (VERSIONS_DIR / MIGRATION_0030).read_text(encoding="utf-8")
    for old_table in (
        "geo_query_task",
        "geo_answer",
        "geo_answer_citation",
        "geo_brand_sentiment_phrase",
    ):
        assert f'drop_table("{old_table}"' not in text_0029
        assert f'drop_table("{old_table}"' not in text_0030
        assert f"drop_table('{old_table}'" not in text_0030


MIGRATION_0030_COVERING = (
    "20260802_0030c-geo_monitoring_0030_covering.py"
)
COVERING_INDEX_NAMES = [
    "ix_geo_observation_brand_obs_mentioned_ranked",
    "ix_geo_analysis_state_obs_brand_status",
    "ix_geo_analysis_state_obs_sentiment_status",
]


def test_metric_covering_revision_chains_from_0030_not_named_0031():
    path = VERSIONS_DIR / MIGRATION_0030_COVERING
    assert path.is_file(), f"missing migration {path.name}"
    text = path.read_text(encoding="utf-8")
    assert 'revision = "geo_monitoring_0030_covering"' in text
    assert 'down_revision = "geo_monitoring_0030"' in text
    assert 'revision = "geo_monitoring_0031"' not in text
    assert "0031" not in path.name
    assert len("geo_monitoring_0030_covering") <= 32


def test_metric_covering_adds_explain_justified_indexes_only():
    path = VERSIONS_DIR / MIGRATION_0030_COVERING
    text = path.read_text(encoding="utf-8")
    upgrade_body = text.split("def downgrade", 1)[0]

    for name in COVERING_INDEX_NAMES:
        assert name in upgrade_body

    created = re.findall(
        r'op\.create_index\(\s*["\']([^"\']+)["\']',
        upgrade_body,
    )
    assert created == COVERING_INDEX_NAMES
    # 已存在索引的环境（版本仍停在 0030）可幂等通过，避免 DuplicateTable 阻断部署
    assert upgrade_body.count("if_not_exists=True") == len(COVERING_INDEX_NAMES)

    assert "is_mentioned = true" in upgrade_body or "is_mentioned = 1" in upgrade_body
    assert "rank_no IS NOT NULL" in upgrade_body
    assert "analyzer_code = 'brand'" in upgrade_body
    assert "observation_brand_id IS NULL" in upgrade_body
    assert "analyzer_code = 'sentiment'" in upgrade_body

    assert "op.drop_table(" not in upgrade_body
    assert "op.rename_table(" not in upgrade_body
    assert "op.drop_column(" not in upgrade_body
    assert "ForeignKeyConstraint" not in upgrade_body
    assert "sa.ForeignKey" not in upgrade_body
    assert "op.create_foreign_key" not in upgrade_body


def test_observation_models_declare_metric_covering_indexes():
    from app.geo_monitoring.observation_models import (
        ObservationAnalysisState,
        ObservationBrand,
    )

    brand_names = {idx.name for idx in ObservationBrand.__table__.indexes}
    state_names = {idx.name for idx in ObservationAnalysisState.__table__.indexes}
    assert "ix_geo_observation_brand_obs_mentioned_ranked" in brand_names
    assert "ix_geo_analysis_state_obs_brand_status" in state_names
    assert "ix_geo_analysis_state_obs_sentiment_status" in state_names
