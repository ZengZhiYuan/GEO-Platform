"""PostgreSQL migration roundtrip and constraint integration tests."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.geo_monitoring.models import MonitorProject
from app.geo_monitoring.schemas import ScheduleCreate
from app.models.schedule import GeoSchedule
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


def test_unified_schedule_expand_backfill_and_global_rows_on_postgresql(
    migrated_head_database,
):
    """0050 旧列 INSERT → 升级 0052 → 回填断言；全局 Cron/Interval 行允许 project_id=NULL。

    在全新测试库上：先 0052 → 0050（纯项目数据时 downgrade 允许），用 0050 的旧列
    集合写入 schedule / execution log，再升级 0052 验证幂等回填；随后插入
    ``project_id=NULL`` 的全局 Cron / Interval 行确认旧列放宽后 schema 允许。
    """
    database_url = migrated_head_database
    assert current_revision(database_url) == _head_revision()

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0050")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0050"

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            project_id, run_id = _seed_project_and_run(connection)
            schedule_id = connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (
                        project_id, name, cron_expr, timezone, enabled, is_deleted
                    )
                    VALUES (
                        :project_id, 'expand-backfill', '0 9 * * *',
                        'Asia/Shanghai', true, false
                    )
                    RETURNING id
                    """
                ),
                {"project_id": project_id},
            ).scalar_one()
            connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule_execution_log (
                        schedule_id, project_id, planned_fire_time, actual_fire_time,
                        status, run_id, idempotency_key, is_deleted
                    )
                    VALUES (
                        :schedule_id, :project_id, now(), now(), 'started',
                        :run_id, 'expand-backfill-log-1', false
                    )
                    """
                ),
                {
                    "schedule_id": schedule_id,
                    "project_id": project_id,
                    "run_id": run_id,
                },
            )
    finally:
        engine.dispose()

    upgrade_result = run_alembic(database_url, "upgrade", "geo_monitoring_0052")
    assert upgrade_result.returncode == 0, (
        upgrade_result.stderr or upgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0052"

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            schedule_row = connection.execute(
                text(
                    """
                    SELECT project_id, code, task_class, task_type, scope_type, scope_id,
                           managed_by, trigger_type, interval_seconds, anchor_at,
                           task_payload
                    FROM geo_monitor_schedule
                    WHERE id = :schedule_id
                    """
                ),
                {"schedule_id": schedule_id},
            ).one()
            assert schedule_row.project_id == project_id
            assert schedule_row.code is None
            assert schedule_row.task_class == "business"
            assert schedule_row.task_type == "monitor_run"
            assert schedule_row.scope_type == "project"
            assert schedule_row.scope_id == project_id
            assert schedule_row.managed_by == "project"
            assert schedule_row.trigger_type == "cron"
            assert schedule_row.interval_seconds is None
            assert schedule_row.anchor_at is None
            assert schedule_row.task_payload == {}

            log_row = connection.execute(
                text(
                    """
                    SELECT schedule_id, project_id, task_class, task_type, trigger_type,
                           scope_type, scope_id, subject_type, subject_id,
                           blocking_subject_type, blocking_subject_id, attempt_count,
                           schedule_code
                    FROM geo_monitor_schedule_execution_log
                    WHERE idempotency_key = 'expand-backfill-log-1'
                    """
                )
            ).one()
            assert log_row.schedule_id == schedule_id
            assert log_row.project_id == project_id
            assert log_row.task_class == "business"
            assert log_row.task_type == "monitor_run"
            assert log_row.trigger_type == "cron"
            assert log_row.scope_type == "project"
            assert log_row.scope_id == project_id
            assert log_row.subject_type == "monitor_run"
            assert log_row.subject_id == str(run_id)
            assert log_row.blocking_subject_type is None
            assert log_row.blocking_subject_id is None
            assert log_row.attempt_count == 1
            assert log_row.schedule_code is None

            # 全局 Cron / Interval 行允许旧 project_id=NULL（旧列已放宽）
            connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (
                        project_id, name, cron_expr, timezone, task_class, task_type,
                        scope_type, scope_id, managed_by, trigger_type, enabled,
                        task_payload, is_deleted
                    )
                    VALUES (
                        NULL, 'global-cron', '0 9 * * *', 'Asia/Shanghai', 'system',
                        'platform_schedule_sync', 'global', NULL, 'platform', 'cron',
                        true, '{}'::jsonb, false
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (
                        project_id, name, cron_expr, timezone, task_class, task_type,
                        scope_type, scope_id, managed_by, trigger_type, interval_seconds,
                        anchor_at, enabled, task_payload, is_deleted
                    )
                    VALUES (
                        NULL, 'global-interval', NULL, NULL, 'system',
                        'platform_schedule_sync', 'global', NULL, 'platform', 'interval',
                        3600, now(), true, '{}'::jsonb, false
                    )
                    """
                )
            )
    finally:
        engine.dispose()

    # 0053 contract 要求平台行 code 非空：删除本用例的全局探针行（0052 阶段插入时
    # 尚未要求 code），再恢复 head，避免留下 0053 校验不可通过的数据污染后续用例。
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    DELETE FROM geo_monitor_schedule
                    WHERE name IN ('global-cron', 'global-interval')
                    """
                )
            )
    finally:
        engine.dispose()
    restore_result = run_alembic(database_url, "upgrade", "head")
    assert restore_result.returncode == 0, (
        restore_result.stderr or restore_result.stdout
    )
    assert current_revision(database_url) == _head_revision()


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


def test_geo_schedule_name_unique_per_project_on_postgresql(
    migrated_head_database,
):
    """head（0055：project_id 兼容列已删）项目内名称唯一由
    uq_geo_schedule_active_project_name 承担——谓词为
    ``scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = false``，
    项目行以通用 scope_id 引用项目。

    旧 uq_geo_monitor_schedule_project_name 已在 0053 删除；project_id 兼容列
    在 0055 删除；分类字段在 0053 为 NOT NULL，INSERT 必须携带完整分类列
    （临时默认已删除）。
    """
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
                    INSERT INTO geo_schedule (
                        name, cron_expr, timezone, enabled, is_deleted,
                        task_class, task_type, scope_type, scope_id, managed_by,
                        trigger_type, task_payload
                    )
                    VALUES (
                        'daily', '0 9 * * *', 'Asia/Shanghai', true, false,
                        'business', 'monitor_run', 'project', :project_id, 'project',
                        'cron', '{}'::jsonb
                    )
                    """
                ),
                {"project_id": project_id},
            )
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        """
                        INSERT INTO geo_schedule (
                            name, cron_expr, timezone, enabled, is_deleted,
                            task_class, task_type, scope_type, scope_id, managed_by,
                            trigger_type, task_payload
                        )
                        VALUES (
                            'daily', '0 10 * * *', 'Asia/Shanghai',
                            true, false, 'business', 'monitor_run', 'project',
                            :project_id, 'project', 'cron', '{}'::jsonb
                        )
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
                    select(GeoSchedule.name).where(
                        GeoSchedule.scope_id == project_id,
                        GeoSchedule.is_deleted.is_(False),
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


# ---------- 统一定时调度表改造 contract（0053）PostgreSQL 集成 ----------

# 0053 后最终 schema 的约束/索引名称（§6.2/§6.3/§6.5 + 0018 遗留验证项）
_FINAL_SCHEDULE_CHECKS = (
    "ck_geo_schedule_task_class",
    "ck_geo_schedule_scope",
    "ck_geo_schedule_managed_by",
    "ck_geo_schedule_trigger",
    "ck_geo_schedule_misfire_policy",
)
_FINAL_GENERIC_INDEXES = (
    "uq_geo_schedule_active_code",
    "uq_geo_schedule_active_project_name",
    "ix_geo_schedule_sync_candidates",
    "ix_geo_schedule_project_enabled",
    "ix_geo_schedule_class_managed_enabled",
    "ix_geo_schedule_execution_log_schedule_planned",
    "ix_geo_schedule_execution_log_scope_planned",
    "ix_geo_schedule_execution_log_finished",
)
_RELEASED_OLD_INDEXES = (
    "uq_geo_monitor_schedule_project_name",
    "ix_geo_monitor_schedule_project_enabled",
    "ix_geo_schedule_execution_log_project_planned",
)


def _seed_contract_project(connection, name: str) -> int:
    return connection.execute(
        text(
            """
            INSERT INTO geo_monitor_project (
                project_name, industry, timezone, status, is_deleted
            )
            VALUES (:name, '文旅', 'Asia/Shanghai', 'active', false)
            RETURNING id
            """
        ),
        {"name": name},
    ).scalar_one()


def _insert_schedule_probe(connection, scope_ref, *, expect_constraint, **overrides):
    """head（0055：project_id 兼容列已删）插入探针行，断言被目标 CHECK 拒绝。

    项目型探针用通用 scope_id 指向项目；0055 head 下 geo_schedule 不再有
    project_id 兼容列（0055 删除），其余约束（ck_geo_schedule_*，0053 建立，
    0054/0055 未动）与各探针的约束违反意图不变。
    """
    values = {
        "name": "contract-probe",
        "task_class": "business",
        "task_type": "monitor_run",
        "scope_type": "project",
        "scope_id": scope_ref,
        "managed_by": "project",
        "trigger_type": "cron",
        "cron_expr": "0 9 * * *",
        "timezone": "Asia/Shanghai",
        "interval_seconds": None,
        "anchor_at": None,
        "task_payload": "{}",
        "enabled": True,
        "is_deleted": False,
    }
    values.update(overrides)
    columns = ", ".join(values)
    placeholders = ", ".join(f":{key}" for key in values)
    with pytest.raises(IntegrityError, match=expect_constraint):
        # SAVEPOINT：PG 上语句失败会中止整个事务，必须让每次故意失败只
        # 回滚本保存点，下一个探针才能继续在同一事务内执行（SQLite 无此
        # 语义，但此写法在两数据库上行为一致）。
        with connection.begin_nested():
            connection.execute(
                text(
                    f"INSERT INTO geo_schedule ({columns}) "
                    f"VALUES ({placeholders})"
                ),
                values,
            )


def _foreign_keys(database_url: str, table_name: str) -> set[tuple[str, str]]:
    """返回 (constraint_name, column_name) 集合（兼容外键断言）。"""
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT tc.constraint_name, kcu.column_name
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_name = kcu.constraint_name
                     AND tc.constraint_schema = kcu.constraint_schema
                    WHERE tc.table_schema = 'public'
                      AND tc.table_name = :table_name
                      AND tc.constraint_type = 'FOREIGN KEY'
                    """
                ),
                {"table_name": table_name},
            ).all()
            return {tuple(row) for row in rows}
    finally:
        engine.dispose()


def test_unified_schedule_contract_rejects_invalid_rows_on_postgresql(
    migrated_head_database,
):
    """head（0055：project_id 兼容列已删）跨字段 CHECK 拒绝非法 scope/trigger/managed_by。

    ck_geo_schedule_* 在 0053 建立，0054/0055 未动；探针以通用 scope_id 表示
    项目行，不再写入已删除的 project_id 兼容列。
    """
    database_url = migrated_head_database
    assert current_revision(database_url) == _head_revision()
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            project_id = _seed_contract_project(connection, "contract-reject-test")
            _insert_schedule_probe(
                connection,
                project_id,
                expect_constraint="ck_geo_schedule_scope",
                scope_type="project",
                scope_id=None,
            )
            _insert_schedule_probe(
                connection,
                project_id,
                expect_constraint="ck_geo_schedule_scope",
                scope_type="global",
                scope_id=7,
                managed_by="platform",
                code="scope-violation-probe",
            )
            _insert_schedule_probe(
                connection,
                project_id,
                expect_constraint="ck_geo_schedule_trigger",
                trigger_type="cron",
                cron_expr=None,
                timezone="UTC",
            )
            _insert_schedule_probe(
                connection,
                project_id,
                expect_constraint="ck_geo_schedule_trigger",
                trigger_type="interval",
                cron_expr=None,
                timezone=None,
                interval_seconds=0,
                anchor_at=datetime.now(timezone.utc),
            )
            _insert_schedule_probe(
                connection,
                project_id,
                expect_constraint="ck_geo_schedule_managed_by",
                managed_by="platform",
                code=None,
            )
            _insert_schedule_probe(
                connection,
                project_id,
                expect_constraint="ck_geo_schedule_managed_by",
                managed_by="project",
                task_type="optimization_analysis",
            )
    finally:
        engine.dispose()


def test_unified_schedule_contract_rejects_old_format_insert_on_postgresql(
    migrated_head_database,
):
    """0053 contract 期（旧表名 geo_monitor_schedule）旧格式 INSERT 被 NOT NULL 拒绝。

    0055 head 已删除 project_id 兼容列，旧格式 INSERT 的列集合在 head 已不存在；
    本用例显式降级到 0053（project_id 尚在，分类字段 NOT NULL 且无临时默认），
    以旧列集合验证 0053 建立的契约行为，断言后恢复 head（try/finally 保证）。
    """
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            project_id = _seed_contract_project(connection, "contract-old-format")
    finally:
        engine.dispose()

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0053")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0053"
    try:
        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            with engine.begin() as connection:
                with pytest.raises(IntegrityError, match="NOT NULL|not-null"):
                    connection.execute(
                        text(
                            """
                            INSERT INTO geo_monitor_schedule (
                                project_id, name, cron_expr, timezone, enabled, is_deleted
                            )
                            VALUES (
                                :project_id, 'old-format-probe', '0 9 * * *',
                                'Asia/Shanghai', true, false
                            )
                            """
                        ),
                        {"project_id": project_id},
                    )
        finally:
            engine.dispose()
    finally:
        restore_result = run_alembic(database_url, "upgrade", "head")
        assert restore_result.returncode == 0, (
            restore_result.stderr or restore_result.stdout
        )
        assert current_revision(database_url) == _head_revision()


def test_unified_schedule_contract_establishes_final_indexes_and_drops_old_on_postgresql(
    migrated_head_database,
):
    """head（0054 改名后）最终 schema：规范索引齐全、旧索引/旧监测 CHECK/兼容外键
    删除、新 CHECK 就位。"""
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            index_names = set(
                connection.execute(
                    text(
                        """
                        SELECT indexname
                        FROM pg_indexes
                        WHERE schemaname = 'public'
                          AND tablename IN (
                              'geo_schedule',
                              'geo_schedule_execution_log'
                          )
                        """
                    )
                ).scalars()
            )
    finally:
        engine.dispose()
    for name in _FINAL_GENERIC_INDEXES:
        assert name in index_names, name
    for name in _RELEASED_OLD_INDEXES:
        assert name not in index_names, name

    # 兼容 project_id/run_id 外键删除；log.schedule_id 外键保留（0054 改名后为最终名）
    assert _foreign_keys(database_url, "geo_schedule") == set()
    assert _foreign_keys(database_url, "geo_schedule_execution_log") == {
        ("geo_schedule_execution_log_schedule_id_fkey", "schedule_id")
    }

    assert (
        _check_constraint_def(
            database_url, "geo_schedule", "ck_geo_monitor_schedule_misfire_policy"
        )
        is None
    )
    for name in _FINAL_SCHEDULE_CHECKS:
        assert (
            _check_constraint_def(database_url, "geo_schedule", name)
            is not None
        ), name
    assert (
        _check_constraint_def(
            database_url,
            "geo_schedule_execution_log",
            "ck_geo_schedule_execution_log_status",
        )
        is not None
    )


def test_unified_schedule_contract_downgrade_preserves_data_and_relaxes_on_postgresql(
    migrated_head_database,
):
    """0053 downgrade 只放宽约束/恢复 Release A 旧索引与兼容外键，不删通用数据。

    head（0055）插入以通用列集合写入 global/platform 行（project_id 兼容列已删，
    0055 降级时按 scope_type 回填 project_id）；退回 0052 时按通用列断言数据保留
    全等。存在平台历史（global/platform 行）也可退回 0052——0052 已允许平台数据。
    """
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            _seed_contract_project(connection, "contract-downgrade")
            connection.execute(
                text(
                    """
                    INSERT INTO geo_schedule (
                        name, code, task_class, task_type, scope_type,
                        managed_by, trigger_type, interval_seconds, anchor_at,
                        task_payload, enabled, is_deleted
                    )
                    VALUES (
                        'global-fact-integrity', 'monitoring.fact_integrity_audit',
                        'system', 'fact_integrity_audit', 'global', 'platform',
                        'interval', 900, now(), '{}'::jsonb, true, false
                    )
                    """
                )
            )
            schedule_ids = connection.execute(
                text(
                    """
                    SELECT id, name, task_class, task_type, scope_type,
                           scope_id, managed_by, trigger_type, task_payload
                    FROM geo_schedule
                    ORDER BY id
                    """
                )
            ).all()
    finally:
        engine.dispose()

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0052")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0052"

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            after = connection.execute(
                text(
                    """
                    SELECT id, name, task_class, task_type, scope_type,
                           scope_id, managed_by, trigger_type, task_payload
                    FROM geo_monitor_schedule
                    ORDER BY id
                    """
                )
            ).all()
            assert after == schedule_ids
        # 临时 server defaults 恢复：旧格式 INSERT（省略分类字段）再次被允许；
        # 全局行无项目引用（scope_id 为 NULL，0055 降级不为其回填 project_id）
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (
                        project_id, name, cron_expr, timezone, enabled, is_deleted
                    )
                    VALUES (
                        :project_id, 'old-format-restored', '0 9 * * *',
                        'Asia/Shanghai', true, false
                    )
                    """
                ),
                {"project_id": schedule_ids[0].scope_id},
            )
    finally:
        engine.dispose()

    # Release A 旧索引/监测 CHECK/兼容外键恢复
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            index_names = set(
                connection.execute(
                    text(
                        """
                        SELECT indexname
                        FROM pg_indexes
                        WHERE schemaname = 'public'
                          AND tablename IN (
                              'geo_monitor_schedule',
                              'geo_monitor_schedule_execution_log'
                          )
                        """
                    )
                ).scalars()
            )
    finally:
        engine.dispose()
    for name in _RELEASED_OLD_INDEXES:
        assert name in index_names, name
    assert (
        _check_constraint_def(
            database_url, "geo_monitor_schedule", "ck_geo_monitor_schedule_misfire_policy"
        )
        is not None
    )
    assert (
        _check_constraint_def(
            database_url, "geo_monitor_schedule", "ck_geo_schedule_scope"
        )
        is None
    )
    assert _foreign_keys(database_url, "geo_monitor_schedule") == {
        ("geo_monitor_schedule_project_id_fkey", "project_id")
    }

    # 恢复 head（避免污染后续用例）
    restore_result = run_alembic(database_url, "upgrade", "head")
    assert restore_result.returncode == 0, (
        restore_result.stderr or restore_result.stdout
    )
    assert current_revision(database_url) == _head_revision()


def test_unified_schedule_contract_explain_uses_final_indexes_on_postgresql(
    migrated_head_database,
):
    """§6.5 Step 5：项目倒序分页与 (finished_at,id) 清理查询命中最终部分索引。

    事务内 SET LOCAL enable_seqscan=off 保证空表也走索引路径，EXPLAIN (FORMAT
    JSON) 断言计划中出现目标索引名且无顺序扫描。
    """
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL enable_seqscan = off"))
            project_id = _seed_contract_project(connection, "contract-explain")
            paging_plan = connection.execute(
                text(
                    """
                    EXPLAIN (FORMAT JSON)
                    SELECT id
                    FROM geo_schedule_execution_log
                    WHERE scope_type = 'project' AND scope_id = :scope_id
                      AND is_deleted = false
                    ORDER BY planned_fire_time DESC, id DESC
                    LIMIT 10
                    """
                ),
                {"scope_id": project_id},
            ).scalar()
            cleanup_plan = connection.execute(
                text(
                    """
                    EXPLAIN (FORMAT JSON)
                    SELECT id
                    FROM geo_schedule_execution_log
                    WHERE finished_at < :cutoff
                      AND status IN ('success', 'skipped', 'failed')
                    ORDER BY finished_at, id
                    LIMIT 100
                    """
                ),
                {"cutoff": datetime.now(timezone.utc)},
            ).scalar()
    finally:
        engine.dispose()
    # EXPLAIN (FORMAT JSON) 的 scalar() 返回 list[dict]，成员比较恒 False，
    # 必须对 json.dumps 后的文本做子串检查。
    paging_plan_text = json.dumps(paging_plan)
    cleanup_plan_text = json.dumps(cleanup_plan)
    assert "ix_geo_schedule_execution_log_scope_planned" in paging_plan_text, paging_plan_text
    assert "ix_geo_schedule_execution_log_finished" in cleanup_plan_text, cleanup_plan_text
    assert "Seq Scan" not in paging_plan_text, paging_plan_text
    assert "Seq Scan" not in cleanup_plan_text, cleanup_plan_text


def test_unified_schedule_rename_establishes_final_object_names_on_postgresql(
    migrated_head_database,
):
    """0054 head：物理表名 + 主键/序列/FK 对象名全部为最终 geo_schedule* 名。"""
    database_url = migrated_head_database
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            tables = set(
                connection.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                    )
                ).scalars()
            )
            assert "geo_schedule" in tables
            assert "geo_schedule_execution_log" in tables
            assert "geo_monitor_schedule" not in tables
            assert "geo_monitor_schedule_execution_log" not in tables

            pkeys = set(
                connection.execute(
                    text(
                        """
                        SELECT conrelid::regclass::text, conname
                        FROM pg_constraint
                        WHERE contype = 'p'
                          AND conrelid::regclass::text IN (
                              'geo_schedule', 'geo_schedule_execution_log'
                          )
                        """
                    )
                ).all()
            )
            assert ("geo_schedule", "geo_schedule_pkey") in pkeys, pkeys
            assert (
                "geo_schedule_execution_log",
                "geo_schedule_execution_log_pkey",
            ) in pkeys, pkeys

            sequences = set(
                connection.execute(
                    text(
                        "SELECT sequencename FROM pg_sequences "
                        "WHERE schemaname = 'public'"
                    )
                ).scalars()
            )
            assert "geo_schedule_id_seq" in sequences, sequences
            assert "geo_schedule_execution_log_id_seq" in sequences, sequences
            assert "geo_monitor_schedule_id_seq" not in sequences
            assert "geo_monitor_schedule_execution_log_id_seq" not in sequences

            assert _foreign_keys(database_url, "geo_schedule_execution_log") == {
                ("geo_schedule_execution_log_schedule_id_fkey", "schedule_id")
            }
    finally:
        engine.dispose()


def test_unified_schedule_rename_roundtrip_on_postgresql(
    migration_test_database_url,
):
    """0055 → 0053 → 0055：改名往返不丢数据；旧物理表名只在中间态出现。

    head（0055）以通用列集合插入项目行（project_id 兼容列已删，scope_id 指向
    项目）；0055 降级按 scope_type 回填 project_id，0053 中间态可读回通用列；
    往返 head 后 0053 升级校验（project_id==scope_id）与 0055 清理校验均通过。
    """
    database_url = migration_test_database_url
    head = _head_revision()

    upgrade_test_database_to_head(database_url)
    assert current_revision(database_url) == head

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.begin() as connection:
            project_id = _seed_contract_project(connection, "rename-roundtrip")
            connection.execute(
                text(
                    """
                    INSERT INTO geo_schedule (
                        name, code, task_class, task_type, scope_type,
                        scope_id, managed_by, trigger_type, cron_expr, timezone,
                        task_payload, enabled, is_deleted
                    )
                    VALUES (
                        'rename-probe', NULL, 'business', 'monitor_run',
                        'project', :project_id, 'project', 'cron', '0 9 * * *',
                        'Asia/Shanghai', '{}'::jsonb, true, false
                    )
                    """
                ),
                {"project_id": project_id},
            )
            probe = connection.execute(
                text(
                    """
                    SELECT id, name, task_class, scope_type, managed_by, trigger_type,
                           task_payload
                    FROM geo_schedule
                    WHERE name = 'rename-probe'
                    """
                )
            ).one()
    finally:
        engine.dispose()

    downgrade_result = run_alembic(database_url, "downgrade", "geo_monitoring_0053")
    assert downgrade_result.returncode == 0, (
        downgrade_result.stderr or downgrade_result.stdout
    )
    assert current_revision(database_url) == "geo_monitoring_0053"

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            after = connection.execute(
                text(
                    """
                    SELECT id, name, task_class, scope_type, managed_by, trigger_type,
                           task_payload
                    FROM geo_monitor_schedule
                    WHERE id = :schedule_id
                    """
                ),
                {"schedule_id": probe.id},
            ).one()
            assert after == probe
            tables = set(
                connection.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                    )
                ).scalars()
            )
    finally:
        engine.dispose()
    assert "geo_monitor_schedule" in tables
    assert "geo_monitor_schedule_execution_log" in tables
    assert "geo_schedule" not in tables
    assert "geo_schedule_execution_log" not in tables

    reupgrade_result = run_alembic(database_url, "upgrade", "head")
    assert reupgrade_result.returncode == 0, (
        reupgrade_result.stderr or reupgrade_result.stdout
    )
    assert current_revision(database_url) == head
