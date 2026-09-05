"""Observation 事实 ORM：主键、无 FK、索引与 PlatformInsight 边界。"""

from __future__ import annotations

from importlib.util import find_spec

import pytest
from sqlalchemy import CheckConstraint


FACT_ID_RANGE_SQL = "id BETWEEN 100000000000 AND 999999999999"
LOGICAL_FACT_ID_COLUMNS = {
    "geo_collection_attempt": ("observation_id",),
    "geo_brand_identity_alias": ("brand_identity_id",),
    "geo_run_brand_scope": ("brand_identity_id",),
    "geo_observation_brand": ("observation_id", "run_brand_scope_id"),
    "geo_observation_citation": ("observation_id",),
    "geo_brand_sentiment_phrase": ("observation_brand_id",),
    "geo_observation_analysis_state": ("observation_id", "observation_brand_id"),
}
LEGACY_ID_COLUMNS = {
    "geo_observation": ("project_id", "run_id", "prompt_id"),
    "geo_brand_identity": ("project_id", "configured_brand_id"),
    "geo_brand_identity_alias": ("project_id",),
    "geo_run_brand_scope": ("run_id", "configured_brand_id_snapshot"),
    "geo_platform_insight": ("run_id",),
}
FORBIDDEN_PLATFORM_INSIGHT_COLUMNS = {
    "mention_rate",
    "top_n_rate",
    "topn_rate",
    "sov",
    "share_of_voice",
    "rank_score",
    "average_rank",
    "avg_rank",
    "mention_count",
    "rank_no",
}


def _require_observation_models():
    assert find_spec("app.geo_monitoring.observation_models") is not None
    from app.geo_monitoring import observation_models

    return observation_models


def test_analysis_state_uses_two_portable_partial_unique_indexes():
    models = _require_observation_models()
    table = models.ObservationAnalysisState.__table__
    names = {index.name for index in table.indexes if index.unique}
    assert names == {
        "uq_geo_analysis_state_observation_analyzer",
        "uq_geo_analysis_state_brand_analyzer",
    }
    for index in table.indexes:
        if not index.unique:
            continue
        # portable partial unique: both PG and SQLite WHERE dialects present
        assert index.dialect_options["postgresql"]["where"] is not None
        assert index.dialect_options["sqlite"]["where"] is not None


def test_new_fact_tables_have_no_foreign_keys():
    models = _require_observation_models()
    for table in models.NEW_FACT_TABLES:
        assert not table.foreign_key_constraints, table.name


def test_fact_primary_keys_have_no_default_or_autoincrement():
    models = _require_observation_models()
    for table in models.NEW_FACT_TABLES:
        id_col = table.c.id
        assert id_col.primary_key
        assert id_col.autoincrement is False
        assert id_col.server_default is None
        assert id_col.default is None


def test_fact_ids_have_twelve_digit_range_checks():
    models = _require_observation_models()
    for table in models.NEW_FACT_TABLES:
        check_sql = {
            str(c.sqltext).replace(" ", "").lower()
            for c in table.constraints
            if isinstance(c, CheckConstraint)
        }
        normalized = FACT_ID_RANGE_SQL.replace(" ", "").lower()
        assert any(normalized in sql for sql in check_sql), (
            f"{table.name} missing id range CHECK; found={check_sql}"
        )


def test_logical_fact_id_columns_have_range_checks():
    models = _require_observation_models()
    tables_by_name = {t.name: t for t in models.NEW_FACT_TABLES}
    for table_name, columns in LOGICAL_FACT_ID_COLUMNS.items():
        table = tables_by_name[table_name]
        check_blob = " ".join(
            str(c.sqltext).replace(" ", "").lower()
            for c in table.constraints
            if isinstance(c, CheckConstraint)
        )
        for column in columns:
            needle = f"{column}between100000000000and999999999999"
            # nullable observation_brand_id may allow NULL
            nullable_needle = (
                f"({column}isnullor{column}between100000000000and999999999999)"
            )
            assert needle in check_blob or nullable_needle in check_blob, (
                f"{table_name}.{column} missing 12-bit range CHECK"
            )


def test_legacy_dimension_ids_are_not_twelve_digit_checked():
    models = _require_observation_models()
    tables_by_name = {t.name: t for t in models.NEW_FACT_TABLES}
    for table_name, columns in LEGACY_ID_COLUMNS.items():
        table = tables_by_name[table_name]
        check_blob = " ".join(
            str(c.sqltext).replace(" ", "").lower()
            for c in table.constraints
            if isinstance(c, CheckConstraint)
        )
        for column in columns:
            assert f"{column}between100000000000" not in check_blob, (
                f"{table_name}.{column} must not use 12-bit CHECK"
            )


def test_observation_unique_and_indexes_match_design():
    models = _require_observation_models()
    table = models.Observation.__table__
    unique_names = {c.name for c in table.constraints if c.__class__.__name__ == "UniqueConstraint"}
    assert "uq_geo_observation_run_prompt_platform" in unique_names
    index_names = {index.name for index in table.indexes}
    assert "ix_geo_observation_project_run_prompt_platform_status" in index_names
    assert "ix_geo_observation_project_prompt_platform_collected" in index_names
    assert "ix_geo_observation_run_status_valid_brand" in index_names


def test_collection_attempt_provider_partial_unique_index():
    models = _require_observation_models()
    table = models.CollectionAttempt.__table__
    unique_names = {c.name for c in table.constraints if c.__class__.__name__ == "UniqueConstraint"}
    assert "uq_geo_collection_attempt_observation_no" in unique_names
    index_by_name = {index.name: index for index in table.indexes}
    assert "uq_geo_collection_attempt_provider_task" in index_by_name
    provider_index = index_by_name["uq_geo_collection_attempt_provider_task"]
    assert provider_index.unique
    cols = [c.name for c in provider_index.columns]
    assert cols == ["provider_mode", "provider_task_id", "provider_subtask_id"]


def test_brand_identity_unique_includes_normalization_version():
    models = _require_observation_models()
    table = models.BrandIdentity.__table__
    uniques = [
        c
        for c in table.constraints
        if c.__class__.__name__ == "UniqueConstraint"
    ]
    assert any(
        [col.name for col in u.columns]
        == ["project_id", "normalization_version", "canonical_key"]
        for u in uniques
    )


def test_brand_identity_alias_dual_uniques():
    models = _require_observation_models()
    table = models.BrandIdentityAlias.__table__
    unique_col_sets = {
        tuple(col.name for col in u.columns)
        for u in table.constraints
        if u.__class__.__name__ == "UniqueConstraint"
    }
    assert ("project_id", "normalization_version", "normalized_alias_key") in unique_col_sets
    assert ("brand_identity_id", "raw_name", "alias_source") in unique_col_sets


def test_platform_insight_excludes_deterministic_kpi_columns():
    models = _require_observation_models()
    columns = set(models.PlatformInsight.__table__.c.keys())
    overlap = columns & FORBIDDEN_PLATFORM_INSIGHT_COLUMNS
    assert not overlap
    required = {
        "id",
        "run_id",
        "platform_code",
        "insight_code",
        "analysis_version",
        "status",
        "content_json",
        "model_provider",
        "model_name",
        "error_code",
        "error_message",
    }
    assert required.issubset(columns)


def test_observation_models_inherit_segment_id_base():
    models = _require_observation_models()
    from app.models.segment_id import SegmentIdBaseModel

    for cls in (
        models.Observation,
        models.CollectionAttempt,
        models.BrandIdentity,
        models.BrandIdentityAlias,
        models.RunBrandScope,
        models.ObservationBrand,
        models.ObservationCitation,
        models.BrandSentimentPhrase,
        models.ObservationAnalysisState,
        models.PlatformInsight,
    ):
        assert issubclass(cls, SegmentIdBaseModel)


def test_geo_id_segment_model_has_no_foreign_keys():
    from app.models.id_segment import IdSegmentAllocation

    assert not IdSegmentAllocation.__table__.foreign_key_constraints


def test_provider_keyword_evaluations_and_nullable_sentiment_confidence_contract():
    models = _require_observation_models()
    observation = models.Observation.__table__.c
    phrases = models.BrandSentimentPhrase.__table__.c

    assert "provider_keyword_evaluations_json" in observation
    assert observation.provider_keyword_evaluations_json.nullable is True
    assert phrases.confidence.nullable is True
