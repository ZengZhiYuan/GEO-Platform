"""作品引用追踪监测域模型回归测试。"""

from app.core.database import Base
from app.geo_monitoring import models as monitoring_models  # noqa: F401
from app.geo_monitoring.observation_models import ObservationCitation


def test_work_tracking_tables_belong_to_monitoring_metadata():
    assert "geo_tracked_work" in Base.metadata.tables
    assert "geo_tracked_work_url_alias" in Base.metadata.tables


def test_tracked_work_recheck_indexes_match_scheduler_due_scan():
    table = Base.metadata.tables["geo_tracked_work"]
    indexes = {index.name: index for index in table.indexes}

    postgres_index = indexes["ix_geo_tracked_work_recheck"]
    assert str(postgres_index.expressions[0]) == "next_check_at ASC NULLS FIRST"
    assert postgres_index.expressions[1].name == "id"
    assert str(postgres_index.dialect_options["postgresql"]["where"]) == (
        "is_deleted = false"
    )

    sqlite_index = indexes["ix_geo_tracked_work_recheck_sqlite"]
    assert [column.name for column in sqlite_index.expressions] == [
        "next_check_at",
        "id",
    ]
    assert str(sqlite_index.dialect_options["sqlite"]["where"]) == ("is_deleted = 0")


def test_work_and_citation_models_expose_dispatch_and_match_indexes():
    work_table = Base.metadata.tables["geo_tracked_work"]
    assert "link_check_dispatch_token" in work_table.c

    citation_indexes = {
        index.name: index for index in ObservationCitation.__table__.indexes
    }
    assert "ix_geo_observation_citation_match_hash_observation" in citation_indexes

    legacy_index = citation_indexes[
        "ix_geo_observation_citation_legacy_url_observation"
    ]
    assert str(legacy_index.expressions[0]) == "substr(normalized_url, 1, 256)"
    assert legacy_index.expressions[1].name == "observation_id"
    assert "url_match_version IS NULL" in str(
        legacy_index.dialect_options["postgresql"]["where"]
    )


def test_tracked_work_has_author_column():
    table = Base.metadata.tables["geo_tracked_work"]
    assert "author" in table.c
    assert table.c.author.nullable is True


def test_title_match_derived_columns_and_indexes_exist():
    work_table = Base.metadata.tables["geo_tracked_work"]
    assert work_table.c.title_match_value.nullable is True
    assert ObservationCitation.__table__.c.title_match_value.nullable is True

    work_index = {
        index.name: index for index in work_table.indexes
    }["ix_geo_tracked_work_project_title_match"]
    rendered = [str(expression) for expression in work_index.expressions]
    assert rendered[0].endswith("project_id")
    assert rendered[1] == "substr(title_match_value, 1, 128)"
    assert rendered[2].endswith(".id")
    assert "is_deleted = false" in str(
        work_index.dialect_options["postgresql"]["where"]
    )

    citation_index = {
        index.name: index for index in ObservationCitation.__table__.indexes
    }["ix_geo_observation_citation_title_match_observation"]
    citation_rendered = [
        str(expression) for expression in citation_index.expressions
    ]
    assert citation_rendered[0] == "substr(title_match_value, 1, 128)"
    assert citation_rendered[1].endswith(".observation_id")
    assert str(citation_index.dialect_options["postgresql"]["where"]) == (
        "title_match_value IS NOT NULL"
    )


def test_project_projection_state_exposes_matching_control_fields():
    table = Base.metadata.tables["geo_work_citation_project_projection_state"]
    assert table.c.matching_policy_code.nullable is False
    assert table.c.matching_generation.nullable is False
    assert table.c.matching_published_generation.nullable is False
    check_names = {
        constraint.name for constraint in table.constraints if constraint.name
    }
    assert "ck_geo_work_citation_project_state_matching_policy" in check_names
    assert (
        "ck_geo_work_citation_project_state_matching_published" in check_names
    )
