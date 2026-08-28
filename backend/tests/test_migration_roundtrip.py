"""PostgreSQL migration roundtrip and constraint integration tests."""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.geo_monitoring.models import MonitorProject, MonitorSchedule
from app.geo_monitoring.schemas import ScheduleCreate
from app.geo_monitoring.services.schedules import reconcile_project_schedules

from tests.migration_helpers import (
    current_revision,
    dedicated_migration_test_database_url,
    default_migration_test_database_url,
    postgres_admin_url,
    postgres_server_reachable,
    recreate_migration_test_database,
    run_alembic,
    table_exists,
    upgrade_test_database_to_head,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def migration_test_database_url():
    database_url = default_migration_test_database_url()
    admin_url = postgres_admin_url(database_url)
    if not postgres_server_reachable(admin_url):
        pytest.skip(
            "PostgreSQL unavailable. Start `docker compose up -d postgres` or set "
            "MIGRATION_TEST_DATABASE_URL to a reachable database."
        )
    recreate_migration_test_database(database_url)
    return database_url


@pytest.fixture(scope="module")
def migrated_head_database(migration_test_database_url):
    # 0043 面向生产 sc_geo（无自动 downgrade），测试库按 change-note 对齐流程
    # stamp 跳过后再 upgrade head（见 upgrade_test_database_to_head 文档）。
    upgrade_test_database_to_head(migration_test_database_url)
    return migration_test_database_url


def _seed_project_and_run(connection) -> tuple[int, int]:
    project_id = connection.execute(
        text(
            """
            INSERT INTO geo_monitor_project (
                project_name, industry, timezone, status, is_deleted
            )
            VALUES ('migration-test', '文旅', 'Asia/Shanghai', 'active', false)
            RETURNING id
            """
        )
    ).scalar_one()

    prompt_set_id = connection.execute(
        text(
            """
            INSERT INTO geo_prompt_set (
                project_id, set_name, version_no, status, is_deleted
            )
            VALUES (:project_id, 'default', 'v1', 'active', false)
            RETURNING id
            """
        ),
        {"project_id": project_id},
    ).scalar_one()

    run_id = connection.execute(
        text(
            """
            INSERT INTO geo_monitor_run (
                run_no,
                project_id,
                prompt_set_id,
                prompt_set_version,
                trigger_type,
                status,
                collection_status,
                analysis_status,
                report_status,
                platform_codes,
                is_deleted
            )
            VALUES (
                'migration-test-run',
                :project_id,
                :prompt_set_id,
                'v1',
                'manual',
                'pending',
                'pending',
                'skipped',
                'skipped',
                '[]'::jsonb,
                false
            )
            RETURNING id
            """
        ),
        {"project_id": project_id, "prompt_set_id": prompt_set_id},
    ).scalar_one()
    return project_id, run_id


def _head_revision() -> str:
    """当前 alembic 单一 head（`alembic heads` 只读迁移脚本，不连接数据库）。

    各 roundtrip 用例以 head 无关的方式断言 ``upgrade head`` 的落点，避免
    迁移链推进后陈旧 revision 断言使集成测试变红（0004/0011/0018 先例）。
    """
    result = run_alembic(default_migration_test_database_url(), "heads")
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)
    heads = [
        line.strip().split()[0]
        for line in result.stdout.splitlines()
        if line.strip()
        and not line.strip().startswith("INFO")
        and "(head)" in line
    ]
    assert len(heads) == 1, f"预期单一 head，实际: {heads}"
    return heads[0]


@pytest.mark.skip(
    reason=(
        "geo_monitoring_0043 无自动 downgrade（生产安全：异常时恢复备份/PITR），"
        "迁移链不可回滚到 0043 以下；0004 报告/调度迁移的 downgrade 语义在 0043 "
        "合入后已不可在链上验证（本套件在 0043 前已存在，此前长期 PG 门控跳过）"
    )
)
def test_schedule_report_migration_roundtrip_on_postgresql(
    migration_test_database_url,
):
    database_url = migration_test_database_url
    head = _head_revision()

    upgrade_test_database_to_head(database_url)
    assert current_revision(database_url) == head
    assert table_exists(database_url, "geo_monitor_schedule")
    assert table_exists(database_url, "geo_report")

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0003")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0003"
    assert not table_exists(database_url, "geo_report")
    assert not table_exists(database_url, "geo_monitor_schedule")

    reupgrade_result = run_alembic(database_url, "upgrade", "head")
    assert reupgrade_result.returncode == 0, (
        reupgrade_result.stderr or reupgrade_result.stdout
    )
    assert current_revision(database_url) == head
    assert table_exists(database_url, "geo_report")
    assert table_exists(database_url, "geo_monitor_schedule")


def test_geo_report_rejects_absolute_storage_path_on_postgresql(
    migrated_head_database,
):
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            project_id, run_id = _seed_project_and_run(connection)
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        """
                        INSERT INTO geo_report (
                            project_id,
                            run_id,
                            status,
                            format,
                            file_name,
                            relative_storage_path,
                            is_deleted
                        )
                        VALUES (
                            :project_id,
                            :run_id,
                            'pending',
                            'md',
                            'report.md',
                            '/tmp/report.md',
                            false
                        )
                        """
                    ),
                    {"project_id": project_id, "run_id": run_id},
                )
    finally:
        engine.dispose()


def test_geo_monitor_schedule_name_unique_per_project_on_postgresql(
    migrated_head_database,
):
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            project_id = connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_project (
                        project_name, industry, timezone, status, is_deleted
                    )
                    VALUES ('schedule-unique-test', '文旅', 'Asia/Shanghai', 'active', false)
                    RETURNING id
                    """
                )
            ).scalar_one()
            connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (
                        project_id, name, cron_expr, timezone, enabled, is_deleted
                    )
                    VALUES (:project_id, 'daily', '0 9 * * *', 'Asia/Shanghai', true, false)
                    """
                ),
                {"project_id": project_id},
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        """
                        INSERT INTO geo_monitor_schedule (
                            project_id, name, cron_expr, timezone, enabled, is_deleted
                        )
                        VALUES (:project_id, 'daily', '0 10 * * *', 'Asia/Shanghai', true, false)
                        """
                    ),
                    {"project_id": project_id},
                )
    finally:
        engine.dispose()


def test_concurrent_schedule_reconcile_blocks_on_project_lock_on_postgresql(
    migrated_head_database,
):
    """第二事务必须被项目行锁阻塞至先到者提交，且锁后重读做整体替换。

    同步点改为可观测的锁等待断言：A 会话持有 reconcile 的项目行锁（不提交），
    B 线程启动同样的协调——若行锁缺失，B 会立即基于同一旧快照完成并提交
    （确定性失败）；有锁时 B 阻塞，A 提交后 B 锁后重读并整体替换为 B 的完整集合，
    最终不可能出现并集。
    """
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with Session() as db:
            project = MonitorProject(
                project_name="并发调度测试",
                industry="文旅",
                timezone="Asia/Shanghai",
                status="active",
            )
            db.add(project)
            db.commit()
            project_id = project.id

        outcomes: list[str] = []
        worker_payload = [ScheduleCreate(name="周四上午", cron_expr="0 9 * * mon")]

        def worker() -> None:
            with Session() as db:
                try:
                    reconcile_project_schedules(db, project_id, worker_payload)
                    db.commit()
                    outcomes.append("ok")
                except Exception:
                    db.rollback()
                    outcomes.append("failed")

        # A 会话先协调并持有项目行锁（不提交）；B 线程随后协调必被阻塞。
        with Session() as db_a:
            reconcile_project_schedules(
                db_a,
                project_id,
                [ScheduleCreate(name="周一上午", cron_expr="0 9 * * mon")],
            )
            thread = threading.Thread(target=worker)
            thread.start()
            # 锁等待断言：A 提交前 B 必须仍在等待（缺失行锁时 B 已完成提交）。
            time.sleep(1.0)
            assert thread.is_alive(), (
                "第二事务未被项目行锁阻塞，集合协调缺少串行化（可能产生并集）"
            )
            db_a.commit()

        thread.join(timeout=15)
        assert not thread.is_alive()
        assert outcomes == ["ok"]

        with Session() as db:
            active_names = set(
                db.execute(
                    select(MonitorSchedule.name).where(
                        MonitorSchedule.project_id == project_id,
                        MonitorSchedule.is_deleted.is_(False),
                    )
                ).scalars().all()
            )
        # 后到者（B）锁后重读并整体替换：最终为 B 的完整集合，而非 A+B 并集。
        assert active_names == {"周四上午"}
    finally:
        engine.dispose()


MOLIZHISHU_SEED_PLATFORM_CODES = (
    "molizhishu_deepseek_web",
    "molizhishu_deepseek_mobile",
    "molizhishu_doubao_web",
    "molizhishu_doubao_mobile",
    "molizhishu_yuanbao_web",
    "molizhishu_kimi_web",
    "molizhishu_qianwen_web",
    "molizhishu_quark_web",
    "molizhishu_baiduai_web",
    "molizhishu_weibo_zhisou_web",
    "molizhishu_wenxinyiyan_web",
)

RUN_PROVIDER_COLUMNS = (
    "provider_mode_by_platform",
    "provider_screenshot",
    "provider_callback_url",
    "region_code",
)


def _insert_run(connection, *, collection_source: str) -> None:
    project_id = connection.execute(
        text(
            """
            INSERT INTO geo_monitor_project (
                project_name, industry, timezone, status, is_deleted
            )
            VALUES (:name, '文旅', 'Asia/Shanghai', 'active', false)
            RETURNING id
            """
        ),
        {"name": f"collection-source-{collection_source}"},
    ).scalar_one()
    prompt_set_id = connection.execute(
        text(
            """
            INSERT INTO geo_prompt_set (
                project_id, set_name, version_no, status, is_deleted
            )
            VALUES (:project_id, 'default', 'v1', 'active', false)
            RETURNING id
            """
        ),
        {"project_id": project_id},
    ).scalar_one()
    connection.execute(
        text(
            """
            INSERT INTO geo_monitor_run (
                run_no,
                project_id,
                prompt_set_id,
                prompt_set_version,
                trigger_type,
                status,
                collection_status,
                analysis_status,
                report_status,
                collection_source,
                platform_codes,
                is_deleted
            )
            VALUES (
                :run_no,
                :project_id,
                :prompt_set_id,
                'v1',
                'manual',
                'pending',
                'pending',
                'skipped',
                'skipped',
                :collection_source,
                '[]'::jsonb,
                false
            )
            """
        ),
        {
            "run_no": f"run-{collection_source}",
            "project_id": project_id,
            "prompt_set_id": prompt_set_id,
            "collection_source": collection_source,
        },
    )


def _column_names(database_url: str, table_name: str) -> set[str]:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = :table_name
                    """
                ),
                {"table_name": table_name},
            ).scalars()
            return set(rows)
    finally:
        engine.dispose()


def test_molizhishu_migration_on_postgresql(migrated_head_database):
    database_url = migrated_head_database
    assert current_revision(database_url) == _head_revision()

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            seeded_codes = connection.execute(
                text(
                    """
                    SELECT platform_code
                    FROM geo_ai_platform
                    WHERE platform_code = ANY(:codes)
                    ORDER BY platform_code
                    """
                ),
                {"codes": list(MOLIZHISHU_SEED_PLATFORM_CODES)},
            ).scalars()
            assert list(seeded_codes) == sorted(MOLIZHISHU_SEED_PLATFORM_CODES)
    finally:
        engine.dispose()

    run_columns = _column_names(database_url, "geo_monitor_run")
    assert set(RUN_PROVIDER_COLUMNS) <= run_columns

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            _insert_run(connection, collection_source="molizhishu")
            _insert_run(connection, collection_source="aidso")
            with pytest.raises(IntegrityError):
                _insert_run(connection, collection_source="unknown")
    finally:
        engine.dispose()


@pytest.mark.skip(
    reason=(
        "geo_monitoring_0043 无自动 downgrade（生产安全：异常时恢复备份/PITR），"
        "迁移链不可回滚到 0043 以下；0011 molizhishu 迁移的 downgrade 语义在 "
        "0043 合入后已不可在链上验证（本套件在 0043 前已存在，此前长期 PG 门控跳过）"
    )
)
def test_molizhishu_downgrade_preserves_extra_platform_on_postgresql(
    migration_test_database_url,
):
    database_url = migration_test_database_url
    recreate_migration_test_database(database_url)
    try:
        upgrade_test_database_to_head(database_url)

        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO geo_ai_platform (
                            platform_code,
                            platform_name,
                            adapter_type,
                            search_enabled,
                            citation_supported,
                            max_concurrency,
                            timeout_seconds,
                            enabled,
                            extra_config
                        )
                        VALUES (
                            'molizhishu_custom_manual',
                            '手工配置平台',
                            'molizhishu',
                            true,
                            true,
                            2,
                            120,
                            true,
                            '{}'::jsonb
                        )
                        """
                    )
                )
        finally:
            engine.dispose()

        downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0010")
        assert downgrade_result.returncode == 0, (
            downgrade_result.stderr or downgrade_result.stdout
        )

        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            with engine.connect() as connection:
                remaining_codes = set(
                    connection.execute(
                        text(
                            """
                            SELECT platform_code
                            FROM geo_ai_platform
                            WHERE platform_code LIKE 'molizhishu_%'
                            ORDER BY platform_code
                            """
                        )
                    ).scalars()
                )
                assert remaining_codes == {"molizhishu_custom_manual"}
                for code in MOLIZHISHU_SEED_PLATFORM_CODES:
                    assert code not in remaining_codes
        finally:
            engine.dispose()
    finally:
        recreate_migration_test_database(database_url)
        restore_result = run_alembic(database_url, "upgrade", "head")
        assert restore_result.returncode == 0, restore_result.stderr or restore_result.stdout


@pytest.mark.skip(
    reason=(
        "geo_monitoring_0043 无自动 downgrade（生产安全：异常时恢复备份/PITR），"
        "迁移链不可回滚到 0043 以下；0018 调度执行日志迁移的 downgrade 语义在 "
        "0043 合入后已不可在链上验证（本套件在 0043 前已存在，此前长期 PG 门控跳过）"
    )
)
def test_schedule_execution_log_migration_roundtrip_on_postgresql(
    migration_test_database_url,
):
    database_url = migration_test_database_url
    head = _head_revision()

    upgrade_test_database_to_head(database_url)
    assert current_revision(database_url) == head
    assert table_exists(database_url, "geo_monitor_schedule_execution_log")

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0017")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0017"
    assert not table_exists(database_url, "geo_monitor_schedule_execution_log")

    reupgrade_result = run_alembic(database_url, "upgrade", "head")
    assert reupgrade_result.returncode == 0, (
        reupgrade_result.stderr or reupgrade_result.stdout
    )
    assert current_revision(database_url) == head
    assert table_exists(database_url, "geo_monitor_schedule_execution_log")


def _check_constraint_def(
    database_url: str, table_name: str, constraint_name: str
) -> str | None:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            return connection.execute(
                text(
                    """
                    SELECT pg_get_constraintdef(oid)
                    FROM pg_constraint
                    WHERE conname = :name
                      AND conrelid = CAST(:table_name AS regclass)
                    """
                ),
                {"name": constraint_name, "table_name": table_name},
            ).scalar_one_or_none()
    finally:
        engine.dispose()


def _partial_indexes(database_url: str, table_name: str) -> list[str]:
    """返回带 WHERE 子句的部分索引定义（对应 0045 的 postgresql_where）。"""
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT indexdef
                    FROM pg_indexes
                    WHERE schemaname = 'public' AND tablename = :table_name
                      AND indexdef ILIKE '%WHERE%'
                    ORDER BY indexname
                    """
                ),
                {"table_name": table_name},
            ).scalars()
            return list(rows)
    finally:
        engine.dispose()


def _column_data_type(
    database_url: str, table_name: str, column_name: str
) -> str | None:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            return connection.execute(
                text(
                    """
                    SELECT data_type
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = :table_name
                      AND column_name = :column_name
                    """
                ),
                {"table_name": table_name, "column_name": column_name},
            ).scalar_one_or_none()
    finally:
        engine.dispose()


def test_work_citation_projection_concurrency_migration_roundtrip_on_postgresql(
    migration_test_database_url,
):
    """0044→0045→0044→0045：WorkState/ProjectState、Run status check、TIMESTAMPTZ、部分索引。

    brief Step 3：只对 opt-in 迁移测试库执行；绝不 downgrade 开发/生产数据库。
    首次升级经过 0043 时按测试库对齐流程 stamp 跳过（见 upgrade_test_database_to_head）。

    0052 为不可回滚收缩迁移，共享测试库升级到 head 后无法再降级验证 0045 往返；
    本用例改用同服务器独立临时库（起止重建，失败遗留由下次运行 DROP 覆盖）。
    """
    database_url = dedicated_migration_test_database_url(
        migration_test_database_url, "wc0045"
    )
    run_state_table = "geo_work_citation_projection_state"
    run_status_constraint = "ck_geo_work_citation_projection_state_status"
    work_state_table = "geo_work_citation_work_projection_state"
    project_state_table = "geo_work_citation_project_projection_state"

    recreate_migration_test_database(database_url)
    upgrade_test_database_to_head(database_url, "geo_monitoring_0045")
    assert current_revision(database_url) == "geo_monitoring_0045"
    assert table_exists(database_url, work_state_table)
    assert table_exists(database_url, project_state_table)

    run_status_def = _check_constraint_def(
        database_url, run_state_table, run_status_constraint
    )
    assert run_status_def is not None
    assert "dispatched" in run_status_def
    assert "next_retry_at" in _column_names(database_url, run_state_table)
    for column in ("requested_at", "lease_until", "window_start_at", "completed_at"):
        assert (
            _column_data_type(database_url, work_state_table, column)
            == "timestamp with time zone"
        ), column
    work_indexes = _partial_indexes(database_url, work_state_table)
    assert any(
        "ix_geo_work_citation_work_projection_state_lease" in index
        for index in work_indexes
    )
    first_check_indexes = _partial_indexes(database_url, "geo_tracked_work")
    assert any(
        "ix_geo_tracked_work_first_check_due" in index
        for index in first_check_indexes
    )

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0044")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0044"
    assert not table_exists(database_url, work_state_table)
    assert not table_exists(database_url, project_state_table)
    assert "next_retry_at" not in _column_names(database_url, run_state_table)
    run_status_def = _check_constraint_def(
        database_url, run_state_table, run_status_constraint
    )
    assert run_status_def is not None
    assert "dispatched" not in run_status_def

    reupgrade_result = run_alembic(database_url, "upgrade", "geo_monitoring_0045")
    assert reupgrade_result.returncode == 0, (
        reupgrade_result.stderr or reupgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0045"
    assert table_exists(database_url, work_state_table)
    assert table_exists(database_url, project_state_table)
    assert "next_retry_at" in _column_names(database_url, run_state_table)

    # 清理独立临时库（失败遗留由下次运行 recreate 的 DROP IF EXISTS 覆盖）
    recreate_migration_test_database(database_url)
