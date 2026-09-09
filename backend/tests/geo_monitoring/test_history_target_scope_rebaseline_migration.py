"""0057 历史 Run 目标范围重基线迁移契约测试（SQLite 在线执行）。

只允许校准 active 项目中、可进入数据大盘、PromptSet 版本匹配当前 active 版本
的 ``legacy:*`` Run；预检失败整体回滚；重复执行为零更新；downgrade 拒绝。
"""

from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

import importlib.util

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260829_0057_geo_monitoring_history_target_scope_rebaseline.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0057", _MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine():
    """按当前 ORM 建最小表集（geo_monitor_project / geo_prompt_set / geo_monitor_run）。"""
    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.name
            in {
                "geo_monitor_project",
                "geo_prompt_set",
                "geo_monitor_run",
            }
        ],
    )
    yield engine
    engine.dispose()


def _run_upgrade(engine) -> None:
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    migration = _load_migration()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()


def _seed_project(engine, *, project_id, status="active", target_scope_version="tsv_current"):
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO geo_monitor_project (id, project_name, status, "
                "target_scope_version, created_at, updated_at) "
                "VALUES (:id, '迁移项目', :status, :tsv, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {"id": project_id, "status": status, "tsv": target_scope_version},
        )


def _seed_prompt_set(engine, *, project_id, version_no, status="active") -> int:
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "INSERT INTO geo_prompt_set (project_id, set_name, version_no, "
                "status, created_at, updated_at) "
                "VALUES (:pid, '迁移集', :version_no, :status, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {"pid": project_id, "version_no": version_no, "status": status},
        )
        return int(result.lastrowid)


def _seed_run(
    engine,
    *,
    project_id,
    prompt_set_id,
    prompt_set_version,
    target_scope_version,
    status="completed",
    analysis_status="completed",
    fact_integrity_status="passed",
    completed_at="2026-07-10 00:00:00",
    fact_schema_version=1,
    normalization_version=1,
    metric_version=1,
    is_deleted=False,
) -> int:
    from uuid import uuid4

    with engine.begin() as conn:
        result = conn.execute(
            text(
                "INSERT INTO geo_monitor_run (run_no, project_id, prompt_set_id, "
                "prompt_set_version, target_scope_version, platform_codes, "
                "status, collection_status, analysis_status, report_status, "
                "fact_integrity_status, completed_at, fact_schema_version, "
                "normalization_version, metric_version, is_deleted, "
                "created_at, updated_at) "
                "VALUES (:run_no, :pid, :prompt_set_id, :prompt_set_version, "
                ":tsv, '[]', :status, 'completed', :analysis_status, 'skipped', "
                ":fact_integrity_status, :completed_at, :fact_schema_version, "
                ":normalization_version, :metric_version, :is_deleted, "
                "'2026-07-10 00:00:00', '2026-07-10 00:00:00')"
            ),
            {
                "run_no": f"R-{project_id}-{uuid4().hex[:8]}",
                "pid": project_id,
                "prompt_set_id": prompt_set_id,
                "prompt_set_version": prompt_set_version,
                "tsv": target_scope_version,
                "status": status,
                "analysis_status": analysis_status,
                "fact_integrity_status": fact_integrity_status,
                "completed_at": completed_at,
                "fact_schema_version": fact_schema_version,
                "normalization_version": normalization_version,
                "metric_version": metric_version,
                "is_deleted": 1 if is_deleted else 0,
            },
        )
        return int(result.lastrowid)


def _seed_active_prompt_set(engine, *, project_id, version_no) -> int:
    return _seed_prompt_set(engine, project_id=project_id, version_no=version_no)


def _seed_valid_legacy_candidate(engine, *, project_id, target_scope_version) -> int:
    """种子：active 项目 + 唯一 active PromptSet + 可进入大盘的 legacy Run。"""
    _seed_project(engine, project_id=project_id, target_scope_version=target_scope_version)
    _seed_active_prompt_set(engine, project_id=project_id, version_no="setup-current")
    return _seed_run(
        engine,
        project_id=project_id,
        prompt_set_id=1,
        prompt_set_version="setup-current",
        target_scope_version=f"legacy:bs-{project_id}",
    )


def _run_target_scope(engine, run_id):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT target_scope_version FROM geo_monitor_run WHERE id = :id"),
            {"id": run_id},
        ).scalar_one()


def test_upgrade_rebases_only_matching_eligible_legacy_runs_across_active_projects(
    engine,
):
    _seed_project(engine, project_id=1, status="active", target_scope_version="tsv_current_1")
    _seed_active_prompt_set(engine, project_id=1, version_no="setup-current")
    eligible = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-1",
    )
    wrong_prompt = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-old",
        target_scope_version="legacy:bs-2",
    )
    current_tsv = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="tsv_previous",
    )
    incomplete = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-3", fact_integrity_status="failed",
    )
    deleted = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-5", is_deleted=True,
    )
    no_fact_schema = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-6", fact_schema_version=None,
    )
    _seed_project(engine, project_id=2, status="disabled", target_scope_version="tsv_current_2")
    _seed_prompt_set(engine, project_id=2, version_no="setup-current", status="archived")
    disabled_project_run = _seed_run(
        engine, project_id=2, prompt_set_id=2, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-4",
    )

    _run_upgrade(engine)

    assert _run_target_scope(engine, eligible) == "tsv_current_1"
    assert _run_target_scope(engine, wrong_prompt) == "legacy:bs-2"
    assert _run_target_scope(engine, current_tsv) == "tsv_previous"
    assert _run_target_scope(engine, incomplete) == "legacy:bs-3"
    assert _run_target_scope(engine, deleted) == "legacy:bs-5"
    assert _run_target_scope(engine, no_fact_schema) == "legacy:bs-6"
    assert _run_target_scope(engine, disabled_project_run) == "legacy:bs-4"


def test_upgrade_preflight_failure_rolls_back_every_project(engine):
    # 预检要拦截的正是违反唯一 active 约束的脏数据：先移除 partial unique index
    with engine.begin() as conn:
        conn.execute(
            text("DROP INDEX IF EXISTS uq_geo_prompt_set_one_active_per_project")
        )
    valid_run = _seed_valid_legacy_candidate(
        engine, project_id=1, target_scope_version="tsv_1"
    )
    _seed_project(engine, project_id=2, status="active", target_scope_version="tsv_2")
    _seed_active_prompt_set(engine, project_id=2, version_no="duplicate-a")
    _seed_active_prompt_set(engine, project_id=2, version_no="duplicate-b")
    bad_run = _seed_run(
        engine, project_id=2, prompt_set_id=2, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-2",
    )

    with pytest.raises(RuntimeError, match="exactly one active PromptSet"):
        _run_upgrade(engine)

    assert _run_target_scope(engine, valid_run) == "legacy:bs-1"
    assert _run_target_scope(engine, bad_run) == "legacy:bs-2"


def test_upgrade_fails_when_project_target_scope_version_not_tsv(engine):
    _seed_project(engine, project_id=1, status="active", target_scope_version="legacy:old")
    _seed_active_prompt_set(engine, project_id=1, version_no="setup-current")
    run_id = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-1",
    )

    with pytest.raises(RuntimeError, match="tsv_"):
        _run_upgrade(engine)

    assert _run_target_scope(engine, run_id) == "legacy:bs-1"


def test_upgrade_is_idempotent_second_run_updates_nothing(engine):
    _seed_project(engine, project_id=1, status="active", target_scope_version="tsv_current_1")
    _seed_active_prompt_set(engine, project_id=1, version_no="setup-current")
    eligible = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="legacy:bs-1",
    )
    current_tsv = _seed_run(
        engine, project_id=1, prompt_set_id=1, prompt_set_version="setup-current",
        target_scope_version="tsv_previous",
    )

    _run_upgrade(engine)
    assert _run_target_scope(engine, eligible) == "tsv_current_1"

    # 二次执行：legacy: 谓词已无命中，更新数为零，结果不变
    _run_upgrade(engine)
    assert _run_target_scope(engine, eligible) == "tsv_current_1"
    assert _run_target_scope(engine, current_tsv) == "tsv_previous"


def test_downgrade_refuses(engine):
    migration = _load_migration()
    with pytest.raises(RuntimeError, match="restore the pre-release database backup"):
        migration.downgrade()


def test_offline_postgresql_sql_uses_literal_tsv_prefix(monkeypatch):
    """离线 SQL 的 tsv_ 前缀必须字面匹配，不得把 _ 当作 LIKE 通配符。

    ``LIKE 'tsv_%'`` 会让 ``tsvX_invalid`` 这类值通过预检并被写入历史 Run；
    在线路径使用 Python ``startswith("tsv_")``，离线 SQL 必须与之等价。
    """
    from types import SimpleNamespace

    migration = _load_migration()
    emitted: list[str] = []

    class FakeConfig:
        def print_stdout(self, message: str) -> None:
            pass

    class FakeContext:
        as_sql = True
        config = FakeConfig()

    class FakeBind:
        dialect = SimpleNamespace(name="postgresql")

    class FakeOp:
        def execute(self, statement: str) -> None:
            emitted.append(statement)

        def get_context(self) -> FakeContext:
            return FakeContext()

        def get_bind(self) -> FakeBind:
            return FakeBind()

    monkeypatch.setattr(migration, "op", FakeOp())
    migration.upgrade()

    assert len(emitted) == 2, emitted
    preflight, update_sql = emitted
    assert "starts_with(p.target_scope_version, 'tsv_')" in preflight
    assert "starts_with(p.target_scope_version, 'tsv_')" in update_sql
    assert "LIKE 'tsv_%'" not in preflight
    assert "LIKE 'tsv_%'" not in update_sql
    assert "UPDATE geo_monitor_run r" in update_sql
    assert "SET target_scope_version = p.target_scope_version" in update_sql


def test_migration_does_not_import_runtime_services():
    source = _MIGRATION_PATH.read_text(encoding="utf-8")
    assert "from app.geo_monitoring" not in source
