"""geo_generate_0007：combo_failed、geo_skeleton_task 与非终态拒绝。"""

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
MIGRATION_NAME = "20260813_0044-geo_generate_0007_skeleton_tasks.py"
MIGRATION_PATH = VERSIONS_DIR / MIGRATION_NAME

_OLD_RUN_DDL = """
CREATE TABLE geo_skeleton_analysis_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    deleted_at DATETIME,
    is_deleted BOOLEAN NOT NULL DEFAULT 0,
    tenant_id INTEGER,
    created_by INTEGER,
    updated_by INTEGER,
    project_id INTEGER NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    window_start DATETIME NOT NULL,
    window_end DATETIME NOT NULL,
    top_n INTEGER NOT NULL,
    params JSON,
    source_count INTEGER NOT NULL DEFAULT 0,
    url_total INTEGER NOT NULL DEFAULT 0,
    url_classified INTEGER NOT NULL DEFAULT 0,
    url_classification_failed INTEGER NOT NULL DEFAULT 0,
    combo_total INTEGER NOT NULL DEFAULT 0,
    combo_succeeded INTEGER NOT NULL DEFAULT 0,
    combo_skipped INTEGER NOT NULL DEFAULT 0,
    error_summary JSON,
    started_at DATETIME,
    completed_at DATETIME
)
"""


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "geo_generate_0007_skeleton_tasks", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _seed_old_run(engine, *, status: str, combo_skipped: int = 0, combo_total: int = 0,
                  combo_succeeded: int = 0) -> int:
    with engine.begin() as conn:
        conn.execute(text(_OLD_RUN_DDL))
        conn.execute(
            text(
                """
                INSERT INTO geo_skeleton_analysis_run (
                    created_at, updated_at, is_deleted, tenant_id, project_id,
                    status, window_start, window_end, top_n,
                    combo_total, combo_succeeded, combo_skipped
                ) VALUES (
                    '2026-08-01 00:00:00', '2026-08-01 00:00:00', 0, 9, 1,
                    :status, '2026-07-01 00:00:00', '2026-08-01 00:00:00', 30,
                    :combo_total, :combo_succeeded, :combo_skipped
                )
                """
            ),
            {
                "status": status,
                "combo_total": combo_total,
                "combo_succeeded": combo_succeeded,
                "combo_skipped": combo_skipped,
            },
        )
        return int(conn.execute(text("SELECT id FROM geo_skeleton_analysis_run")).scalar_one())


def _run_upgrade(engine) -> None:
    module = _load_migration()
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            module.upgrade()


def test_migration_extends_current_single_head():
    source = MIGRATION_PATH.read_text(encoding="utf-8")
    assert 'revision = "geo_generate_0007"' in source
    assert 'down_revision = "geo_monitoring_0042"' in source

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    script_directory = ScriptDirectory.from_config(config)
    assert script_directory.get_heads() == ["geo_monitoring_0045"]


def test_upgrade_rejects_pending_skeleton_run():
    engine = create_engine("sqlite://")
    _seed_old_run(engine, status="pending")
    with pytest.raises(RuntimeError, match="pending/running"):
        _run_upgrade(engine)


def test_upgrade_rejects_running_skeleton_run():
    engine = create_engine("sqlite://")
    _seed_old_run(engine, status="running")
    with pytest.raises(RuntimeError, match="pending/running"):
        _run_upgrade(engine)


def test_upgrade_terminal_run_keeps_combo_skipped_and_sets_combo_failed_zero():
    engine = create_engine("sqlite://")
    run_id = _seed_old_run(
        engine,
        status="succeeded",
        combo_total=5,
        combo_succeeded=3,
        combo_skipped=2,
    )
    _run_upgrade(engine)

    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT combo_failed, combo_skipped, combo_succeeded, combo_total
                FROM geo_skeleton_analysis_run WHERE id = :id
                """
            ),
            {"id": run_id},
        ).mappings().one()
        task_count = conn.execute(text("SELECT COUNT(*) FROM geo_skeleton_task")).scalar_one()
        inspector = inspect(conn)
        task_indexes = {idx["name"] for idx in inspector.get_indexes("geo_skeleton_task")}

    assert row["combo_failed"] == 0
    assert row["combo_skipped"] == 2
    assert row["combo_succeeded"] == 3
    assert row["combo_total"] == 5
    assert task_count == 0
    assert "uq_geo_skeleton_task_classification_domain" in task_indexes
    assert "uq_geo_skeleton_task_combo_domain_type" in task_indexes
    assert "ix_geo_skeleton_task_run_kind_status" in task_indexes
    assert "ix_geo_skeleton_task_dispatch_due" in task_indexes
    assert "ix_geo_skeleton_task_lease_due" in task_indexes
    assert "ix_geo_skeleton_task_tenant_project" in task_indexes


def test_offline_sql_mode_does_not_query_in_progress_runs():
    """PostgreSQL --sql 不读 pending/running 计数，只生成 DDL。"""
    module = _load_migration()
    buf = StringIO()
    context = MigrationContext.configure(
        url="postgresql+psycopg2://migration:test@localhost/migration_test",
        opts={"as_sql": True, "output_buffer": buf, "literal_binds": True},
    )
    with Operations.context(context):
        module.upgrade()
    sql = buf.getvalue()
    assert "combo_failed" in sql
    assert "geo_skeleton_task" in sql
    assert "SELECT COUNT(*) FROM geo_skeleton_analysis_run" not in sql
