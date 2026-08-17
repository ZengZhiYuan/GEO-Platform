"""geo_generate_0010：guide 冗余不可变 run_id 迁移专项测试。

验证 online 按 skeleton_task_id 从 task 回填 run_id、孤儿 guide fail-fast、
DDL 列/索引变更（NOT NULL + (run_id, status) 索引）、offline --sql 不做
数据回填，以及迁移链单头。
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
MIGRATION_NAME = "20260817_0047-geo_generate_0010_skeleton_guide_run_id.py"
MIGRATION_PATH = VERSIONS_DIR / MIGRATION_NAME

# 0010 之前（geo_generate_0009 之后）的 guide/task 表结构
_GUIDE_DDL = """
CREATE TABLE geo_skeleton_article_guide (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    deleted_at DATETIME,
    is_deleted BOOLEAN NOT NULL DEFAULT 0,
    tenant_id INTEGER,
    created_by INTEGER,
    updated_by INTEGER,
    skeleton_task_id INTEGER NOT NULL,
    status VARCHAR(20) NOT NULL,
    skip_reason TEXT,
    url_count INTEGER NOT NULL DEFAULT 0,
    citation_count INTEGER NOT NULL DEFAULT 0,
    ai_platform_counts JSON,
    fetch_total INTEGER,
    fetch_succeeded INTEGER,
    fetch_method_counts JSON,
    guide_markdown TEXT,
    guide_json JSON,
    llm_input_url_ids JSON,
    model_name VARCHAR(128),
    prompt_version INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT uq_geo_skeleton_article_guide_task UNIQUE (skeleton_task_id),
    CONSTRAINT ck_geo_skeleton_article_guide_status CHECK (status IN ('succeeded','skipped'))
)
"""

_TASK_DDL = """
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


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "geo_generate_0010_skeleton_guide_run_id", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _seed_tables(engine, *, with_task: bool = True, with_guide: bool = False) -> None:
    with engine.begin() as conn:
        conn.execute(text(_TASK_DDL))
        conn.execute(text(_GUIDE_DDL))
        if with_task:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_skeleton_task (
                        created_at, updated_at, is_deleted, tenant_id, run_id,
                        kind, normalized_domain, article_type_code,
                        site_name, article_type_name, input_snapshot, status
                    ) VALUES (
                        '2026-08-17 00:00:00', '2026-08-17 00:00:00', 0, 9, 1,
                        'combo', 'example.com', 'form_howto',
                        'Example', '攻略类', '{}', 'succeeded'
                    )
                    """
                ),
            )
        if with_guide:
            # skeleton_task_id=1 指向种子 combo task（存在与否由 with_task 控制）
            conn.execute(
                text(
                    """
                    INSERT INTO geo_skeleton_article_guide (
                        created_at, updated_at, is_deleted, tenant_id,
                        skeleton_task_id, status
                    ) VALUES (
                        '2026-08-17 00:00:00', '2026-08-17 00:00:00', 0, 9,
                        1, 'succeeded'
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
    assert 'revision = "geo_generate_0010"' in source
    assert 'down_revision = "geo_generate_0009"' in source

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    script_directory = ScriptDirectory.from_config(config)
    assert script_directory.get_heads() == ["geo_monitoring_0045"]


def test_upgrade_backfills_run_id_from_skeleton_task():
    engine = create_engine("sqlite://")
    _seed_tables(engine, with_guide=True)
    _run_upgrade(engine)

    with engine.connect() as conn:
        run_id = conn.execute(
            text("SELECT run_id FROM geo_skeleton_article_guide")
        ).scalar_one()

    assert run_id == 1


def test_upgrade_fail_fast_on_orphan_guide():
    """存在无匹配 task 的 guide 时必须报错中止，不静默删行、不置 NULL 放行。"""
    engine = create_engine("sqlite://")
    _seed_tables(engine, with_task=False, with_guide=True)
    with pytest.raises(RuntimeError, match="orphan|孤儿|run_id"):
        _run_upgrade(engine)


def test_upgrade_empty_table_adds_not_null_run_id_and_index():
    engine = create_engine("sqlite://")
    _seed_tables(engine, with_guide=False)
    _run_upgrade(engine)

    with engine.connect() as conn:
        inspector = inspect(conn)
        columns = {
            column["name"]: column
            for column in inspector.get_columns("geo_skeleton_article_guide")
        }
        index_names = {
            index["name"]
            for index in inspector.get_indexes("geo_skeleton_article_guide")
        }
        run_status_index = [
            index
            for index in inspector.get_indexes("geo_skeleton_article_guide")
            if index["name"] == "ix_geo_skeleton_article_guide_run_status"
        ]

    assert "run_id" in columns
    assert columns["run_id"]["nullable"] is False
    assert "ix_geo_skeleton_article_guide_run_status" in index_names
    assert run_status_index[0]["column_names"] == ["run_id", "status"]


def test_offline_sql_skips_backfill():
    """PostgreSQL --sql 只输出 DDL，不读表计数、不输出回填 UPDATE。"""
    module = _load_migration()
    buf = StringIO()
    context = MigrationContext.configure(
        url="postgresql+psycopg2://migration:test@localhost/migration_test",
        opts={"as_sql": True, "output_buffer": buf, "literal_binds": True},
    )
    with Operations.context(context):
        module.upgrade()
    sql = buf.getvalue()
    assert "run_id" in sql
    assert "ix_geo_skeleton_article_guide_run_status" in sql
    assert "SELECT COUNT(*) FROM geo_skeleton_article_guide" not in sql
    assert "UPDATE geo_skeleton_article_guide" not in sql
