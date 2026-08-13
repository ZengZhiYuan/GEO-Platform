def test_geo_generate_package_importable():
    import app.geo_generate  # noqa: F401
    import app.geo_generate.articles.models as articles_models
    import app.geo_generate.assets.models as assets_models
    import app.geo_generate.competitors.models as competitors_models
    import app.geo_generate.knowledge.models as knowledge_models
    import app.geo_generate.materials.models as materials_models
    import app.geo_generate.optimization.models as optimization_models
    import app.geo_generate.skeleton.models as skeleton_models
    import app.geo_generate.tasks.models as tasks_models

    assert articles_models is not None
    assert assets_models is not None
    assert competitors_models is not None
    assert knowledge_models is not None
    assert materials_models is not None
    assert optimization_models is not None
    assert skeleton_models is not None
    assert tasks_models is not None


from sqlalchemy import CHAR, ForeignKeyConstraint, String

from app.core.database import Base
import app.geo_generate.materials.models  # noqa: F401
import app.geo_generate.knowledge.models  # noqa: F401
import app.geo_generate.tasks.models  # noqa: F401
import app.geo_generate.competitors.models  # noqa: F401
import app.geo_generate.assets.models  # noqa: F401
import app.geo_generate.optimization.models  # noqa: F401
import app.geo_generate.articles.models  # noqa: F401
import app.geo_generate.skeleton.models  # noqa: F401
from app.geo_generate.materials.schemas import MaterialStatus
from app.geo_monitoring.models import Brand


EXPECTED_TABLES = {
    "geo_brand_material",
    "geo_brand_kb_item",
    "geo_brand_kb_revision",
    "geo_brand_kb_task",
    "geo_competitor_kb",
    "geo_kb_image_group",
    "geo_kb_image",
    "geo_kb_link",
    "geo_optimization_analysis",
    "geo_optimization_issue",
    "geo_generate_article",
}


def test_generate_tables_registered_without_foreign_keys():
    for name in EXPECTED_TABLES:
        assert name in Base.metadata.tables
        table = Base.metadata.tables[name]
        fks = [c for c in table.constraints if isinstance(c, ForeignKeyConstraint)]
        assert fks == [], name


def test_article_workbench_checks_and_unique():
    analysis = Base.metadata.tables["geo_optimization_analysis"]
    issue = Base.metadata.tables["geo_optimization_issue"]
    article = Base.metadata.tables["geo_generate_article"]

    analysis_checks = {
        c.name: str(c.sqltext) for c in analysis.constraints if hasattr(c, "sqltext")
    }
    assert "pending" in analysis_checks["ck_geo_optimization_analysis_status"]
    assert "period_end" in analysis_checks["ck_geo_optimization_analysis_period"]

    issue_uniques = {
        c.name for c in issue.constraints if c.__class__.__name__ == "UniqueConstraint"
    }
    assert "uq_geo_optimization_issue_analysis_prompt" in issue_uniques
    issue_checks = {
        c.name: str(c.sqltext) for c in issue.constraints if hasattr(c, "sqltext")
    }
    assert "high" in issue_checks["ck_geo_optimization_issue_priority"]

    article_checks = {
        c.name: str(c.sqltext) for c in article.constraints if hasattr(c, "sqltext")
    }
    assert "generating" in article_checks["ck_geo_generate_article_status"]
    assert "optimization_snapshot" in article.c
    assert "optimization" not in article.c


def test_article_workbench_indexes_exist():
    analysis_idx = {i.name for i in Base.metadata.tables["geo_optimization_analysis"].indexes}
    issue_idx = {i.name for i in Base.metadata.tables["geo_optimization_issue"].indexes}
    article_idx = {i.name for i in Base.metadata.tables["geo_generate_article"].indexes}

    assert "ix_geo_optimization_analysis_project_status_period" in analysis_idx
    assert "ix_geo_optimization_issue_analysis" in issue_idx
    assert "ix_geo_generate_article_project_created" in article_idx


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
