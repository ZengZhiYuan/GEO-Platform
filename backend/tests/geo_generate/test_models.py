from sqlalchemy import CHAR, ForeignKeyConstraint, String

import app.geo_generate.models as generate_models
from app.core.database import Base
from app.geo_generate.schemas.common import MaterialStatus
from app.geo_monitoring.models import Brand
from app.geo_monitoring.observation_models import ObservationCitation


def test_geo_generate_package_importable():
    assert generate_models is not None


EXPECTED_TABLES = {
    "geo_brand_material",
    "geo_brand_kb_item",
    "geo_brand_kb_revision",
    "geo_brand_kb_task",
    "geo_competitor_kb",
    "geo_kb_image_group",
    "geo_kb_image",
    "geo_kb_link",
    "geo_tracked_work",
    "geo_tracked_work_url_alias",
}


def test_generate_tables_registered_without_foreign_keys():
    for name in EXPECTED_TABLES:
        assert name in Base.metadata.tables
        table = Base.metadata.tables[name]
        fks = [c for c in table.constraints if isinstance(c, ForeignKeyConstraint)]
        assert fks == [], name


def test_brand_has_logo_oss_id():
    assert "logo_oss_id" in Brand.__table__.c
    assert str(Brand.__table__.c.logo_oss_id.type) in {"VARCHAR(128)", "VARCHAR"}


# SHA-256 摘要字段：人工决策保留 VARCHAR(64)/String(64)，对齐监测侧
# content_hash/checksum，禁止退回定长 CHAR(64)（会引入尾部空格填充）。
HASH_COLUMNS = {
    "geo_brand_material": "content_hash",
    "geo_brand_kb_revision": "content_hash",
    "geo_brand_kb_task": "input_hash",
    "geo_competitor_kb": "content_hash",
}


def test_hash_columns_use_varchar_64_not_char():
    for table_name, column_name in HASH_COLUMNS.items():
        column = Base.metadata.tables[table_name].c[column_name]
        assert isinstance(column.type, String), (table_name, column_name)
        assert not isinstance(column.type, CHAR), (table_name, column_name)
        assert column.type.length == 64, (table_name, column_name)
        assert str(column.type) == "VARCHAR(64)", (table_name, column_name)


# 部分唯一索引均须同时提供 postgresql_where 与 sqlite_where，
# 保证 SQLite 测试环境与 PostgreSQL 生产环境的部分唯一约束语义一致。
# 第一版不做任务执行态互斥，故不包含 uq_geo_brand_kb_task_running。
PARTIAL_UNIQUE_INDEXES = {
    "geo_brand_kb_revision": (
        "uq_geo_brand_kb_revision_task_item_ready",
        "status = 'ready' AND is_deleted = false",
        "status = 'ready' AND is_deleted = 0",
    ),
    "geo_kb_image_group": (
        "uq_geo_kb_image_group_project_name",
        "is_deleted = false",
        "is_deleted = 0",
    ),
}


def test_brand_kb_task_has_no_running_unique_index():
    table = Base.metadata.tables["geo_brand_kb_task"]
    index_names = {index.name for index in table.indexes}
    assert "uq_geo_brand_kb_task_running" not in index_names


def test_brand_material_status_check_includes_used():
    table = Base.metadata.tables["geo_brand_material"]
    checks = {c.name: str(c.sqltext) for c in table.constraints if hasattr(c, "sqltext")}
    sql = checks["ck_geo_brand_material_status"]
    assert "used" in sql
    assert MaterialStatus.USED == "used"


def test_brand_kb_task_type_check_uses_work_kinds():
    table = Base.metadata.tables["geo_brand_kb_task"]
    checks = {c.name: str(c.sqltext) for c in table.constraints if hasattr(c, "sqltext")}
    sql = checks["ck_geo_brand_kb_task_task_type"]
    for value in (
        "material_vectorize",
        "kb_rebuild",
        "kb_manual",
        "competitor_vectorize",
    ):
        assert value in sql
    assert "target_kb" not in sql
    assert "competitor_kb" not in sql


def test_partial_unique_indexes_have_both_dialect_where_clauses():
    for table_name, (
        index_name,
        expected_pg_where,
        expected_sqlite_where,
    ) in PARTIAL_UNIQUE_INDEXES.items():
        table = Base.metadata.tables[table_name]
        indexes_by_name = {index.name: index for index in table.indexes}
        assert index_name in indexes_by_name, (table_name, index_name)
        index = indexes_by_name[index_name]
        assert index.unique

        pg_where = index.dialect_options["postgresql"]["where"]
        sqlite_where = index.dialect_options["sqlite"]["where"]
        assert pg_where is not None, (table_name, index_name)
        assert sqlite_where is not None, (table_name, index_name)
        assert str(pg_where) == expected_pg_where, (table_name, index_name)
        assert str(sqlite_where) == expected_sqlite_where, (table_name, index_name)


def test_tracked_work_recheck_index_matches_scheduler_due_scan():
    table = Base.metadata.tables["geo_tracked_work"]
    indexes = {index.name: index for index in table.indexes}
    index = indexes["ix_geo_tracked_work_recheck"]

    assert str(index.expressions[0]) == "next_check_at ASC NULLS FIRST"
    assert index.expressions[1].name == "id"
    assert str(index.dialect_options["postgresql"]["where"]) == (
        "is_deleted = false"
    )

    sqlite_index = indexes["ix_geo_tracked_work_recheck_sqlite"]
    assert [column.name for column in sqlite_index.expressions] == [
        "next_check_at",
        "id",
    ]
    assert str(sqlite_index.dialect_options["sqlite"]["where"]) == (
        "is_deleted = 0"
    )


def test_tracked_work_has_dispatch_token_and_citation_has_legacy_lookup_index():
    work_table = Base.metadata.tables["geo_tracked_work"]
    assert "link_check_dispatch_token" in work_table.c

    citation_table = ObservationCitation.__table__
    indexes = {index.name: index for index in citation_table.indexes}
    index = indexes["ix_geo_observation_citation_legacy_url_observation"]
    assert str(index.expressions[0]) == "substr(normalized_url, 1, 256)"
    assert index.expressions[1].name == "observation_id"
    assert "url_match_version IS NULL" in str(
        index.dialect_options["postgresql"]["where"]
    )
