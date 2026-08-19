"""geo_generate_0011 多维度骨架迁移的离线契约测试。"""

from __future__ import annotations

import importlib.util
from io import StringIO
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations

BACKEND_DIR = Path(__file__).resolve().parents[3]
MIGRATION_PATH = (
    BACKEND_DIR
    / "alembic"
    / "versions"
    / "20260818_0048-geo_generate_0011_multi_skeleton_dimensions.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "geo_generate_0011_multi_skeleton_dimensions", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_migration_revision_is_current_single_head_extension():
    source = MIGRATION_PATH.read_text(encoding="utf-8")
    assert 'revision = "geo_generate_0011"' in source
    assert 'down_revision = "geo_monitoring_0046"' in source


def test_upgrade_offline_sql_contains_four_dimension_indexes_without_queries():
    module = _load_migration()
    output = StringIO()
    context = MigrationContext.configure(
        url="postgresql+psycopg2://migration:test@localhost/migration_test",
        opts={"as_sql": True, "output_buffer": output, "literal_binds": True},
    )
    with Operations.context(context):
        module.upgrade()

    sql = output.getvalue()
    assert "analysis_dimension" in sql
    assert "prompt_coverage_count" in sql
    assert "selection_summary" in sql
    assert "uq_geo_skeleton_task_source_type" in sql
    assert "uq_geo_skeleton_task_cross_source_type" in sql
    assert "uq_geo_skeleton_task_source_champion" in sql
    assert "uq_geo_skeleton_task_global_champion" in sql
    assert "SELECT COUNT(*)" not in sql
