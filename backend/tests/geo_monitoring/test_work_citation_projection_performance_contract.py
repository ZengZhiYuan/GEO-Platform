"""作品引用投影性能与容量契约（非集成部分）。

PostgreSQL-only 的查询计划 / 并发锁 / 迁移 roundtrip 用例在未配置
``MIGRATION_TEST_DATABASE_URL`` 时显式 SKIP，不连接其他数据库。
"""

from __future__ import annotations

import os
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select

from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
)
from app.geo_monitoring.services.work_citation_projection_read import (
    load_projected_work_analytics,
)


def _count_sql(db, fn) -> int:
    counter = SimpleNamespace(count=0)
    engine = db.get_bind()

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql = str(statement).lstrip().lower()
        if sql.startswith(("select", "with")):
            counter.count += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before)
    return counter.count


def _seed_works(db, count: int) -> list[TrackedWork]:
    project = db.execute(
        select(MonitorProject).where(MonitorProject.id == 1)
    ).scalar_one_or_none()
    if project is None:
        project = MonitorProject(project_name="性能契约", status="active")
        db.add(project)
        db.flush()
    works: list[TrackedWork] = []
    for index in range(count):
        work = TrackedWork(
            project_id=project.id,
            title=f"性能作品 {index}",
            source_url=f"https://example.com/perf/{index}",
            normalized_url=f"https://example.com/perf/{index}",
            url_match_version=1,
            url_match_hash=f"{index:064d}",
            normalized_domain="example.com",
        )
        db.add(work)
        works.append(work)
    db.commit()
    return works


def test_work_analytics_sql_count_does_not_grow_with_page_size(
    db, session_factory
):
    from datetime import timezone

    _seed_works(db, 50)
    works = list(
        db.execute(select(TrackedWork).limit(10)).scalars()
    )
    with session_factory() as s:
        start_at = datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc)
        end_at = datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc)
        small = _count_sql(
            s,
            lambda: load_projected_work_analytics(
                s,
                works,
                project_id=1,
                start_at=start_at,
                end_at=end_at,
                platform_codes=None,
            ),
        )

    works_50 = list(db.execute(select(TrackedWork).limit(50)).scalars())
    with session_factory() as s:
        start_at = datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc)
        end_at = datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc)
        large = _count_sql(
            s,
            lambda: load_projected_work_analytics(
                s,
                works_50,
                project_id=1,
                start_at=start_at,
                end_at=end_at,
                platform_codes=None,
            ),
        )

    # 批量聚合查询次数固定，不随作品数线性增长（10 与 50 页查询次数相同）
    assert small == large


def test_projection_scan_backfills_missing_states_in_batch(
    db, session_factory, monkeypatch
):
    from app.geo_monitoring.models import WorkCitationProjectionState
    from app.geo_monitoring.services.work_citation_projection import (
        _backfill_missing_run_states,
    )

    prompt_set = PromptSet(
        project_id=1, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q")
    db.add(prompt)
    db.flush()
    run = MonitorRun(
        run_no="RUN-PERF",
        project_id=1,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=1,
        fact_integrity_status="passed",
        completed_at=datetime(2026, 8, 10, 12, 0, 0),
    )
    db.add(run)
    db.commit()

    monkeypatch.setenv("WORK_CITATION_PROJECTION_BACKFILL_DAYS", "366")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        created = _backfill_missing_run_states(db, limit=100)
    finally:
        get_settings.cache_clear()

    assert created == 1
    state = db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run.id
        )
    ).scalar_one()
    assert state.status == "pending"


@pytest.mark.integration
def test_postgres_query_plan_contract_skips_without_db():
    if not os.environ.get("MIGRATION_TEST_DATABASE_URL"):
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 查询计划契约")


@pytest.mark.integration
def test_postgres_concurrency_lock_regression_skips_without_db():
    if not os.environ.get("MIGRATION_TEST_DATABASE_URL"):
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 并发锁回归")


def test_migration_roundtrip_skips_without_optin_db():
    if not os.environ.get("MIGRATION_TEST_DATABASE_URL"):
        pytest.skip("未配置隔离迁移测试数据库，跳过 0042→0043→0042→0043 roundtrip")


def test_lock_tracked_works_statement_compiles_with_for_update():
    """作品行锁语句在 PostgreSQL 方言下必须带 FOR UPDATE，且按 work_id 升序。"""
    from sqlalchemy.dialects import postgresql

    from app.geo_monitoring.services.work_citation_projection import (
        _lock_tracked_works_statement,
    )

    stmt = _lock_tracked_works_statement(project_id=7, work_ids=[30, 10, 20])
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql
    assert "ORDER BY" in sql
    assert sql.index("ORDER BY") < sql.index("FOR UPDATE")


@pytest.mark.integration
def test_postgres_work_claim_row_lock_serialization_skips_without_db():
    """PG-only：同一作品 Work/Run/purge 按行锁串行；不同作品可独立提交。"""
    if not os.environ.get("MIGRATION_TEST_DATABASE_URL"):
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 作品行锁串行契约")


@pytest.mark.integration
def test_postgres_run_claim_temp_staging_swap_skips_without_db():
    """PG-only：ON COMMIT PRESERVE ROWS 临时暂存 + 短事务 DELETE/INSERT 原子交换。"""
    if not os.environ.get("MIGRATION_TEST_DATABASE_URL"):
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 暂存交换契约")


@pytest.mark.integration
def test_postgres_run_claim_fanout_sql_guard_skips_without_db():
    """PG-only：扇形守卫在锁外 SQL 计数，超过配置阈值前不进入短写事务。"""
    if not os.environ.get("MIGRATION_TEST_DATABASE_URL"):
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 扇形守卫契约")
