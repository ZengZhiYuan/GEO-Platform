"""Expand schema 兼容：MonitorRun 可空字段、0029/0030 revision、离线 SQL 约束。"""

from __future__ import annotations

import re
from importlib.util import find_spec
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint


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
        "target_scope_version",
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


# ---------------------------------------------------------------------------
# Contract 0031：legacy 12 表物理删除 + 情感表重命名（设计 §3.1 / §3.2 / §6.3）
# ---------------------------------------------------------------------------

MIGRATION_0031 = "20260805_0031-geo_monitoring_0031_legacy_schema_contract.py"
CONTRACT_DROPPED_TABLES = {
    "geo_answer_citation",
    "geo_answer_brand_result",
    "geo_answer_reasoning",
    "geo_answer_provider_brand_ranking",
    "geo_brand_sentiment_extraction",
    "geo_brand_sentiment_phrase",
    "geo_answer",
    "geo_query_task",
    "geo_metric_snapshot",
    "geo_platform_analysis",
    "geo_source_stat",
    "geo_prompt_competitiveness",
}


def contract_0031_schema_changes() -> tuple[set[str], tuple[str, ...]]:
    """解析 0031 upgrade：返回 (drop_table 集合, rename_table 参数序列)。"""
    path = VERSIONS_DIR / MIGRATION_0031
    if not path.is_file():
        return set(), ()
    text = path.read_text(encoding="utf-8")
    upgrade_body = text.split("def downgrade", 1)[0]
    dropped = set(
        re.findall(r'op\.drop_table\(\s*["\']([^"\']+)["\']', upgrade_body)
    )
    rename_pairs = re.findall(
        r'op\.rename_table\(\s*["\']([^"\']+)["\']\s*,\s*["\']([^"\']+)["\']',
        upgrade_body,
    )
    renamed = tuple(name for pair in rename_pairs for name in pair)
    return dropped, renamed


def test_contract_migration_drops_only_legacy_tables():
    dropped, renamed = contract_0031_schema_changes()
    assert dropped == CONTRACT_DROPPED_TABLES
    assert renamed == ("geo_observation_sentiment_phrase", "geo_brand_sentiment_phrase")


def _table_ddl_signature(table) -> tuple:
    """列 / 约束 / 索引的结构签名（用于 0031 前后存活表 DDL 对比）。"""
    columns = tuple((c.name, str(c.type), c.nullable) for c in table.columns)
    constraints = tuple(
        (
            constraint.name,
            constraint.__class__.__name__,
            tuple(col.name for col in constraint.columns),
            str(getattr(constraint, "sqltext", "")).replace(" ", "").lower(),
        )
        for constraint in table.constraints
        if constraint.name is not None
    )
    indexes = tuple(
        (index.name, index.unique, tuple(c.name for c in index.columns))
        for index in table.indexes
    )
    return (columns, constraints, indexes)


def _fact_tables_snapshot(*, sentiment_table_name: str) -> dict[str, tuple]:
    """Observation 事实表元数据快照（情感表按指定名称登记）。"""
    from app.geo_monitoring import observation_models

    snapshot: dict[str, tuple] = {}
    for table in observation_models.NEW_FACT_TABLES:
        name = (
            sentiment_table_name
            if table.name == "geo_brand_sentiment_phrase"
            else table.name
        )
        snapshot[name] = _table_ddl_signature(table)
    return snapshot


def surviving_table_ddl_equal(
    before_0031: dict[str, tuple],
    after_0031: dict[str, tuple],
) -> bool:
    """0031 前后存活表结构（列/约束/索引）完全一致；仅情感表名变更。"""
    before_survivors = {
        name: signature
        for name, signature in before_0031.items()
        if name != "geo_observation_sentiment_phrase"
    }
    after_survivors = {
        name: signature
        for name, signature in after_0031.items()
        if name != "geo_brand_sentiment_phrase"
    }
    return before_survivors == after_survivors


def test_surviving_tables_untouched_by_contract_migration():
    # 0031 只允许 drop_table / rename_table：不允许任何结构性改动存活表
    path = VERSIONS_DIR / MIGRATION_0031
    assert path.is_file(), f"missing migration {path.name}"
    text = path.read_text(encoding="utf-8")
    upgrade_body = text.split("def downgrade", 1)[0]

    assert "op.create_table(" not in upgrade_body
    assert "op.create_index(" not in upgrade_body
    assert "op.create_foreign_key(" not in upgrade_body
    assert "op.add_column(" not in upgrade_body
    assert "op.drop_column(" not in upgrade_body
    assert "op.alter_column(" not in upgrade_body
    assert "op.execute(" not in upgrade_body
    assert re.search(r"\bCASCADE\b", upgrade_body) is None
    ops = set(re.findall(r"op\.(\w+)\(", upgrade_body))
    assert ops <= {"drop_table", "rename_table"}

    # 对比 0031 前后 metadata：存活表结构（列/约束/索引）完全一致
    before_0031 = _fact_tables_snapshot(
        sentiment_table_name="geo_observation_sentiment_phrase"
    )
    after_0031 = _fact_tables_snapshot(
        sentiment_table_name="geo_brand_sentiment_phrase"
    )
    assert surviving_table_ddl_equal(before_0031, after_0031)
    # 旧 12 表名不得出现在存活事实表快照中（geo_brand_sentiment_phrase 除外——
    # 它是重命名后的存活情感表名，不属于遗留残留）
    legacy_leftovers = (set(after_0031) & CONTRACT_DROPPED_TABLES) - {
        "geo_brand_sentiment_phrase"
    }
    assert not legacy_leftovers
    # 重命名表在前后都存在，且结构签名一致（仅表名变更）
    assert (
        before_0031["geo_observation_sentiment_phrase"]
        == after_0031["geo_brand_sentiment_phrase"]
    )


def _migration_0029_sentiment_columns() -> set[str]:
    """0029 创建的 geo_observation_sentiment_phrase 列名集合。"""
    text = (VERSIONS_DIR / MIGRATION_0029).read_text(encoding="utf-8")
    block = text.split(
        'op.create_table(\n        "geo_observation_sentiment_phrase",', 1
    )[1]
    block = block.split("\n    )", 1)[0]
    return set(re.findall(r'sa\.Column\("([^"]+)"', block))


def test_renamed_sentiment_table_keeps_columns_and_constraints():
    from app.geo_monitoring.observation_models import BrandSentimentPhrase

    table = BrandSentimentPhrase.__table__
    assert table.name == "geo_brand_sentiment_phrase"
    assert {c.name for c in table.columns} == {
        "id",
        "observation_brand_id",
        "sentiment",
        "raw_phrase",
        "normalized_phrase",
        "evidence_text",
        "confidence",
        "extraction_model_provider",
        "extraction_model_name",
        "extraction_version",
        # 0065 第一期评价词引用溯源：可重建的解析元数据（NULL=未处理）
        "citation_resolution_json",
    }
    # 约束/索引名称保留旧前缀为设计 §3.2 接受的偏差
    check_names = {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert check_names == {
        "ck_geo_observation_sentiment_phrase_id_range",
        "ck_geo_observation_sentiment_phrase_brand_id_range",
        "ck_geo_observation_sentiment_phrase_sentiment",
    }
    unique_names = {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert unique_names == {"uq_geo_observation_sentiment_phrase_brand_sent_norm"}
    index_names = {index.name for index in table.indexes}
    assert index_names == {
        "ix_geo_observation_sentiment_phrase_brand_sentiment",
        "ix_geo_observation_sentiment_phrase_sentiment_norm",
    }
    # 与 0029 创建的定义一致（设计 §6.3），并允许后续增量迁移新增可空列
    assert _migration_0029_sentiment_columns() | {
        "citation_resolution_json"
    } == {c.name for c in table.columns}
