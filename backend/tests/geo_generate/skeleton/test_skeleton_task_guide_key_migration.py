"""geo_generate_0009：骨架 task/guide 业务主键关联去重迁移专项测试。

验证 online 非空 guide 表删除孤儿行并回填 combo task、DDL 列/索引/约束
变更、offline --sql 不读取 guide 计数且不含数据清理/回填，以及迁移链单头。
"""

from __future__ import annotations

import importlib.util
from io import StringIO
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

BACKEND_DIR = Path(__file__).resolve().parents[3]
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"
MIGRATION_NAME = (
    "20260817_0046-geo_generate_0009_skeleton_task_guide_business_key.py"
)
MIGRATION_PATH = VERSIONS_DIR / MIGRATION_NAME

_OLD_GUIDE_DDL = """
CREATE TABLE geo_skeleton_article_guide (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    deleted_at DATETIME,
    is_deleted BOOLEAN NOT NULL DEFAULT 0,
    tenant_id INTEGER,
    created_by INTEGER,
    updated_by INTEGER,
    run_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    normalized_domain VARCHAR(255) NOT NULL,
    site_name VARCHAR(255),
    article_type_code VARCHAR(64) NOT NULL,
    article_type_name VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL,
    skip_reason TEXT,
    url_count INTEGER NOT NULL DEFAULT 0,
    citation_count INTEGER NOT NULL DEFAULT 0,
    ai_platform_counts JSON,
    fetch_total INTEGER,
    fetch_attempted INTEGER,
    fetch_succeeded INTEGER,
    fetch_skipped INTEGER,
    fetch_method_counts JSON,
    guide_markdown TEXT,
    guide_json JSON,
    llm_input_url_ids JSON,
    model_name VARCHAR(128),
    prompt_version INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT uq_geo_skeleton_article_guide_run_domain_type UNIQUE (run_id, normalized_domain, article_type_code),
    CONSTRAINT ck_geo_skeleton_article_guide_status CHECK (status IN ('succeeded','skipped'))
)
"""

_OLD_GUIDE_INDEX_DDL = """
CREATE INDEX ix_geo_skeleton_article_guide_project_domain_type
ON geo_skeleton_article_guide (project_id, normalized_domain, article_type_code)
"""

_OLD_TASK_DDL = """
CREATE TABLE geo_skeleton_task (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    deleted_at DATETIME,
    is_deleted BOOLEAN NOT NULL DEFAULT 0,
    tenant_id INTEGER,
    created_by INTEGER,
    updated_by INTEGER,
    run_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    kind VARCHAR(32) NOT NULL,
    normalized_domain VARCHAR(255) NOT NULL,
    article_type_code VARCHAR(64),
    site_name VARCHAR(255),
    article_type_name VARCHAR(64),
    input_snapshot JSON NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    attempt_count SMALLINT NOT NULL DEFAULT 0,
    dispatch_attempt_count INTEGER NOT NULL DEFAULT 0,
    dispatched_at DATETIME,
    next_dispatch_at DATETIME,
    lease_expires_at DATETIME,
    error_summary JSON,
    started_at DATETIME,
    completed_at DATETIME
)
"""

_OLD_TASK_INDEX_DDL = """
CREATE INDEX uq_geo_skeleton_task_classification_domain
ON geo_skeleton_task (run_id, normalized_domain)
WHERE kind = 'classification' AND is_deleted = 0
"""
CREATE_INDEX_UQ_COMBO = """
CREATE INDEX uq_geo_skeleton_task_combo_domain_type
ON geo_skeleton_task (run_id, normalized_domain, article_type_code)
WHERE kind = 'combo' AND is_deleted = 0
"""
CREATE_INDEX_RUN_KIND = """
CREATE INDEX ix_geo_skeleton_task_run_kind_status
ON geo_skeleton_task (run_id, kind, status, id)
"""
CREATE_INDEX_DISPATCH = """
CREATE INDEX ix_geo_skeleton_task_dispatch_due
ON geo_skeleton_task (status, next_dispatch_at, id)
"""
CREATE_INDEX_LEASE = """
CREATE INDEX ix_geo_skeleton_task_lease_due
ON geo_skeleton_task (status, lease_expires_at, id)
"""
CREATE_INDEX_TENANT_PROJECT = """
CREATE INDEX ix_geo_skeleton_task_tenant_project
ON geo_skeleton_task (tenant_id, project_id)
"""


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "geo_generate_0009_skeleton_task_guide_business_key", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _seed_old_tables(engine, *, with_guide: bool = False) -> None:
    with engine.begin() as conn:
        conn.execute(text(_OLD_TASK_DDL))
        for ddl in (
            _OLD_TASK_INDEX_DDL,
            CREATE_INDEX_UQ_COMBO,
            CREATE_INDEX_RUN_KIND,
            CREATE_INDEX_DISPATCH,
            CREATE_INDEX_LEASE,
            CREATE_INDEX_TENANT_PROJECT,
        ):
            conn.execute(text(ddl))
        conn.execute(text(_OLD_GUIDE_DDL))
        conn.execute(text(_OLD_GUIDE_INDEX_DDL))
        conn.execute(
            text(
                """
                INSERT INTO geo_skeleton_task (
                    created_at, updated_at, is_deleted, tenant_id, run_id,
                    project_id, kind, normalized_domain, article_type_code,
                    site_name, article_type_name, input_snapshot, status
                ) VALUES (
                    '2026-08-13 00:00:00', '2026-08-13 00:00:00', 0, 9, 1,
                    1, 'combo', 'example.com', 'form_howto',
                    'Example', '攻略类', '{}', 'succeeded'
                )
                """
            ),
        )
        if with_guide:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_skeleton_article_guide (
                        created_at, updated_at, is_deleted, tenant_id, run_id,
                        project_id, normalized_domain, article_type_code,
                        article_type_name, status
                    ) VALUES (
                        '2026-08-13 00:00:00', '2026-08-13 00:00:00', 0, 9, 1,
                        1, 'example.com', 'form_howto', '攻略类', 'succeeded'
                    )
                    """
                ),
            )


def _run_upgrade(engine) -> None:
    module = _load_migration()
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            module.upgrade()


def test_migration_extends_single_head():
    source = MIGRATION_PATH.read_text(encoding="utf-8")
    assert 'revision = "geo_generate_0009"' in source
    assert 'down_revision = "geo_generate_0008"' in source

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    script_directory = ScriptDirectory.from_config(config)
    assert script_directory.get_heads() == ["geo_monitoring_0045"]


def test_upgrade_backfills_guides_by_business_key():
    engine = create_engine("sqlite://")
    _seed_old_tables(engine, with_guide=True)
    _run_upgrade(engine)

    with engine.connect() as conn:
        guide = conn.execute(
            text(
                "SELECT skeleton_task_id FROM geo_skeleton_article_guide"
            )
        ).mappings().one()
        task_id = conn.execute(
            text(
                "SELECT id FROM geo_skeleton_task "
                "WHERE kind = 'combo' AND normalized_domain = 'example.com'"
            )
        ).scalar_one()

    assert guide["skeleton_task_id"] == task_id


def test_upgrade_deletes_orphan_guides_and_backfills_rest():
    """孤儿 guide（无匹配未删除 combo task）被迁移删除，其余回填。"""
    engine = create_engine("sqlite://")
    _seed_old_tables(engine, with_guide=False)
    with engine.begin() as conn:
        for row in (
            # 匹配种子 combo task（example.com/form_howto）
            ("example.com", "form_howto", "succeeded"),
            # 孤儿：无匹配 task 的文章类型
            ("example.com", "no_such_type", "skipped"),
        ):
            conn.execute(
                text(
                    """
                    INSERT INTO geo_skeleton_article_guide (
                        created_at, updated_at, is_deleted, tenant_id, run_id,
                        project_id, normalized_domain, article_type_code,
                        article_type_name, status
                    ) VALUES (
                        '2026-08-13 00:00:00', '2026-08-13 00:00:00', 0, 9, 1,
                        1, :domain, :type_code, '攻略类', :status
                    )
                    """
                ),
                {"domain": row[0], "type_code": row[1], "status": row[2]},
            )
    _run_upgrade(engine)

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT skeleton_task_id FROM geo_skeleton_article_guide")
        ).scalars().all()
        task_id = conn.execute(
            text(
                "SELECT id FROM geo_skeleton_task "
                "WHERE kind = 'combo' AND normalized_domain = 'example.com'"
            )
        ).scalar_one()

    assert rows == [task_id]


def test_upgrade_empty_tables_replaces_columns_and_indexes():
    engine = create_engine("sqlite://")
    _seed_old_tables(engine, with_guide=False)
    _run_upgrade(engine)

    with engine.connect() as conn:
        inspector = inspect(conn)
        guide_columns = {
            column["name"]
            for column in inspector.get_columns("geo_skeleton_article_guide")
        }
        guide_indexes = {
            index["name"]
            for index in inspector.get_indexes("geo_skeleton_article_guide")
        }
        guide_constraints = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints(
                "geo_skeleton_article_guide"
            )
        }
        task_columns = {
            column["name"] for column in inspector.get_columns("geo_skeleton_task")
        }
        task_indexes = {
            index["name"] for index in inspector.get_indexes("geo_skeleton_task")
        }

    assert "skeleton_task_id" in guide_columns
    assert "run_id" not in guide_columns
    assert "project_id" not in guide_columns
    assert "normalized_domain" not in guide_columns
    assert "site_name" not in guide_columns
    assert "article_type_code" not in guide_columns
    assert "article_type_name" not in guide_columns
    assert "fetch_attempted" not in guide_columns
    assert "fetch_skipped" not in guide_columns
    assert "fetch_total" in guide_columns
    assert "fetch_succeeded" in guide_columns
    assert "uq_geo_skeleton_article_guide_task" in guide_constraints
    assert "uq_geo_skeleton_article_guide_run_domain_type" not in guide_constraints
    assert "ix_geo_skeleton_article_guide_project_domain_type" not in guide_indexes

    assert "project_id" not in task_columns
    assert "ix_geo_skeleton_task_tenant_project" not in task_indexes
    assert "uq_geo_skeleton_task_classification_domain" in task_indexes
    assert "uq_geo_skeleton_task_combo_domain_type" in task_indexes
    assert "ix_geo_skeleton_task_run_kind_status" in task_indexes
    assert "ix_geo_skeleton_task_dispatch_due" in task_indexes
    assert "ix_geo_skeleton_task_lease_due" in task_indexes


def test_offline_sql_does_not_select_guide_count():
    """PostgreSQL --sql 不读 guide 计数，只生成 DDL。"""
    module = _load_migration()
    buf = StringIO()
    context = MigrationContext.configure(
        url="postgresql+psycopg2://migration:test@localhost/migration_test",
        opts={"as_sql": True, "output_buffer": buf, "literal_binds": True},
    )
    with Operations.context(context):
        module.upgrade()
    sql = buf.getvalue()
    assert "skeleton_task_id" in sql
    assert "SELECT COUNT(*) FROM geo_skeleton_article_guide" not in sql
    assert "UPDATE geo_skeleton_article_guide" not in sql
    assert "DELETE FROM geo_skeleton_article_guide" not in sql
