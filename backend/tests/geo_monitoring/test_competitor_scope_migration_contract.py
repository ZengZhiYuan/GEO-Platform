"""0052 收缩迁移契约测试（SQLite 在线执行：结构、回填与拒绝条件）。"""

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import importlib.util

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260827_0052-geo_monitoring_0052_competitor_lifecycle_metric_scope.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0052", _MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_0051_database():
    """在 SQLite 上执行到 0051（复用仓库迁移链），返回 engine。"""
    import os

    os.environ.setdefault("APP_ENV", "test")
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    import alembic.runtime.environment  # noqa: F401

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    from alembic import command
    from alembic.runtime.migration import MigrationContext
    from alembic.operations import Operations

    cfg = Config(str(_MIGRATION_PATH.parents[2] / "alembic.ini"))
    script = ScriptDirectory.from_config(cfg)
    with engine.begin() as conn:
        # 基线迁移使用 JSONB（PostgreSQL），SQLite 上以 ORM create_all 建 0051 形态
        _create_0051_schema(conn)
    return engine


def _create_0051_schema(conn) -> None:
    """按 0051 形态建最小表集（仅迁移触碰的表）。"""
    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.models.id_segment import IdSegmentAllocation
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    # 通过 ORM create_all 建全部表（等价 0051 后结构 + 待收缩残留列）
    Base.metadata.create_all(
        conn,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.name
            in {
                "geo_monitor_project",
                "geo_brand",
                "geo_brand_alias",
                "geo_core_keyword",
                "geo_prompt_set",
                "geo_prompt",
                "geo_monitor_run",
            }
        ],
    )
    for table in NEW_FACT_TABLES:
        if table.name == "geo_run_brand_scope":
            table.create(conn, checkfirst=True)
    # 补齐 0052 待收缩的残留（ORM 当前已含新列；补旧列与旧表）
    from sqlalchemy import text as _text

    conn.execute(
        _text(
            "ALTER TABLE geo_prompt_set ADD COLUMN schema_fingerprint VARCHAR(64)"
        )
    )
    conn.execute(
        _text("ALTER TABLE geo_monitor_run ADD COLUMN brand_scope_version VARCHAR(50)")
    )
    conn.execute(
        _text(
            """
            CREATE TABLE geo_project_draft (
                id BIGINT PRIMARY KEY,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                deleted_at DATETIME,
                is_deleted BOOLEAN DEFAULT 0 NOT NULL,
                tenant_id BIGINT,
                created_by BIGINT,
                updated_by BIGINT,
                draft_key VARCHAR(128),
                current_step INTEGER DEFAULT 1 NOT NULL,
                project_data JSON DEFAULT '{}' NOT NULL,
                monitor_setup_data JSON DEFAULT '{}' NOT NULL
            )
            """
        )
    )
    conn.execute(
        _text(
            "CREATE INDEX ix_geo_project_draft_key_updated "
            "ON geo_project_draft (draft_key, updated_at)"
        )
    )
    # PromptSet 0051 约束含 draft；SQLite 下 ALTER CONSTRAINT 不可用——
    # 在线迁移用 batch 重建表实现收缩；此处不预建约束（batch 重建时统一处理）


@pytest.fixture
def migrated_engine():
    migration = _load_migration()
    engine = _build_0051_database()

    seed = sessionmaker(bind=engine, expire_on_commit=False)
    with seed() as db:
        db.execute(
            text(
                "INSERT INTO geo_monitor_project (project_name, status, "
                "default_platform_codes, created_at, updated_at) "
                "VALUES ('迁移项目', 'active', '[]', "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_prompt_set (project_id, set_name, version_no, "
                "status, prompt_count, created_at, updated_at) "
                "VALUES (1, 'active集', 'v1', 'active', 1, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_prompt_set (project_id, set_name, version_no, "
                "status, prompt_count, created_at, updated_at) "
                "VALUES (1, '草稿集', 'd1', 'draft', 1, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_prompt (prompt_set_id, prompt_code, prompt_text, "
                "prompt_type, sort_order, created_at, updated_at) "
                "VALUES (1, 'p1', '问题', 'generic', 10, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_prompt (prompt_set_id, prompt_code, prompt_text, "
                "prompt_type, sort_order, created_at, updated_at) "
                "VALUES (2, 'd1', '草稿问题', 'generic', 10, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_brand (project_id, brand_name, brand_type, "
                "status, created_at, updated_at) VALUES (1, '目标品牌', "
                "'target', 'active', '2026-07-01 00:00:00', "
                "'2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_brand (project_id, brand_name, brand_type, "
                "status, created_at, updated_at) VALUES (1, '竞品A', "
                "'competitor', 'active', '2026-07-01 00:00:00', "
                "'2026-07-01 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_monitor_run (run_no, project_id, prompt_set_id, "
                "prompt_set_version, collection_source, status, collection_status, "
                "analysis_status, fact_integrity_status, brand_scope_version, "
                "platform_codes, completed_at, created_at, updated_at) "
                "VALUES ('R1', 1, 1, 'v1', 'official', 'completed', 'completed', "
                "'completed', 'passed', 'bs_legacy_1', '[\"qwen\"]', "
                "'2026-07-10 00:00:00', "
                "'2026-07-10 00:00:00', '2026-07-10 00:00:00')"
            )
        )
        db.execute(
            text(
                "INSERT INTO geo_run_brand_scope (id, run_id, brand_identity_id, "
                "configured_brand_id_snapshot, brand_key_snapshot, "
                "display_name_snapshot, brand_role, is_configured, is_active) "
                "VALUES (100000000001, 1, 100000000001, 1, '目标品牌', "
                "'目标品牌', 'target', 1, 1)"
            )
        )
        db.commit()

    with engine.begin() as conn:
        _upgrade_with_context(migration, conn)
    return engine


def _upgrade_with_context(migration, conn) -> None:
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    ctx = MigrationContext.configure(conn)
    with Operations.context(ctx):
        migration.upgrade()


class TestMigrationStructure:
    def test_new_columns_and_index(self, migrated_engine):
        insp = inspect(migrated_engine)
        prompt_set_cols = {
            col["name"] for col in insp.get_columns("geo_prompt_set")
        }
        assert "definition_fingerprint" in prompt_set_cols
        assert "schema_fingerprint" not in prompt_set_cols
        project_cols = {
            col["name"] for col in insp.get_columns("geo_monitor_project")
        }
        assert "target_scope_version" in project_cols
        run_cols = {col["name"] for col in insp.get_columns("geo_monitor_run")}
        assert "target_scope_version" in run_cols
        assert "brand_scope_version" not in run_cols
        brand_cols = {col["name"] for col in insp.get_columns("geo_brand")}
        assert "activation_generation" in brand_cols
        rbs_cols = {
            col["name"] for col in insp.get_columns("geo_run_brand_scope")
        }
        assert "activation_generation_snapshot" in rbs_cols
        assert "match_aliases_snapshot" in rbs_cols
        index_names = {
            idx["name"]
            for idx in insp.get_indexes("geo_run_brand_scope")
        }
        assert "ix_geo_run_brand_scope_brand_generation_run" in index_names

    def test_geo_project_draft_dropped(self, migrated_engine):
        insp = inspect(migrated_engine)
        assert "geo_project_draft" not in insp.get_table_names()

    def test_backfills(self, migrated_engine):
        with migrated_engine.connect() as conn:
            brands = conn.execute(
                text("SELECT activation_generation FROM geo_brand")
            ).scalars().all()
            assert brands == [1, 1]
            rbs = conn.execute(
                text(
                    "SELECT activation_generation_snapshot, "
                    "match_aliases_snapshot FROM geo_run_brand_scope"
                )
            ).first()
            assert rbs[0] == 1
            assert rbs[1] is None
            run_token = conn.execute(
                text("SELECT target_scope_version FROM geo_monitor_run WHERE id = 1")
            ).scalar_one()
            assert run_token == "legacy:bs_legacy_1"

    def test_draft_prompt_sets_deleted(self, migrated_engine):
        with migrated_engine.connect() as conn:
            statuses = conn.execute(
                text("SELECT DISTINCT status FROM geo_prompt_set")
            ).scalars().all()
            assert set(statuses) <= {"active", "archived"}
            orphan_prompts = conn.execute(
                text("SELECT COUNT(*) FROM geo_prompt WHERE prompt_set_id = 2")
            ).scalar_one()
            assert orphan_prompts == 0

    def test_active_prompt_set_gets_definition_fingerprint(self, migrated_engine):
        with migrated_engine.connect() as conn:
            fingerprint = conn.execute(
                text(
                    "SELECT definition_fingerprint FROM geo_prompt_set "
                    "WHERE status = 'active'"
                )
            ).scalar_one()
            assert fingerprint and len(fingerprint) == 64

    def test_downgrade_refuses(self):
        migration = _load_migration()
        with pytest.raises(RuntimeError, match="no automatic downgrade"):
            migration.downgrade()

    def test_migration_does_not_import_runtime_services(self):
        source = _MIGRATION_PATH.read_text(encoding="utf-8")
        assert "from app.geo_monitoring" not in source
