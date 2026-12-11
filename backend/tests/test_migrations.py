import importlib.util
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


BACKEND_DIR = Path(__file__).parents[1]
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"
_OFFLINE_DATABASE_URL = "postgresql+psycopg2://migration:test@localhost/migration_test"


def _run_alembic_sql(*args: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args, "--sql"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "DATABASE_URL": _OFFLINE_DATABASE_URL,
            "APP_ENV": "test",
            "NACOS_ENABLED": "false",
        },
        check=True,
    )
    return result.stdout


COLLECTION_NAME = "20260615_0002-geo_monitoring_0002_collection.py"
ANALYSIS_NAME = "20260615_0003-geo_monitoring_0003_analysis_metrics.py"
SCHEDULE_REPORT_NAME = "20260615_0004-geo_monitoring_0004_schedule_report.py"
REPORT_PDF_NAME = "20260623_0006-geo_monitoring_0006_report_pdf_format.py"
AIDSO_COLLECTION_SOURCE_NAME = (
    "20260624_0007-geo_monitoring_0007_aidso_collection_source.py"
)


def _migration_text() -> str:
    return (VERSIONS_DIR / COLLECTION_NAME).read_text(encoding="utf-8")


def test_collection_revision_extends_monitoring_baseline():
    migration = _migration_text()

    assert 'revision = "geo_monitoring_0002"' in migration
    assert 'down_revision = "geo_monitoring_0001"' in migration


def test_collection_revision_adds_run_and_task_runtime_columns():
    migration = _migration_text()

    for column in {
        "triggered_by",
        "total_tasks",
        "succeeded_tasks",
        "failed_tasks",
        "cancelled_tasks",
        "completed_at",
        "error_summary",
        "attempt_count",
        "max_attempts",
        "queued_at",
        "completed_at",
        "last_error_code",
        "last_error_message",
        "provider_request_id",
    }:
        assert f'"{column}"' in migration


def test_collection_revision_creates_answer_tables():
    migration = _migration_text()

    for table in {
        "geo_answer",
        "geo_answer_citation",
        "geo_answer_brand_result",
    }:
        assert f'"{table}"' in migration

    for column in {
        "task_id",
        "platform_code",
        "prompt_id",
        "raw_text",
        "normalized_text",
        "model_name",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "latency_ms",
        "collected_at",
        "raw_response_json",
        "citation_no",
        "title",
        "url",
        "domain",
        "source_type",
        "quoted_text",
        "brand_id",
        "is_mentioned",
        "mention_count",
        "first_position",
        "sentiment",
        "context_json",
    }:
        assert f'"{column}"' in migration


def test_collection_revision_adds_required_indexes_and_uniques():
    migration = _migration_text()

    for name in {
        "ix_geo_monitor_run_status_completed",
        "ix_geo_query_task_status_queued",
        "ix_geo_answer_platform_collected",
        "ix_geo_answer_citation_domain",
        "ix_geo_answer_brand_result_brand_mentioned",
        "uq_geo_answer_task",
        "uq_geo_answer_citation_answer_no",
        "uq_geo_answer_brand_result_answer_brand",
    }:
        assert f'"{name}"' in migration


def test_collection_downgrade_drops_new_objects_in_reverse_order():
    migration = _migration_text()

    brand_drop = migration.index('op.drop_table("geo_answer_brand_result")')
    citation_drop = migration.index('op.drop_table("geo_answer_citation")')
    answer_drop = migration.index('op.drop_table("geo_answer")')
    run_drop = migration.index('op.drop_column("geo_monitor_run", "triggered_by")')

    assert brand_drop < citation_drop < answer_drop < run_drop
    for table in {
        "geo_answer_brand_result",
        "geo_answer_citation",
        "geo_answer",
    }:
        assert f'op.drop_table("{table}")' in migration


def _analysis_migration_text() -> str:
    return (VERSIONS_DIR / ANALYSIS_NAME).read_text(encoding="utf-8")


def test_analysis_revision_extends_collection_revision():
    migration = _analysis_migration_text()

    assert 'revision = "geo_monitoring_0003"' in migration
    assert 'down_revision = "geo_monitoring_0002"' in migration


def test_analysis_revision_creates_analysis_tables():
    migration = _analysis_migration_text()

    for table in {
        "geo_agent_execution",
        "geo_platform_analysis",
        "geo_metric_snapshot",
        "geo_prompt_competitiveness",
        "geo_source_stat",
    }:
        assert f'"{table}"' in migration

    for column in {
        "run_id",
        "platform_code",
        "agent_code",
        "schema_version",
        "input_snapshot",
        "output_json",
        "model_provider",
        "model_name",
        "prompt_version",
        "prompt_tokens",
        "completion_tokens",
        "error_message",
        "started_at",
        "finished_at",
        "valid_answer_count",
        "data_completeness_rate",
        "brand_mention_count",
        "brand_mention_rate",
        "brand_first_count",
        "brand_first_rate",
        "brand_first_among_mentions_rate",
        "top_competitors",
        "top_sources",
        "prompt_competitiveness_summary",
        "improvement_json",
        "summary_json",
        "project_id",
        "prompt_id",
        "metric_code",
        "numerator",
        "denominator",
        "metric_value",
        "metric_json",
        "snapshot_at",
        "prompt_set_version",
        "is_comparable",
        "completeness_rate",
        "target_mentioned",
        "target_rank",
        "target_first",
        "competitors_json",
        "position_label",
        "competitiveness_score",
        "evidence_json",
        "domain",
        "source_name",
        "source_type",
        "citation_count",
        "brand_related_count",
        "share_rate",
        "rank_no",
    }:
        assert f'"{column}"' in migration


def test_analysis_revision_uses_jsonb_and_cascade_foreign_keys():
    migration = _analysis_migration_text()

    assert "JSONB" in migration
    assert 'ondelete="CASCADE"' in migration
    assert 'ForeignKey("geo_monitor_project.id", ondelete="CASCADE")' in migration
    assert 'ForeignKey("geo_monitor_run.id", ondelete="CASCADE")' in migration


def test_analysis_revision_uses_null_safe_unique_indexes():
    migration = _analysis_migration_text()

    assert "coalesce(platform_code, '')" in migration
    assert "coalesce(prompt_id, -1)" in migration
    for name in {
        "uq_geo_agent_execution_run_agent",
        "uq_geo_metric_snapshot_dimension",
        "uq_geo_source_stat_run_platform_domain",
    }:
        assert f'"{name}"' in migration
        assert "unique=True" in migration


def test_analysis_revision_adds_required_indexes_and_uniques():
    migration = _analysis_migration_text()

    for name in {
        "uq_geo_platform_analysis",
        "uq_geo_prompt_competitiveness",
        "uq_geo_agent_execution_run_agent",
        "uq_geo_metric_snapshot_dimension",
        "uq_geo_source_stat_run_platform_domain",
        "ix_geo_agent_execution_run_platform_agent",
        "ix_geo_metric_snapshot_trend",
        "ix_geo_prompt_competitiveness_run_prompt",
        "ix_geo_source_stat_run_platform_rank",
        "ck_geo_agent_execution_status",
        "ck_geo_platform_analysis_status",
    }:
        assert f'"{name}"' in migration


def test_analysis_downgrade_drops_new_objects_in_reverse_order():
    migration = _analysis_migration_text()

    source_drop = migration.index('op.drop_table("geo_source_stat")')
    prompt_comp_drop = migration.index('op.drop_table("geo_prompt_competitiveness")')
    snapshot_drop = migration.index('op.drop_table("geo_metric_snapshot")')
    platform_drop = migration.index('op.drop_table("geo_platform_analysis")')
    agent_drop = migration.index('op.drop_table("geo_agent_execution")')

    assert source_drop < prompt_comp_drop < snapshot_drop < platform_drop < agent_drop
    for table in {
        "geo_source_stat",
        "geo_prompt_competitiveness",
        "geo_metric_snapshot",
        "geo_platform_analysis",
        "geo_agent_execution",
    }:
        assert f'op.drop_table("{table}")' in migration


def _schedule_report_migration_text() -> str:
    return (VERSIONS_DIR / SCHEDULE_REPORT_NAME).read_text(encoding="utf-8")


def test_schedule_report_revision_extends_analysis_revision():
    migration = _schedule_report_migration_text()

    assert 'revision = "geo_monitoring_0004"' in migration
    assert 'down_revision = "geo_monitoring_0003"' in migration


def test_schedule_report_revision_creates_schedule_and_report_tables():
    migration = _schedule_report_migration_text()

    for table in {"geo_monitor_schedule", "geo_report"}:
        assert f'"{table}"' in migration

    for column in {
        "project_id",
        "name",
        "cron_expr",
        "timezone",
        "enabled",
        "next_run_at",
        "last_run_at",
        "misfire_policy",
        "run_id",
        "status",
        "format",
        "file_name",
        "relative_storage_path",
        "file_size",
        "checksum",
        "error_message",
        "completed_at",
    }:
        assert f'"{column}"' in migration


def test_schedule_report_revision_uses_cascade_foreign_keys():
    migration = _schedule_report_migration_text()

    assert 'ForeignKey("geo_monitor_project.id", ondelete="CASCADE")' in migration
    assert 'ForeignKey("geo_monitor_run.id", ondelete="CASCADE")' in migration


def test_schedule_report_revision_adds_required_indexes_and_uniques():
    migration = _schedule_report_migration_text()

    for name in {
        "uq_geo_monitor_schedule_project_name",
        "uq_geo_report_relative_storage_path",
        "ix_geo_monitor_schedule_project_enabled",
        "ix_geo_report_project_run",
        "ck_geo_monitor_schedule_misfire_policy",
        "ck_geo_report_status",
        "ck_geo_report_format",
        "ck_geo_report_relative_storage_path",
    }:
        assert f'"{name}"' in migration


def test_schedule_report_revision_rejects_absolute_storage_paths():
    migration = _schedule_report_migration_text()

    assert "relative_storage_path NOT LIKE '/%'" in migration
    assert "relative_storage_path !~ '^[A-Za-z]:'" in migration


def test_schedule_report_downgrade_drops_new_objects_in_reverse_order():
    migration = _schedule_report_migration_text()

    report_drop = migration.index('op.drop_table("geo_report")')
    schedule_drop = migration.index('op.drop_table("geo_monitor_schedule")')

    assert report_drop < schedule_drop
    for table in {"geo_report", "geo_monitor_schedule"}:
        assert f'op.drop_table("{table}")' in migration


def test_schedule_report_upgrade_sql_creates_tables_from_analysis_revision():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0003:geo_monitoring_0004")

    assert "CREATE TABLE geo_monitor_schedule" in sql
    assert "CREATE TABLE geo_report" in sql
    assert "ck_geo_report_relative_storage_path" in sql
    assert "uq_geo_monitor_schedule_project_name" in sql
    assert "version_num='geo_monitoring_0004'" in sql


def test_schedule_report_downgrade_sql_reverts_to_analysis_revision():
    sql = _run_alembic_sql("downgrade", "geo_monitoring_0004:geo_monitoring_0003")

    assert "DROP TABLE geo_report" in sql
    assert "DROP TABLE geo_monitor_schedule" in sql
    assert "version_num='geo_monitoring_0003'" in sql


def _report_pdf_migration_text() -> str:
    return (VERSIONS_DIR / REPORT_PDF_NAME).read_text(encoding="utf-8")


def test_report_pdf_revision_extends_monitor_setup_revision():
    migration = _report_pdf_migration_text()

    assert 'revision = "geo_monitoring_0006"' in migration
    assert 'down_revision = "geo_monitoring_0005"' in migration


def test_report_pdf_revision_allows_pdf_report_format():
    migration = _report_pdf_migration_text()

    assert "ck_geo_report_format" in migration
    assert "format IN ('md', 'html', 'pdf')" in migration


def test_report_pdf_upgrade_sql_updates_format_constraint():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0005:geo_monitoring_0006")

    assert "ck_geo_report_format" in sql
    assert "format IN ('md', 'html', 'pdf')" in sql
    assert "version_num='geo_monitoring_0006'" in sql


def test_aidso_collection_source_upgrade_sql_renders_seed_json():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0006:geo_monitoring_0007")

    assert "aidso_thinking_enabled_by_platform" in sql
    assert "aidso_doubao_web" in sql
    assert """'{"aidso_name": "DB"}'::jsonb""" in sql
    assert "version_num='geo_monitoring_0007'" in sql


MOLIZHISHU_COLLECTION_SOURCE_NAME = (
    "20260629_0011-geo_monitoring_0011_molizhishu_collection_source.py"
)


def _molizhishu_migration_text() -> str:
    return (VERSIONS_DIR / MOLIZHISHU_COLLECTION_SOURCE_NAME).read_text(
        encoding="utf-8"
    )


def test_molizhishu_collection_source_revision_extends_project_draft():
    migration = _molizhishu_migration_text()

    assert 'revision = "geo_monitoring_0011"' in migration
    assert 'down_revision = "geo_monitoring_0010"' in migration


def test_molizhishu_collection_source_extends_collection_source_check():
    migration = _molizhishu_migration_text()

    assert "ck_geo_monitor_run_collection_source" in migration
    assert "collection_source IN ('official', 'aidso', 'molizhishu')" in migration


def test_molizhishu_collection_source_adds_run_provider_columns():
    migration = _molizhishu_migration_text()

    for column in {
        "provider_mode_by_platform",
        "provider_screenshot",
        "provider_callback_url",
        "region_code",
    }:
        assert f'"{column}"' in migration


def test_molizhishu_collection_source_adds_query_task_provider_columns():
    migration = _molizhishu_migration_text()

    for column in {
        "provider_name",
        "provider_task_id",
        "provider_subtask_id",
        "provider_platform_code",
        "provider_mode",
        "provider_status",
        "provider_result_json",
        "provider_error_message",
    }:
        assert f'"{column}"' in migration


def test_molizhishu_collection_source_seeds_eleven_platforms():
    migration = _molizhishu_migration_text()

    for code in {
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
    }:
        assert code in migration
    assert migration.count('"molizhishu_platform"') == 11
    assert (
        "for code, name, molizhishu_platform, extra_config in MOLIZHISHU_PLATFORM_ROWS"
        in migration
    )


def test_molizhishu_collection_source_upgrade_sql_renders_check_and_seed():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0010:geo_monitoring_0011")

    assert "collection_source IN ('official', 'aidso', 'molizhishu')" in sql
    assert "provider_mode_by_platform" in sql
    assert "provider_task_id" in sql
    assert "molizhishu_doubao_web" in sql
    assert '"molizhishu_platform": "doubao"' in sql
    assert "version_num='geo_monitoring_0011'" in sql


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


def test_molizhishu_collection_source_downgrade_deletes_only_seeded_platforms():
    migration = _molizhishu_migration_text()
    downgrade_section = migration.split("def downgrade", maxsplit=1)[1]

    assert "platform_code LIKE 'molizhishu_%'" not in downgrade_section
    assert "_molizhishu_platform_codes_sql_list()" in downgrade_section
    assert "platform_code IN (" in downgrade_section
    for code in MOLIZHISHU_SEED_PLATFORM_CODES:
        assert code in migration


PROVIDER_BATCH_NAME = "20260630_0012-geo_monitoring_0012_provider_batch.py"


def _provider_batch_migration_text() -> str:
    return (VERSIONS_DIR / PROVIDER_BATCH_NAME).read_text(encoding="utf-8")


def test_provider_batch_revision_extends_molizhishu_collection_source():
    migration = _provider_batch_migration_text()

    assert 'revision = "geo_monitoring_0012"' in migration
    assert 'down_revision = "geo_monitoring_0011"' in migration


def test_provider_batch_creates_batch_table_and_query_task_link():
    migration = _provider_batch_migration_text()

    assert '"geo_provider_batch"' in migration
    assert '"provider_batch_id"' in migration
    for column in {
        "provider_task_id",
        "batch_no",
        "total_items",
        "completed_items",
        "failed_items",
        "raw_submit_json",
        "raw_status_json",
        "raw_result_json",
    }:
        assert f'"{column}"' in migration


def test_provider_batch_upgrade_sql_renders_table_and_fk():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0011:geo_monitoring_0012")

    assert "geo_provider_batch" in sql
    assert "provider_batch_id" in sql
    assert "version_num='geo_monitoring_0012'" in sql


def _molizhishu_provider_backfill_migration_text() -> str:
    matches = sorted(VERSIONS_DIR.glob("*0016*molizhishu_provider*"))
    assert len(matches) == 1, f"expected one 0016 migration, found {matches}"
    return matches[0].read_text(encoding="utf-8")


def test_molizhishu_provider_backfill_migration_updates_query_task_columns():
    migration = _molizhishu_provider_backfill_migration_text()

    assert 'revision = "geo_monitoring_0016"' in migration
    assert 'down_revision = "geo_monitoring_0015"' in migration
    for fragment in (
        "provider_name",
        "provider_task_id",
        "provider_subtask_id",
        "provider_request_id",
        "provider_platform_code",
        "provider_mode",
        "provider_status",
        "molizhishu_task_id",
        "molizhishu_subtask_id",
    ):
        assert fragment in migration
    assert (
        "geo_provider_batch" not in migration
        or "INSERT INTO geo_provider_batch" not in migration
    )


def test_molizhishu_provider_backfill_upgrade_sql_renders_updates():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0015:geo_monitoring_0016")

    assert "provider_task_id" in sql
    assert "molizhishu_task_id" in sql
    assert "version_num='geo_monitoring_0016'" in sql


SCHEDULE_EXECUTION_LOG_NAME = (
    "20260706_0018-geo_monitoring_0018_schedule_execution_log.py"
)


def _schedule_execution_log_migration_text() -> str:
    return (VERSIONS_DIR / SCHEDULE_EXECUTION_LOG_NAME).read_text(encoding="utf-8")


def test_schedule_execution_log_revision_extends_latest_revision():
    migration = _schedule_execution_log_migration_text()

    assert 'revision = "geo_monitoring_0018"' in migration
    assert 'down_revision = "geo_monitoring_0017"' in migration


def test_schedule_execution_log_revision_creates_log_table():
    migration = _schedule_execution_log_migration_text()

    assert '"geo_monitor_schedule_execution_log"' in migration
    for name in {
        "ck_geo_schedule_execution_log_status",
        "uq_geo_schedule_execution_log_idempotency_key",
        "ix_geo_schedule_execution_log_project_planned",
        "ix_geo_schedule_execution_log_schedule_planned",
        "ix_geo_schedule_execution_log_status",
    }:
        assert name in migration


PROVIDER_BRAND_RANKING_NAME = (
    "20260710_0021-geo_monitoring_0021_answer_provider_brand_ranking.py"
)


def _provider_brand_ranking_migration_text() -> str:
    return (VERSIONS_DIR / PROVIDER_BRAND_RANKING_NAME).read_text(encoding="utf-8")


def test_provider_brand_ranking_revision_extends_answer_reasoning():
    migration = _provider_brand_ranking_migration_text()

    assert 'revision = "geo_monitoring_0021"' in migration
    assert 'down_revision = "geo_monitoring_0020"' in migration


def test_provider_brand_ranking_creates_table_with_required_columns():
    migration = _provider_brand_ranking_migration_text()

    assert '"geo_answer_provider_brand_ranking"' in migration
    for column in {
        "answer_id",
        "provider_name",
        "brand_id",
        "provider_brand_name",
        "normalized_brand_name",
        "is_target",
        "in_competitor_rankings",
        "in_all_rankings",
        "mention_position",
        "competitor_rank",
        "all_rank",
        "effective_rank",
        "effective_rank_source",
        "rank_conflict",
        "normalization_version",
    }:
        assert f'"{column}"' in migration


def test_provider_brand_ranking_enforces_rank_and_target_constraints():
    migration = _provider_brand_ranking_migration_text()

    # 每非空 rank > 0、normalization_version > 0、来源枚举
    for constraint in {
        "ck_geo_answer_provider_brand_ranking_mention_position",
        "ck_geo_answer_provider_brand_ranking_competitor_rank",
        "ck_geo_answer_provider_brand_ranking_all_rank",
        "ck_geo_answer_provider_brand_ranking_effective_rank",
        "ck_geo_answer_provider_brand_ranking_normalization_version",
        "ck_geo_answer_provider_brand_ranking_effective_rank_source",
    }:
        assert constraint in migration
    # 每个 Answer 至多一条 is_target=true，且 (answer_id, normalized_brand_name) 唯一
    assert "uq_geo_answer_provider_brand_ranking_one_target" in migration
    assert "is_target = true AND is_deleted = false" in migration
    assert "uq_geo_answer_provider_brand_ranking_answer_name" in migration


# ---------- geo_monitoring_0039 有效行部分唯一索引：downgrade 安全守卫 ----------

SCHEDULE_ACTIVE_NAME_INDEX_NAME = (
    "20260810_0039-geo_monitoring_0039_schedule_active_name_index.py"
)


def _schedule_active_name_index_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0039_schedule_active_name_index",
        VERSIONS_DIR / SCHEDULE_ACTIVE_NAME_INDEX_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_schedule_table_with_partial_index(
    engine, rows: list[tuple[int, str, int]]
) -> None:
    """构造升级后的最小 schema：表 + 仅约束有效行的部分唯一索引。"""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_schedule (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    name VARCHAR(100) NOT NULL,
                    is_deleted BOOLEAN NOT NULL DEFAULT 0,
                    deleted_at DATETIME
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE UNIQUE INDEX uq_geo_monitor_schedule_project_name
                ON geo_monitor_schedule (project_id, name)
                WHERE is_deleted = 0
                """
            )
        )
        for project_id, name, is_deleted in rows:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (project_id, name, is_deleted)
                    VALUES (:project_id, :name, :is_deleted)
                    """
                ),
                {"project_id": project_id, "name": name, "is_deleted": is_deleted},
            )


def _run_downgrade(engine):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            _schedule_active_name_index_module().downgrade()


def test_schedule_active_name_index_downgrade_guard_rejects_active_plus_history():
    """有效行 + 同名历史软删除行（同名替换后的正常形态）必须受控拒绝。"""
    engine = create_engine("sqlite://")
    _seed_schedule_table_with_partial_index(
        engine,
        rows=[(1, "每日监测", 0), (1, "每日监测", 1)],
    )
    with pytest.raises(RuntimeError, match="无法安全恢复普通唯一索引"):
        _run_downgrade(engine)


def test_schedule_active_name_index_downgrade_guard_rejects_multiple_history_rows():
    """多条同名历史软删除行同样受控拒绝。"""
    engine = create_engine("sqlite://")
    _seed_schedule_table_with_partial_index(
        engine,
        rows=[(1, "每日监测", 1), (1, "每日监测", 1)],
    )
    with pytest.raises(RuntimeError, match="无法安全恢复普通唯一索引"):
        _run_downgrade(engine)


def test_schedule_active_name_index_downgrade_succeeds_without_duplicate_groups():
    """无同名重复组时 downgrade 成功，恢复为全量唯一索引。"""
    engine = create_engine("sqlite://")
    _seed_schedule_table_with_partial_index(
        engine,
        rows=[(1, "每日监测", 0), (1, "每周监测", 0), (2, "每日监测", 1)],
    )
    _run_downgrade(engine)

    with engine.connect() as conn:
        index_sql = conn.execute(
            text(
                """
                SELECT sql FROM sqlite_master
                WHERE type = 'index'
                  AND name = 'uq_geo_monitor_schedule_project_name'
                """
            )
        ).scalar_one()
    assert "WHERE" not in index_sql


def test_work_citation_concurrent_indexes_are_retry_safe() -> None:
    """并发建索引前先清理同名残留，避免 PostgreSQL 无效索引阻断重试。"""
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0041:geo_monitoring_0042")
    index_names = (
        "ix_geo_tracked_work_recheck_nulls_first",
        "ix_geo_observation_citation_match_hash_observation",
        "ix_geo_observation_citation_legacy_url_observation",
    )

    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS" not in sql
    for index_name in index_names:
        drop_statement = f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"
        create_statement = f"CREATE INDEX CONCURRENTLY {index_name}"
        assert drop_statement in sql
        assert create_statement in sql
        assert sql.index(drop_statement) < sql.index(create_statement)


WORK_CITATION_PROJECTION_NAME = (
    "20260813_0044-geo_monitoring_0044_work_citation_projection.py"
)


def _work_citation_projection_migration_text() -> str:
    return (VERSIONS_DIR / WORK_CITATION_PROJECTION_NAME).read_text(encoding="utf-8")


def test_work_citation_projection_revision_extends_current_head():
    migration = _work_citation_projection_migration_text()

    assert 'revision = "geo_monitoring_0044"' in migration
    assert 'down_revision = "geo_monitoring_0043"' in migration


def test_work_citation_projection_creates_three_timestamptz_tables():
    migration = _work_citation_projection_migration_text()

    for table in (
        "geo_work_citation_event",
        "geo_work_citation_daily",
        "geo_work_citation_projection_state",
    ):
        assert f'op.create_table(\n        "{table}"' in migration
        assert f'op.drop_table("{table}")' in migration

    # 三张表审计时间列（共享 _timestamptz_base_columns）+ 业务时间列均显式
    # TIMESTAMPTZ，stat_date 保持 DATE
    assert migration.count("sa.DateTime(timezone=True)") >= 11
    assert 'sa.Column("stat_date", sa.Date(), nullable=False)' in migration
    assert "TIMESTAMP WITHOUT TIME ZONE" not in migration


def test_work_citation_projection_declares_indexes_and_constraints():
    migration = _work_citation_projection_migration_text()

    for name in (
        "uq_geo_work_citation_event_work_observation",
        "uq_geo_work_citation_daily_work_date_platform",
        "uq_geo_work_citation_projection_state_run",
        "ix_geo_work_citation_event_project_run",
        "ix_geo_work_citation_event_project_date_platform_work",
        "ix_geo_work_citation_event_work_date_platform_business",
        "ix_geo_work_citation_event_work_prompt_date",
        "ix_geo_work_citation_event_observation",
        "ix_geo_work_citation_daily_project_date_platform_work",
        "ix_geo_work_citation_daily_work_date_platform",
        "ix_geo_work_citation_daily_project_platform_date",
        "ix_geo_work_citation_projection_state_scan",
        "ck_geo_work_citation_event_matched_count",
        "ck_geo_work_citation_daily_matched_ge_citation",
        "ck_geo_work_citation_daily_first_le_last",
        "ck_geo_work_citation_projection_state_status",
    ):
        assert name in migration


def test_work_citation_projection_downgrade_drops_in_reverse_order():
    migration = _work_citation_projection_migration_text()

    state_drop = migration.index('op.drop_table("geo_work_citation_projection_state")')
    daily_drop = migration.index('op.drop_table("geo_work_citation_daily")')
    event_drop = migration.index('op.drop_table("geo_work_citation_event")')

    assert state_drop < daily_drop < event_drop


def test_work_citation_projection_offline_sql_uses_timestamptz():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0043:geo_monitoring_0044")

    assert "TIMESTAMP WITH TIME ZONE" in sql
    assert "CREATE TABLE geo_work_citation_event" in sql
    assert "CREATE TABLE geo_work_citation_daily" in sql
    assert "CREATE TABLE geo_work_citation_projection_state" in sql
    assert "version_num='geo_monitoring_0044'" in sql


WORK_CITATION_PROJECTION_CONCURRENCY_NAME = (
    "20260816_0045-geo_monitoring_0045_work_citation_projection_concurrency.py"
)


def _work_citation_projection_concurrency_migration_text() -> str:
    return (VERSIONS_DIR / WORK_CITATION_PROJECTION_CONCURRENCY_NAME).read_text(
        encoding="utf-8"
    )


def test_work_citation_projection_concurrency_revision_extends_current_head():
    migration = _work_citation_projection_concurrency_migration_text()

    assert 'revision = "geo_monitoring_0045"' in migration
    assert 'down_revision = "geo_generate_0010"' in migration


def test_work_citation_projection_concurrency_offline_sql_renders_control_tables():
    sql = _run_alembic_sql("upgrade", "geo_generate_0010:geo_monitoring_0045")

    assert "CREATE TABLE geo_work_citation_work_projection_state" in sql
    assert "CREATE TABLE geo_work_citation_project_projection_state" in sql
    assert "next_retry_at" in sql
    assert "dispatched" in sql
    assert "last_checked_at IS NULL" in sql
    assert "version_num='geo_monitoring_0045'" in sql


def test_work_citation_projection_concurrency_offline_sql_drops_old_run_state_check():
    sql = _run_alembic_sql("upgrade", "geo_generate_0010:geo_monitoring_0045")

    assert (
        "ALTER TABLE geo_work_citation_projection_state "
        "DROP CONSTRAINT ck_geo_work_citation_projection_state_status"
    ) in sql


def test_work_citation_projection_concurrency_declares_work_state_constraints():
    migration = _work_citation_projection_concurrency_migration_text()

    for name in (
        "uq_geo_work_citation_work_projection_state_work",
        "ck_geo_work_citation_work_projection_state_status",
        "ck_geo_work_citation_work_projection_state_requested_generation",
        "ck_geo_work_citation_work_projection_state_completed_generation",
        "ck_geo_work_citation_work_projection_state_completed_le_req",
        "ck_geo_work_citation_work_projection_state_operation",
        "ck_geo_work_citation_work_projection_state_window",
        "ck_geo_work_citation_work_projection_state_priority",
        "ix_geo_work_citation_work_projection_state_scan",
        "ix_geo_work_citation_work_projection_state_lease",
        "ix_geo_work_citation_work_projection_state_project_status",
    ):
        assert name in migration

def test_skeleton_subtype_migration_backfills_legacy_fetch_counters_before_check():
    """历史分类计数必须先映射到 fetch 口径，再替换更严格的计数约束。"""
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0064:geo_generate_0011")

    add_fetch_columns = sql.index(
        "ALTER TABLE geo_skeleton_analysis_run ADD COLUMN url_fetch_failed"
    )
    backfill = sql.index("UPDATE geo_skeleton_analysis_run")
    drop_old_check = sql.index(
        "ALTER TABLE geo_skeleton_analysis_run DROP CONSTRAINT "
        "ck_geo_skeleton_analysis_run_counters"
    )
    create_new_check = sql.index(
        "ALTER TABLE geo_skeleton_analysis_run ADD CONSTRAINT "
        "ck_geo_skeleton_analysis_run_counters"
    )

    assert "SET url_fetch_succeeded = url_total" in sql
    assert "url_fetch_failed = 0" in sql
    assert add_fetch_columns < backfill < drop_old_check < create_new_check


def test_skeleton_subtype_migration_refuses_in_progress_runs_before_ddl(
    monkeypatch,
):
    """旧 Worker 仍可能写旧计数时，online upgrade 必须在 DDL 前失败。"""
    migration_path = (
        VERSIONS_DIR / "20260820_0048-geo_generate_0011_geo_skeleton_subtype.py"
    )
    spec = importlib.util.spec_from_file_location(
        "geo_generate_0011_geo_skeleton_subtype", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    class _CountResult:
        @staticmethod
        def scalar():
            return 1

    class _Bind:
        @staticmethod
        def execute(statement, params):
            return _CountResult()

    class _OnlineOperations:
        @staticmethod
        def get_context():
            return type("Context", (), {"as_sql": False})()

        @staticmethod
        def get_bind():
            return _Bind()

    monkeypatch.setattr(migration, "op", _OnlineOperations())

    with pytest.raises(RuntimeError, match="存在 1 条 pending/running"):
        migration.upgrade()


# ---------- 二期竞争周期报告合并迁移：geo_monitoring_0048 ----------

COMPETITIVE_REPORT_V2_NAME = (
    "20260821_0048-geo_monitoring_0048_competitive_report_v2.py"
)


def _competitive_report_v2_migration_text() -> str:
    return (VERSIONS_DIR / COMPETITIVE_REPORT_V2_NAME).read_text(encoding="utf-8")


def test_competitive_report_v2_revision_extends_current_head():
    migration = _competitive_report_v2_migration_text()

    assert 'revision = "geo_monitoring_0048"' in migration
    assert 'down_revision = "geo_monitoring_0047"' in migration


def test_competitive_report_v2_adds_report_template_metadata():
    migration = _competitive_report_v2_migration_text()

    assert 'sa.Column("template_code", sa.String(length=64)' in migration
    assert 'server_default="structured"' in migration
    assert '"data_scope_snapshot"' in migration
    assert 'sa.Column("data_completeness", sa.String(length=16)' in migration
    assert (
        "UPDATE geo_report SET template_code = 'structured'"
        " WHERE template_code IS NULL" in migration
    )
    assert 'op.drop_constraint("uq_geo_report_period"' in migration
    assert (
        '["project_id", "report_type", "period_start", "period_end", "format", '
        '"template_code"]' in migration
    )


def test_competitive_report_v2_creates_projection_subscription_tables():
    migration = _competitive_report_v2_migration_text()

    assert 'op.create_table(' in migration
    assert '"geo_report_generation_projection"' in migration
    assert '"geo_report_template_subscription"' in migration
    # 行动项台账已移除；本期不建排期表与返稿台账表
    assert '"geo_report_operational_action"' not in migration
    assert '"geo_content_publication_plan"' not in migration
    assert '"geo_work_delivery_ledger"' not in migration
    for name in (
        "uq_geo_report_generation_projection_source",
        "ck_geo_report_generation_projection_source_type",
        "uq_geo_report_template_subscription",
        "ck_geo_report_subscription_template",
        "ck_geo_report_subscription_type",
        "prompt_ids",
    ):
        assert name in migration


def test_competitive_report_v2_downgrade_restores_old_constraint():
    migration = _competitive_report_v2_migration_text()

    downgrade_section = migration.split("def downgrade", maxsplit=1)[1]
    assert 'op.drop_constraint("uq_geo_report_period"' in downgrade_section
    assert '"project_id", "report_type", "period_start", "period_end", "format"' in downgrade_section
    assert 'op.drop_column("geo_report", "template_code")' in downgrade_section
    assert 'op.drop_table("geo_report_template_subscription")' in downgrade_section
    assert 'op.drop_table("geo_report_operational_action")' not in downgrade_section
    assert 'op.drop_table("geo_report_generation_projection")' in downgrade_section


def test_competitive_report_v2_upgrade_sql_renders_all_objects():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0047:geo_monitoring_0048")

    assert "template_code" in sql
    assert "CREATE TABLE geo_report_generation_projection" in sql
    assert "CREATE TABLE geo_report_operational_action" not in sql
    assert "CREATE TABLE geo_report_template_subscription" in sql
    assert "prompt_ids" in sql
    assert "version_num='geo_monitoring_0048'" in sql


# ---------- 报告 LLM 审计列迁移：geo_monitoring_0049 ----------

REPORT_LLM_SOURCE_OPTIMIZATION_NAME = (
    "20260824_0049-geo_monitoring_0049_report_llm_source_optimization.py"
)

_REPORT_LLM_AUDIT_COLUMNS = (
    "report_llm_input_snapshot",
    "report_llm_input_hash",
    "report_llm_schema_version",
    "report_llm_result_json",
    "report_llm_model",
    "report_llm_generated_at",
)


def _report_llm_source_optimization_migration_text() -> str:
    return (VERSIONS_DIR / REPORT_LLM_SOURCE_OPTIMIZATION_NAME).read_text(
        encoding="utf-8"
    )


def test_report_llm_source_optimization_revision_extends_current_head():
    migration = _report_llm_source_optimization_migration_text()

    assert 'revision = "geo_monitoring_0049"' in migration
    assert 'down_revision = "geo_monitoring_0048"' in migration


def test_report_llm_source_optimization_adds_six_audit_columns():
    migration = _report_llm_source_optimization_migration_text()

    for column in _REPORT_LLM_AUDIT_COLUMNS:
        assert f'"{column}"' in migration
    # 只动 geo_report；不操作生成域投影表，不删除任何表/数据
    assert "geo_report_generation_projection" not in migration
    assert "DROP TABLE" not in migration
    assert "DELETE" not in migration


def test_report_llm_source_optimization_downgrade_drops_six_columns():
    migration = _report_llm_source_optimization_migration_text()

    downgrade_section = migration.split("def downgrade", maxsplit=1)[1]
    for column in _REPORT_LLM_AUDIT_COLUMNS:
        assert f'op.drop_column("geo_report", "{column}")' in downgrade_section


def test_report_llm_source_optimization_upgrade_sql_adds_only_geo_report_columns():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0048:geo_monitoring_0049")

    for column in _REPORT_LLM_AUDIT_COLUMNS:
        assert f"ADD COLUMN {column}" in sql
    assert "CREATE TABLE" not in sql
    assert "DROP TABLE" not in sql
    assert "version_num='geo_monitoring_0049'" in sql


def test_report_projection_retirement_upgrade_sql_drops_obsolete_tables():
    """0050 removes the unconsumed projection and a legacy action-table residue."""
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0049:geo_monitoring_0050")

    assert "DROP TABLE geo_report_generation_projection" in sql
    assert "DROP TABLE IF EXISTS geo_report_operational_action" in sql
    assert "version_num='geo_monitoring_0050'" in sql


REPORT_PROJECTION_RETIREMENT_NAME = (
    "20260824_0050-geo_monitoring_0050_remove_obsolete_report_tables.py"
)


def _report_projection_retirement_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0050_remove_obsolete_report_tables",
        VERSIONS_DIR / REPORT_PROJECTION_RETIREMENT_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_report_projection_retirement(engine, operation: str) -> None:
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            getattr(_report_projection_retirement_module(), operation)()


def _seed_report_projection_retirement_tables(
    engine, *, include_legacy_action: bool
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE geo_report_generation_projection "
                "(id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL)"
            )
        )
        if include_legacy_action:
            conn.execute(
                text(
                    "CREATE TABLE geo_report_operational_action "
                    "(id INTEGER PRIMARY KEY)"
                )
            )
        conn.execute(
            text("CREATE TABLE geo_report_template_subscription (id INTEGER PRIMARY KEY)")
        )


def test_report_projection_retirement_sqlite_upgrade_and_downgrade_schema():
    """真实 SQLite 迁移只删除废表，且 downgrade 恢复 0049 投影结构。"""
    engine = create_engine("sqlite://")
    _seed_report_projection_retirement_tables(engine, include_legacy_action=True)

    _run_report_projection_retirement(engine, "upgrade")
    inspector = inspect(engine)
    assert "geo_report_generation_projection" not in inspector.get_table_names()
    assert "geo_report_operational_action" not in inspector.get_table_names()
    assert "geo_report_template_subscription" in inspector.get_table_names()

    _run_report_projection_retirement(engine, "downgrade")
    inspector = inspect(engine)
    projection_columns = {
        column["name"]
        for column in inspector.get_columns("geo_report_generation_projection")
    }
    assert {
        "id",
        "created_at",
        "updated_at",
        "deleted_at",
        "is_deleted",
        "tenant_id",
        "created_by",
        "updated_by",
        "project_id",
        "source_type",
        "source_id",
        "source_status",
        "effective_at",
        "snapshot_json",
    } <= projection_columns
    assert {
        "uq_geo_report_generation_projection_source": [
            "project_id",
            "source_type",
            "source_id",
        ]
    }.items() <= {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints(
            "geo_report_generation_projection"
        )
    }.items()
    assert {
        "ck_geo_report_generation_projection_source_type"
    } <= {
        constraint["name"]
        for constraint in inspector.get_check_constraints(
            "geo_report_generation_projection"
        )
    }
    assert {
        "ix_geo_report_generation_projection_project_type": [
            "project_id",
            "source_type",
        ],
        "ix_geo_report_generation_projection_tenant": ["tenant_id"],
    }.items() <= {
        index["name"]: index["column_names"]
        for index in inspector.get_indexes("geo_report_generation_projection")
    }.items()
    assert "geo_report_operational_action" not in inspector.get_table_names()
    assert "geo_report_template_subscription" in inspector.get_table_names()


def test_report_projection_retirement_sqlite_upgrade_accepts_canonical_schema():
    """标准 0049 schema 不含行动项表时，0050 仍可正常升级。"""
    engine = create_engine("sqlite://")
    _seed_report_projection_retirement_tables(engine, include_legacy_action=False)

    _run_report_projection_retirement(engine, "upgrade")

    inspector = inspect(engine)
    assert "geo_report_generation_projection" not in inspector.get_table_names()
    assert "geo_report_operational_action" not in inspector.get_table_names()
    assert "geo_report_template_subscription" in inspector.get_table_names()


# ---------- 统一定时调度表改造 expand：geo_monitoring_0052 ----------

UNIFIED_SCHEDULE_EXPAND_NAME = (
    "20260826_0052-geo_monitoring_0052_expand_unified_schedule.py"
)


def _unified_schedule_expand_migration_text() -> str:
    return (VERSIONS_DIR / UNIFIED_SCHEDULE_EXPAND_NAME).read_text(encoding="utf-8")


def test_unified_schedule_expand_revision_extends_current_head():
    migration = _unified_schedule_expand_migration_text()

    assert 'revision = "geo_monitoring_0052"' in migration
    # 与 test 分支报告再生 geo_monitoring_0051 撞号后，调度链顺延为 0052-0055，
    # expand 挂在报告再生 0051 之后（down_revision 不再是 0050）
    assert 'down_revision = "geo_monitoring_0051"' in migration


def test_unified_schedule_expand_relaxes_legacy_columns():
    migration = _unified_schedule_expand_migration_text()

    # 旧 project_id / cron_expr / timezone 放宽为可空；timezone 同时删除旧默认
    assert (
        'op.alter_column("geo_monitor_schedule", "project_id", '
        "existing_type=sa.BigInteger(), nullable=True)" in migration
    )
    assert (
        'op.alter_column("geo_monitor_schedule", "cron_expr", '
        "existing_type=sa.String(length=100), nullable=True)" in migration
    )
    assert (
        'op.alter_column("geo_monitor_schedule", "timezone", '
        "existing_type=sa.String(length=64), server_default=None, "
        "nullable=True)" in migration
    )
    assert (
        'op.alter_column("geo_monitor_schedule_execution_log", "project_id", '
        "existing_type=sa.BigInteger(), nullable=True)" in migration
    )


def test_unified_schedule_expand_gives_temporary_server_defaults_to_classification_fields():
    migration = _unified_schedule_expand_migration_text()

    # 五个分类字段 + 执行日志快照字段带临时 server defaults，兼容旧 INSERT
    for default in (
        'server_default="business"',
        'server_default="monitor_run"',
        'server_default="project"',
        'server_default="cron"',
    ):
        assert default in migration
    # schedule 与 log 各出现一次：task_class/task_type/scope_type/trigger_type
    assert migration.count('server_default="business"') >= 2
    assert migration.count('server_default="monitor_run"') >= 2
    assert migration.count('server_default="project"') >= 2
    assert migration.count('server_default="cron"') >= 2


def test_unified_schedule_expand_keeps_final_task_payload_default():
    migration = _unified_schedule_expand_migration_text()

    assert 'sa.Column("task_payload",' in migration
    assert 'server_default=sa.text("\'{}\'")' in migration


def test_unified_schedule_expand_log_has_lease_and_polymorphic_snapshot_columns():
    migration = _unified_schedule_expand_migration_text()

    for column in (
        "finished_at",
        "lease_expires_at",
        "schedule_code",
        "subject_type",
        "subject_id",
        "blocking_subject_type",
        "blocking_subject_id",
        "attempt_count",
    ):
        assert f'"{column}"' in migration


def test_unified_schedule_expand_backfills_schedule_and_log():
    migration = _unified_schedule_expand_migration_text()

    assert "task_class = COALESCE(task_class, 'business')" in migration
    assert "scope_id = COALESCE(scope_id, project_id)" in migration
    assert "task_payload = COALESCE(task_payload, '{}'::jsonb)" in migration
    assert "subject_id = COALESCE(subject_id, CAST(run_id AS varchar))" in migration
    assert (
        "blocking_subject_id = COALESCE(blocking_subject_id, "
        "CAST(blocking_run_id AS varchar))" in migration
    )
    assert "attempt_count = COALESCE(attempt_count, 1)" in migration
    assert migration.count("WHERE project_id IS NOT NULL") >= 2


def test_unified_schedule_expand_creates_generic_indexes():
    migration = _unified_schedule_expand_migration_text()

    for name in (
        "uq_geo_schedule_active_code",
        "uq_geo_schedule_active_project_name",
        "ix_geo_schedule_sync_candidates",
        "ix_geo_schedule_project_enabled",
        "ix_geo_schedule_class_managed_enabled",
        "ix_geo_schedule_execution_log_scope_planned",
        "ix_geo_schedule_execution_log_finished",
    ):
        assert name in migration


def test_unified_schedule_expand_upgrade_sql_renders_columns_backfill_and_indexes():
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0050:geo_monitoring_0052")

    assert "ADD COLUMN task_class" in sql
    assert "ALTER COLUMN project_id DROP NOT NULL" in sql
    assert "DROP DEFAULT" in sql
    assert "UPDATE geo_monitor_schedule" in sql
    assert "task_payload = COALESCE(task_payload, '{}'::jsonb)" in sql
    assert "CREATE UNIQUE INDEX uq_geo_schedule_active_code" in sql
    assert "CREATE UNIQUE INDEX uq_geo_schedule_active_project_name" in sql
    assert "CREATE INDEX ix_geo_schedule_sync_candidates" in sql
    assert "CREATE INDEX ix_geo_schedule_execution_log_finished" in sql
    assert "version_num='geo_monitoring_0052'" in sql


def _unified_schedule_expand_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0052_expand_unified_schedule",
        VERSIONS_DIR / UNIFIED_SCHEDULE_EXPAND_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- geo_monitoring_0051 周期报告版本链（SQLite batch 迁移） ----------


_GEO_REPORT_0050_BASE_COLUMNS = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at DATETIME,
    is_deleted BOOLEAN NOT NULL DEFAULT 0,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    run_id BIGINT,
    report_type VARCHAR(20) NOT NULL DEFAULT 'single_run',
    template_code VARCHAR(64) NOT NULL DEFAULT 'structured',
    period_start DATETIME,
    period_end DATETIME,
    data_scope_snapshot JSON,
    data_completeness VARCHAR(16),
    oss_id VARCHAR(128),
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    format VARCHAR(20) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    relative_storage_path VARCHAR(500),
    file_size BIGINT,
    checksum VARCHAR(128),
    error_message TEXT,
    completed_at DATETIME,
    report_llm_input_snapshot JSON,
    report_llm_input_hash VARCHAR(64),
    report_llm_schema_version VARCHAR(32),
    report_llm_result_json JSON,
    report_llm_model VARCHAR(255),
    report_llm_generated_at DATETIME
"""


def _seed_geo_report_0050_sqlite(engine) -> None:
    """建 0050 基线 geo_report（六列周期唯一约束）+ 一行历史周期报告。

    注意：SQLAlchemy 2.0.51 的 SQLite 唯一约束反射正则不支持 ``UNIQUE`` 与
    ``(`` 之间的换行，约束必须与左括号保持同一行。
    """
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE geo_report (
                    {_GEO_REPORT_0050_BASE_COLUMNS},
                    CONSTRAINT uq_geo_report_period UNIQUE (project_id, report_type, period_start, period_end, format, template_code)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO geo_report (
                    project_id, report_type, template_code, status, format,
                    file_name, period_start, period_end
                ) VALUES (1, 'weekly', 'competitive_periodic_v2', 'completed',
                          'pdf', '历史报告.pdf', '2026-08-10 00:00:00',
                          '2026-08-17 00:00:00')
                """
            )
        )


_GEO_REPORT_REGENERATION_MIGRATION_NAME = (
    "20260825_0051-geo_monitoring_0051_periodic_report_regeneration.py"
)


def _geo_report_regeneration_migration_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0051_periodic_report_regeneration",
        VERSIONS_DIR / _GEO_REPORT_REGENERATION_MIGRATION_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_schedule_expand_minimal_schema(engine, *, schedule_rows, log_rows):
    """构造 0051 后的最小 schema（仅 downgrade 数据守卫查询所需列）。"""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_schedule (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER,
                    name VARCHAR(100) NOT NULL,
                    task_type VARCHAR(64),
                    scope_type VARCHAR(20),
                    trigger_type VARCHAR(20),
                    is_deleted BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_schedule_execution_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_id INTEGER NOT NULL,
                    scope_type VARCHAR(20)
                )
                """
            )
        )
        for row in schedule_rows:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule (
                        project_id, name, task_type, scope_type, trigger_type,
                        is_deleted
                    )
                    VALUES (
                        :project_id, :name, :task_type, :scope_type, :trigger_type, 0
                    )
                    """
                ),
                row,
            )
        for row in log_rows:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_monitor_schedule_execution_log (schedule_id, scope_type)
                    VALUES (:schedule_id, :scope_type)
                    """
                ),
                row,
            )


def _run_unified_schedule_expand_downgrade(engine):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            _unified_schedule_expand_module().downgrade()


_PURE_PROJECT_SCHEDULE = {
    "project_id": 1,
    "name": "每日监测",
    "task_type": "monitor_run",
    "scope_type": "project",
    "trigger_type": "cron",
}


def test_unified_schedule_expand_downgrade_guard_rejects_platform_task():
    """平台调度（task_type != monitor_run）必须受控拒绝，不得静默丢失。"""
    engine = create_engine("sqlite://")
    _seed_schedule_expand_minimal_schema(
        engine,
        schedule_rows=[
            {**_PURE_PROJECT_SCHEDULE, "task_type": "platform_schedule_sync"}
        ],
        log_rows=[],
    )
    with pytest.raises(RuntimeError, match="拒绝"):
        _run_unified_schedule_expand_downgrade(engine)


def test_unified_schedule_expand_downgrade_guard_rejects_global_schedule():
    """全局调度（scope_type != project）必须受控拒绝。"""
    engine = create_engine("sqlite://")
    _seed_schedule_expand_minimal_schema(
        engine,
        schedule_rows=[{**_PURE_PROJECT_SCHEDULE, "scope_type": "global"}],
        log_rows=[],
    )
    with pytest.raises(RuntimeError, match="拒绝"):
        _run_unified_schedule_expand_downgrade(engine)


def test_unified_schedule_expand_downgrade_guard_rejects_interval_schedule():
    """Interval 调度必须受控拒绝。"""
    engine = create_engine("sqlite://")
    _seed_schedule_expand_minimal_schema(
        engine,
        schedule_rows=[{**_PURE_PROJECT_SCHEDULE, "trigger_type": "interval"}],
        log_rows=[],
    )
    with pytest.raises(RuntimeError, match="拒绝"):
        _run_unified_schedule_expand_downgrade(engine)


def test_unified_schedule_expand_downgrade_guard_rejects_global_execution_log():
    """全局平台任务执行历史（日志 scope_type != project）必须受控拒绝。"""
    engine = create_engine("sqlite://")
    _seed_schedule_expand_minimal_schema(
        engine,
        schedule_rows=[dict(_PURE_PROJECT_SCHEDULE)],
        log_rows=[{"schedule_id": 1, "scope_type": "global"}],
    )
    with pytest.raises(RuntimeError, match="拒绝"):
        _run_unified_schedule_expand_downgrade(engine)

# ---------- 统一定时调度表改造 contract：geo_monitoring_0053 ----------

UNIFIED_SCHEDULE_CONTRACT_NAME = (
    "20260826_0053-geo_monitoring_0053_contract_schedule_constraints.py"
)

# 0052 后最终 schema 的约束/索引名称（§6.2/§6.3/§6.5 + 0018 遗留验证项）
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


def _unified_schedule_contract_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0053_contract_schedule_constraints",
        VERSIONS_DIR / UNIFIED_SCHEDULE_CONTRACT_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_0050_schedule_contract_schema(engine):
    """忠实构造 0050 期两张 schedule 表（0004/0018/0039 DDL）与旧格式行。

    DDL 与 verify-sqlite-migration.py 同源：表级无名外键（带 ON DELETE 动作）、
    旧索引（部分唯一 project_name）、旧 CHECK（misfire_policy/status）与
    idempotency UNIQUE。
    """
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_project (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name VARCHAR(200) NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id BIGINT NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_schedule (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
                    deleted_at DATETIME, is_deleted BOOLEAN NOT NULL DEFAULT 0,
                    tenant_id BIGINT, created_by BIGINT, updated_by BIGINT,
                    project_id BIGINT NOT NULL,
                    name VARCHAR(100) NOT NULL,
                    cron_expr VARCHAR(100) NOT NULL,
                    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Shanghai',
                    enabled BOOLEAN NOT NULL DEFAULT 1,
                    next_run_at DATETIME, last_run_at DATETIME,
                    misfire_policy VARCHAR(20) NOT NULL DEFAULT 'fire_once',
                    CONSTRAINT ck_geo_monitor_schedule_misfire_policy
                        CHECK (misfire_policy IN ('fire_once', 'ignore')),
                    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id)
                        ON DELETE CASCADE
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_schedule_execution_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
                    deleted_at DATETIME, is_deleted BOOLEAN NOT NULL DEFAULT 0,
                    tenant_id BIGINT, created_by BIGINT, updated_by BIGINT,
                    schedule_id BIGINT NOT NULL, project_id BIGINT NOT NULL,
                    planned_fire_time DATETIME NOT NULL,
                    actual_fire_time DATETIME NOT NULL,
                    finished_at DATETIME, status VARCHAR(20) NOT NULL DEFAULT 'started',
                    skip_reason VARCHAR(64), run_id BIGINT, blocking_run_id BIGINT,
                    idempotency_key VARCHAR(200) NOT NULL,
                    error_code VARCHAR(64), error_message TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    CONSTRAINT ck_geo_schedule_execution_log_status
                        CHECK (status IN ('started', 'success', 'skipped', 'failed')),
                    CONSTRAINT uq_geo_schedule_execution_log_idempotency_key
                        UNIQUE (idempotency_key),
                    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id)
                        ON DELETE CASCADE,
                    FOREIGN KEY(run_id) REFERENCES geo_monitor_run (id)
                        ON DELETE SET NULL,
                    FOREIGN KEY(schedule_id) REFERENCES geo_monitor_schedule (id)
                        ON DELETE CASCADE
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE UNIQUE INDEX uq_geo_monitor_schedule_project_name
                    ON geo_monitor_schedule (project_id, name) WHERE is_deleted = 0
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX ix_geo_monitor_schedule_project_enabled
                    ON geo_monitor_schedule (project_id, enabled)
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX ix_geo_schedule_execution_log_project_planned
                    ON geo_monitor_schedule_execution_log (project_id, planned_fire_time)
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX ix_geo_schedule_execution_log_schedule_planned
                    ON geo_monitor_schedule_execution_log (schedule_id, planned_fire_time)
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE INDEX ix_geo_schedule_execution_log_status
                    ON geo_monitor_schedule_execution_log (status, created_at)
                """
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_monitor_project (id, name) VALUES (7, 'project-7')"
            )
        )
        conn.execute(
            text("INSERT INTO geo_monitor_run (id, project_id) VALUES (55, 7)")
        )
        conn.execute(
            text(
                "INSERT INTO geo_monitor_schedule "
                "(created_at, updated_at, project_id, name, cron_expr, timezone, "
                "enabled, misfire_policy) "
                "VALUES (datetime('now'), datetime('now'), 7, 'daily', '0 9 * * *', "
                "'Asia/Shanghai', 1, 'fire_once')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO geo_monitor_schedule_execution_log "
                "(created_at, updated_at, schedule_id, project_id, planned_fire_time, "
                "actual_fire_time, status, run_id, idempotency_key) "
                "VALUES (datetime('now'), datetime('now'), 1, 7, "
                "'2026-08-26 00:00:00', '2026-08-26 00:00:05', 'success', 55, "
                "'schedule:1:2026-08-26T00:00:00')"
            )
        )


_ACTIVE_CONTRACT_ENGINE = None


def _run_contract_migration(engine, operation):
    """直接执行迁移模块的 upgrade/downgrade（单迁移隔离，不触版本表）。

    SQLite ``transactional_ddl=False`` 时普通 ``begin_transaction()`` 是
    nullcontext，不会提交；必须用 alembic env.py 同款
    ``begin_transaction(_per_migration=True)``（_ProxyTransaction）才能真正
    提交 batch 重建的表结构与数据（否则 conn.close() 回滚整个迁移）。
    """
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            with context.begin_transaction(_per_migration=True):
                getattr(_unified_schedule_contract_module(), operation)()


@pytest.fixture
def connection(tmp_path):
    """文件版 SQLite：0050 忠实 schema → 0051（Release A 前置）→ AUTOCOMMIT 连接。

    0051 升级走既有 expand 模块，0052 目标状态由 contract 测试各自推进；
    AUTOCOMMIT 避免 batch 重建/探测 INSERT 失败后的残余事务锁死连接。
    """
    global _ACTIVE_CONTRACT_ENGINE
    db_path = tmp_path / "schedule_contract.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    _seed_0050_schedule_contract_schema(engine)
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            # 与 _run_contract_migration 同理：SQLite 需 per-migration 真实事务提交
            with context.begin_transaction(_per_migration=True):
                _unified_schedule_expand_module().upgrade()
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    _ACTIVE_CONTRACT_ENGINE = engine
    yield conn
    conn.close()
    engine.dispose()
    _ACTIVE_CONTRACT_ENGINE = None


def upgrade_to(revision):
    """把共享 contract 引擎升级到给定 revision（0052 / 0053 / 0054）。"""
    if revision == "geo_monitoring_0053":
        _run_contract_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
    elif revision == "geo_monitoring_0054":
        _run_contract_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
        _run_rename_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
    elif revision == "geo_monitoring_0055":
        _run_contract_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
        _run_rename_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
        _run_cleanup_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
    else:
        raise AssertionError(f"不支持的升级目标：{revision}")


def downgrade_to(revision):
    """把共享 contract 引擎从 head（0054）降级到给定 revision（0053 / 0052）。"""
    if revision == "geo_monitoring_0054":
        _run_cleanup_migration(_ACTIVE_CONTRACT_ENGINE, "downgrade")
    elif revision == "geo_monitoring_0053":
        _run_rename_migration(_ACTIVE_CONTRACT_ENGINE, "downgrade")
    else:
        raise AssertionError(f"不支持的降级目标：{revision}")


def index_exists(connection, name):
    return (
        connection.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'index' AND name = :name"
            ),
            {"name": name},
        ).scalar()
        is not None
    )


def table_exists(connection, name):
    return (
        connection.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = :name"
            ),
            {"name": name},
        ).scalar()
        is not None
    )


def columns(connection, table):
    """返回当前表的全部列名（PRAGMA table_info）。"""
    return {
        row[1]
        for row in connection.execute(text(f"PRAGMA table_info({table})"))
    }


def snapshot_all_generic_schedule_columns(connection):
    """按当前物理表名快照 schedule 两表全部行（跨 0053 改名往返必须逐值不变）。

    0052 态表名为 ``geo_monitor_schedule*``，0053 改名后为 ``geo_schedule*``；
    downgrade 回到 ``geo_monitor_schedule*``。按存在性自动选择当前表名，
    逐列序列化比较。
    """

    def _snapshot(table):
        columns = [
            row[1]
            for row in connection.execute(text(f"PRAGMA table_info({table})"))
        ]
        return connection.execute(
            text(f"SELECT {', '.join(columns)} FROM {table} ORDER BY id")
        ).fetchall()

    schedule_table = (
        "geo_schedule"
        if table_exists(connection, "geo_schedule")
        else "geo_monitor_schedule"
    )
    log_table = (
        "geo_schedule_execution_log"
        if table_exists(connection, "geo_schedule_execution_log")
        else "geo_monitor_schedule_execution_log"
    )
    return _snapshot(schedule_table), _snapshot(log_table)


def snapshot_schedule_ids_and_log_links(connection):
    """通用数据快照（跨 0052 升级/降级必须逐值不变）。"""
    schedule_rows = connection.execute(
        text(
            """
            SELECT id, project_id, name, task_class, task_type, scope_type, scope_id,
                   managed_by, trigger_type, task_payload, misfire_policy
            FROM geo_monitor_schedule
            ORDER BY id
            """
        )
    ).fetchall()
    log_rows = connection.execute(
        text(
            """
            SELECT id, schedule_id, project_id, task_class, task_type, trigger_type,
                   scope_type, scope_id, attempt_count, status
            FROM geo_monitor_schedule_execution_log
            ORDER BY id
            """
        )
    ).fetchall()
    return schedule_rows, log_rows


def utc_now():
    return datetime.now(timezone.utc)


# 0052 后合法的最小完整项目 Cron 行（所有 NOT NULL 列齐全）
_CONTRACT_PROBE_SCHEDULE = {
    "project_id": 7,
    "name": "contract-probe",
    "task_class": "business",
    "task_type": "monitor_run",
    "scope_type": "project",
    "scope_id": 7,
    "managed_by": "project",
    "trigger_type": "cron",
    "cron_expr": "0 9 * * *",
    "timezone": "Asia/Shanghai",
    "interval_seconds": None,
    "anchor_at": None,
    "task_payload": "{}",
    "enabled": 1,
    "misfire_policy": "fire_once",
    "code": None,
}


def assert_insert_fails(connection, **overrides):
    row = dict(_CONTRACT_PROBE_SCHEDULE)
    row.update(overrides)
    columns = ", ".join(row)
    placeholders = ", ".join(f":{key}" for key in row)
    with pytest.raises(IntegrityError):
        connection.execute(
            text(
                f"INSERT INTO geo_monitor_schedule ({columns}) "
                f"VALUES ({placeholders})"
            ),
            row,
        )


def test_schedule_contract_rejects_invalid_scope_trigger_and_management(connection):
    """跨字段 CHECK 生效：scope/trigger/managed_by 非法组合全部拒绝（brief Step 1）。"""
    upgrade_to("geo_monitoring_0053")
    assert_insert_fails(connection, scope_type="project", scope_id=None)
    assert_insert_fails(connection, scope_type="global", scope_id=7)
    assert_insert_fails(connection, trigger_type="cron", cron_expr=None, timezone="UTC")
    assert_insert_fails(
        connection,
        trigger_type="interval",
        interval_seconds=0,
        anchor_at=utc_now(),
    )
    assert_insert_fails(connection, managed_by="platform", code=None)
    assert_insert_fails(connection, managed_by="project", task_type="optimization_analysis")


def test_schedule_contract_keeps_release_a_data_and_drops_old_indexes(connection):
    """0052 升级保留全部通用数据；被替代的三个旧索引删除（brief Step 1）。"""
    before = snapshot_schedule_ids_and_log_links(connection)
    upgrade_to("geo_monitoring_0053")
    assert snapshot_schedule_ids_and_log_links(connection) == before
    for name in _RELEASED_OLD_INDEXES:
        assert not index_exists(connection, name), name


def test_schedule_contract_rejects_raw_insert_omitting_classification_columns(connection):
    """平台行隔离回归：0052 后旧格式 INSERT 必须被 NOT NULL 拒绝。

    0051 的临时 server defaults 已删除——监控旧写入路径不得再静默生成分类字段，
    未迁移的调用方会在数据库层得到明确失败而不是污染行。
    """
    upgrade_to("geo_monitoring_0053")
    with pytest.raises(IntegrityError, match="NOT NULL"):
        connection.execute(
            text(
                """
                INSERT INTO geo_monitor_schedule (
                    created_at, updated_at, project_id, name, cron_expr, timezone,
                    enabled, misfire_policy
                )
                VALUES (
                    datetime('now'), datetime('now'), 7, 'old-format-probe',
                    '0 9 * * *', 'Asia/Shanghai', 1, 'fire_once'
                )
                """
            )
        )


def test_schedule_contract_establishes_final_constraints_and_indexes(connection):
    """0052 后最终 schema：新 CHECK 就位、旧监测 CHECK 移除、规范索引齐全、
    兼容 project_id/run_id 外键删除、五分类字段 + task_payload NOT NULL。"""
    upgrade_to("geo_monitoring_0053")
    ddl = {
        row[0]: row[1]
        for row in connection.execute(
            text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
        )
    }
    schedule_ddl = ddl["geo_monitor_schedule"]
    for check in _FINAL_SCHEDULE_CHECKS:
        assert check in schedule_ddl, check
    assert "ck_geo_monitor_schedule_misfire_policy" not in schedule_ddl
    assert "ck_geo_schedule_execution_log_status" in ddl["geo_monitor_schedule_execution_log"]

    for index in _FINAL_GENERIC_INDEXES:
        assert index_exists(connection, index), index

    schedule_fks = connection.execute(
        text("PRAGMA foreign_key_list(geo_monitor_schedule)")
    ).fetchall()
    assert schedule_fks == []
    log_fks = connection.execute(
        text("PRAGMA foreign_key_list(geo_monitor_schedule_execution_log)")
    ).fetchall()
    # 0052 只保留日志侧 schedule_id 外键；project_id/run_id 兼容外键已删除。
    # 该 FK 动作由 0053 SQLite batch 显式 ondelete="CASCADE" 保留，PG 由
    # RENAME CONSTRAINT 的 DDL 确定性保证动作不变。
    assert {row[2] for row in log_fks} == {"geo_monitor_schedule"}

    columns = {
        row[1]: row[3]
        for row in connection.execute(text("PRAGMA table_info(geo_monitor_schedule)"))
    }
    for column in (
        "task_class",
        "task_type",
        "scope_type",
        "managed_by",
        "trigger_type",
        "task_payload",
    ):
        assert columns[column] == 1, column


def test_schedule_contract_downgrade_relaxes_constraints_and_keeps_data(connection):
    """0052 downgrade 只放宽约束/恢复 Release A 旧索引与兼容外键，不删通用数据。

    存在平台历史（global/platform 行）也可退回 0051——0051 已允许平台数据，
    0052 downgrade 不带 0051 那样的数据守卫。
    """
    upgrade_to("geo_monitoring_0053")
    connection.execute(
        text(
            """
            INSERT INTO geo_monitor_schedule (
                created_at, updated_at,
                project_id, name, code, task_class, task_type, scope_type,
                managed_by, trigger_type, interval_seconds, anchor_at,
                task_payload, enabled, misfire_policy
            )
            VALUES (
                :now, :now,
                NULL, 'global-fact-integrity', 'monitoring.fact_integrity_audit',
                'system', 'fact_integrity_audit', 'global', 'platform', 'interval',
                900, :anchor_at, '{}', 1, 'fire_once'
            )
            """
        ),
        {"now": utc_now(), "anchor_at": utc_now()},
    )
    before = snapshot_schedule_ids_and_log_links(connection)
    _run_contract_migration(_ACTIVE_CONTRACT_ENGINE, "downgrade")
    assert snapshot_schedule_ids_and_log_links(connection) == before

    for name in _RELEASED_OLD_INDEXES:
        assert index_exists(connection, name), name
    ddl = {
        row[0]: row[1]
        for row in connection.execute(
            text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
        )
    }
    assert "ck_geo_monitor_schedule_misfire_policy" in ddl["geo_monitor_schedule"]
    assert "ck_geo_schedule_scope" not in ddl["geo_monitor_schedule"]
    # downgrade 恢复三条兼容外键（引用存在性；ON DELETE 动作在 SQLAlchemy
    # sqlite 反射下恒为 None，动作语义由 PG 侧与真实 DDL 保障）
    assert {
        row[2] for row in connection.execute(
            text("PRAGMA foreign_key_list(geo_monitor_schedule)")
        ).fetchall()
    } == {"geo_monitor_project"}
    log_fks = connection.execute(
        text("PRAGMA foreign_key_list(geo_monitor_schedule_execution_log)")
    ).fetchall()
    assert {row[2] for row in log_fks} == {
        "geo_monitor_project",
        "geo_monitor_run",
        "geo_monitor_schedule",
    }

    # 临时 server defaults 恢复：旧格式 INSERT（省略分类字段）再次被允许
    connection.execute(
        text(
            """
            INSERT INTO geo_monitor_schedule (
                created_at, updated_at, project_id, name, cron_expr, timezone,
                enabled, misfire_policy
            )
            VALUES (
                datetime('now'), datetime('now'), 7, 'old-format-restored',
                '0 9 * * *', 'Asia/Shanghai', 1, 'fire_once'
            )
            """
        )
    )


def test_unified_schedule_contract_upgrade_sql_renders_final_constraints_and_drops():
    """离线 SQL 渲染（PostgreSQL）：删除临时默认、NOT NULL、最终 CHECK、
    旧监测 CHECK/兼容外键/旧索引删除，落点 0052。"""
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0052:geo_monitoring_0053")

    assert "UPDATE geo_monitor_schedule" in sql
    assert "ALTER TABLE geo_monitor_schedule ALTER COLUMN task_class DROP DEFAULT" in sql
    assert "ALTER TABLE geo_monitor_schedule ALTER COLUMN task_class SET NOT NULL" in sql
    assert "ALTER TABLE geo_monitor_schedule ALTER COLUMN scope_type DROP DEFAULT" in sql
    assert "ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN task_class DROP DEFAULT" in sql
    for check in _FINAL_SCHEDULE_CHECKS:
        assert f"ADD CONSTRAINT {check}" in sql, check
    assert "DROP CONSTRAINT ck_geo_monitor_schedule_misfire_policy" in sql
    # 兼容外键删除（PostgreSQL 系统命名 <table>_<column>_fkey，确定性渲染）
    assert "DROP CONSTRAINT geo_monitor_schedule_project_id_fkey" in sql
    assert (
        "DROP CONSTRAINT geo_monitor_schedule_execution_log_project_id_fkey" in sql
    )
    assert "DROP CONSTRAINT geo_monitor_schedule_execution_log_run_id_fkey" in sql
    for name in _RELEASED_OLD_INDEXES:
        assert f"DROP INDEX {name}" in sql, name
    assert "version_num='geo_monitoring_0053'" in sql


# ---------- 统一定时调度表改造 rename：geo_monitoring_0054 ----------

UNIFIED_SCHEDULE_RENAME_NAME = (
    "20260826_0054-geo_monitoring_0054_rename_unified_schedule_tables.py"
)


def _unified_schedule_rename_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0054_rename_unified_schedule_tables",
        VERSIONS_DIR / UNIFIED_SCHEDULE_RENAME_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_rename_migration(engine, operation):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            with context.begin_transaction(_per_migration=True):
                getattr(_unified_schedule_rename_module(), operation)()


# 0053 PostgreSQL 显式对象改名语句（与迁移 _rename_schedule_objects_postgresql
# 逐字一致；表改名不会带动约束/序列跟随，离线渲染必须包含这些语句）
_UNIFIED_SCHEDULE_RENAME_SQL_STATEMENTS = (
    "ALTER TABLE geo_schedule RENAME CONSTRAINT "
    "geo_monitor_schedule_pkey TO geo_schedule_pkey",
    "ALTER SEQUENCE geo_monitor_schedule_id_seq RENAME TO geo_schedule_id_seq",
    "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
    "geo_monitor_schedule_execution_log_pkey "
    "TO geo_schedule_execution_log_pkey",
    "ALTER SEQUENCE geo_monitor_schedule_execution_log_id_seq "
    "RENAME TO geo_schedule_execution_log_id_seq",
    "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
    "geo_monitor_schedule_execution_log_schedule_id_fkey "
    "TO geo_schedule_execution_log_schedule_id_fkey",
)


def _insert_platform_schedule_rows(connection):
    """向当前物理表名写入平台行（global/interval 与 project/interval）。

    0053 head 与 0052 态共用同一批通用列；按当前表名（geo_schedule /
    geo_monitor_schedule）写入，供改名往返与降级数据保护断言使用。
    """
    table = (
        "geo_schedule"
        if table_exists(connection, "geo_schedule")
        else "geo_monitor_schedule"
    )
    connection.execute(
        text(
            f"""
            INSERT INTO {table} (
                created_at, updated_at,
                project_id, name, code, task_class, task_type, scope_type,
                scope_id, managed_by, trigger_type, interval_seconds, anchor_at,
                task_payload, enabled, misfire_policy
            )
            VALUES
                (:now, :now, NULL, 'global-interval',
                 'monitoring.global_interval_audit',
                 'system', 'fact_integrity_audit', 'global', NULL, 'platform',
                 'interval', 900, :anchor, '{{}}', 1, 'fire_once'),
                (:now, :now, 42, 'project-interval', NULL,
                 'business', 'monitor_run', 'project', 42, 'project',
                 'interval', 1800, :anchor, '{{}}', 1, 'fire_once')
            """
        ),
        {"now": utc_now(), "anchor": utc_now()},
    )


def test_head_uses_only_final_schedule_table_names(connection):
    """0053 升级后：只存在最终物理表名 geo_schedule*，旧表名消失（brief Step 1）。"""
    upgrade_to("geo_monitoring_0054")
    assert table_exists(connection, "geo_schedule")
    assert table_exists(connection, "geo_schedule_execution_log")
    assert not table_exists(connection, "geo_monitor_schedule")
    assert not table_exists(connection, "geo_monitor_schedule_execution_log")


def test_rename_downgrade_preserves_generic_data(connection):
    """0053 downgrade 只做反向命名回到 Release A 物理表名，通用数据逐值不变。

    显式插入平台行（global/interval 与 project/interval）再降级，验证降级后
    geo_monitor_schedule* 结构下数据全等（brief Step 1）。
    """
    upgrade_to("geo_monitoring_0054")
    _insert_platform_schedule_rows(connection)
    before = snapshot_all_generic_schedule_columns(connection)
    # fixture 0050 种子行 1 条 + 平台行 2 条
    assert len(before[0]) == 3
    downgrade_to("geo_monitoring_0053")
    assert table_exists(connection, "geo_monitor_schedule")
    assert table_exists(connection, "geo_monitor_schedule_execution_log")
    assert snapshot_all_generic_schedule_columns(connection) == before


def test_rename_sqlite_roundtrip_preserves_rows_and_ids(connection):
    """SQLite batch 往返：0053 → 0052 → 0053 双向重建后行与 id 逐值不变。"""
    upgrade_to("geo_monitoring_0054")
    _insert_platform_schedule_rows(connection)
    rows_before = snapshot_all_generic_schedule_columns(connection)
    # fixture 0050 种子行 1 条 + 平台行 2 条
    assert len(rows_before[0]) == 3
    downgrade_to("geo_monitoring_0053")
    assert table_exists(connection, "geo_monitor_schedule")
    assert snapshot_all_generic_schedule_columns(connection) == rows_before
    _run_rename_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")
    assert table_exists(connection, "geo_schedule")
    assert not table_exists(connection, "geo_monitor_schedule")
    assert snapshot_all_generic_schedule_columns(connection) == rows_before


def test_rename_establishes_final_sqlite_object_names(connection):
    """SQLite 最终对象名：schedule FK 约束名、CHECK 与索引名全部为最终名。"""
    upgrade_to("geo_monitoring_0054")
    ddl = {
        row[0]: row[1]
        for row in connection.execute(
            text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
        )
    }
    schedule_ddl = ddl["geo_schedule"]
    log_ddl = ddl["geo_schedule_execution_log"]
    # schedule FK 约束名改到最终名并引用 geo_schedule（旧名约束消失）
    assert "fk_geo_schedule_execution_log_schedule_id_geo_schedule" in log_ddl
    assert "REFERENCES geo_schedule (id)" in log_ddl
    assert "fk_geo_monitor_schedule_execution_log_schedule_id_geo_monitor_schedule" not in log_ddl
    # CHECK 与索引保持最终名
    for check in _FINAL_SCHEDULE_CHECKS:
        assert check in schedule_ddl, check
    assert "ck_geo_schedule_execution_log_status" in log_ddl
    for index in _FINAL_GENERIC_INDEXES:
        assert index_exists(connection, index), index
    # 外键引用关系：schedule 无外键，log 只剩 schedule_id -> geo_schedule
    assert (
        connection.execute(text("PRAGMA foreign_key_list(geo_schedule)")).fetchall()
        == []
    )
    log_fks = connection.execute(
        text("PRAGMA foreign_key_list(geo_schedule_execution_log)")
    ).fetchall()
    assert {row[2] for row in log_fks} == {"geo_schedule"}


def test_unified_schedule_rename_upgrade_sql_renders_table_renames():
    """离线 SQL 渲染（PostgreSQL）：0053 渲染两次表改名 + 五个对象显式改名。

    表改名不会带动约束/序列跟随，显式 ALTER SEQUENCE / RENAME CONSTRAINT
    必须出现在渲染输出中（brief Step 3 PostgreSQL 原写法）。
    """
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0053:geo_monitoring_0054")

    assert "ALTER TABLE geo_monitor_schedule RENAME TO geo_schedule" in sql
    assert (
        "ALTER TABLE geo_monitor_schedule_execution_log "
        "RENAME TO geo_schedule_execution_log"
    ) in sql
    for statement in _UNIFIED_SCHEDULE_RENAME_SQL_STATEMENTS:
        assert statement in sql, statement
    assert "version_num='geo_monitoring_0054'" in sql
    # 只负责命名：不得出现数据回填/列变更/删表
    assert "UPDATE geo_monitor_schedule" not in sql
    assert "ADD COLUMN" not in sql
    assert "DROP TABLE" not in sql


def test_unified_schedule_rename_downgrade_sql_restores_old_names():
    """离线 SQL 渲染（PostgreSQL）：0053 downgrade 反向改名回 Release A 对象名。"""
    sql = _run_alembic_sql("downgrade", "geo_monitoring_0054:geo_monitoring_0053")

    assert (
        "ALTER TABLE geo_schedule_execution_log "
        "RENAME TO geo_monitor_schedule_execution_log"
    ) in sql
    assert "ALTER TABLE geo_schedule RENAME TO geo_monitor_schedule" in sql
    for statement in (
        "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
        "geo_schedule_execution_log_schedule_id_fkey "
        "TO geo_monitor_schedule_execution_log_schedule_id_fkey",
        "ALTER SEQUENCE geo_schedule_execution_log_id_seq "
        "RENAME TO geo_monitor_schedule_execution_log_id_seq",
        "ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT "
        "geo_schedule_execution_log_pkey TO geo_monitor_schedule_execution_log_pkey",
        "ALTER SEQUENCE geo_schedule_id_seq RENAME TO geo_monitor_schedule_id_seq",
        "ALTER TABLE geo_schedule RENAME CONSTRAINT "
        "geo_schedule_pkey TO geo_monitor_schedule_pkey",
    ):
        assert statement in sql, statement
    assert "version_num='geo_monitoring_0053'" in sql


def test_init_sql_schedule_section_matches_cleanup_head():
    """空库 SQL 已同步 0054 head：0053 段渲染两次表改名 + 五个对象显式改名，
    0054 段渲染兼容列删除，落点 version_num=0054；0054 段之后（删除语句自身
    除外）不再出现旧表名或兼容列名。"""
    sql = (BACKEND_DIR.parent / "scripts" / "init_geo_monitoring.sql").read_text(
        encoding="utf-8"
    )
    assert "ALTER TABLE geo_monitor_schedule RENAME TO geo_schedule" in sql
    assert (
        "ALTER TABLE geo_monitor_schedule_execution_log "
        "RENAME TO geo_schedule_execution_log"
    ) in sql
    for statement in _UNIFIED_SCHEDULE_RENAME_SQL_STATEMENTS:
        assert statement in sql, statement
    assert "version_num='geo_monitoring_0055'" in sql
    tail = sql.split(
        "Running upgrade geo_monitoring_0054 -> geo_monitoring_0055", maxsplit=1
    )[1]
    assert "version_num='geo_monitoring_0055'" in tail
    for statement in (
        "ALTER TABLE geo_schedule DROP COLUMN project_id",
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN project_id",
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN run_id",
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN blocking_run_id",
    ):
        assert statement in tail, statement
    cleaned = tail
    for statement in _UNIFIED_SCHEDULE_RENAME_SQL_STATEMENTS:
        cleaned = cleaned.replace(statement, "")
    cleaned = cleaned.replace(
        "ALTER TABLE geo_schedule DROP COLUMN project_id", ""
    ).replace(
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN project_id", ""
    ).replace(
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN run_id", ""
    ).replace(
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN blocking_run_id", ""
    ).replace(
        "UPDATE alembic_version SET version_num='geo_monitoring_0055' "
        "WHERE alembic_version.version_num = 'geo_monitoring_0054'",
        "",
    )
    assert "geo_monitor_schedule" not in cleaned
    assert "project_id" not in cleaned
    assert "run_id" not in cleaned


# ---------- 统一定时调度表改造 cleanup：geo_monitoring_0055 ----------

UNIFIED_SCHEDULE_CLEANUP_NAME = (
    "20260826_0055-geo_monitoring_0055_drop_legacy_schedule_columns.py"
)


def _unified_schedule_cleanup_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0055_drop_legacy_schedule_columns",
        VERSIONS_DIR / UNIFIED_SCHEDULE_CLEANUP_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_cleanup_migration(engine, operation):
    """直接执行 0054 迁移模块的 upgrade/downgrade（单迁移隔离，不触版本表）。

    SQLite 需与 0052/0053 同款 ``begin_transaction(_per_migration=True)``
    （_ProxyTransaction）才能真正提交 batch 重建的表结构与数据。
    """
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            with context.begin_transaction(_per_migration=True):
                getattr(_unified_schedule_cleanup_module(), operation)()


def read_runtime_schedule_sources() -> str:
    """拼接 backend/app 全部运行时代码（排除测试与迁移），供旧符号/旧列残留断言。"""
    parts = []
    for path in sorted((BACKEND_DIR / "app").rglob("*.py")):
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def test_schedule_cleanup_removes_legacy_columns_but_preserves_api_fields(
    connection, client, session_factory
):
    """0054 删除兼容列后：数据库不再有监测专用列；API 仍通过通用列映射 project_id/run_id。

    client 侧数据库按模型元数据建表（无兼容列），API 输出只能来自通用列映射；
    connection 侧文件库升级到 0054 后验证兼容列物理删除（brief Step 1）。
    """
    upgrade_to("geo_monitoring_0055")
    assert "project_id" not in columns(connection, "geo_schedule")
    assert {"project_id", "run_id", "blocking_run_id"}.isdisjoint(
        columns(connection, "geo_schedule_execution_log")
    )

    from datetime import datetime, timezone

    from app.geo_monitoring.models import MonitorProject
    from app.models.schedule import GeoScheduleExecutionLog

    with session_factory() as db:
        project = MonitorProject(project_name="cleanup-api", status="active")
        db.add(project)
        db.commit()
        project_id = project.id

    created = client.post(
        f"/api/geo-monitoring/projects/{project_id}/schedules",
        json={
            "name": "cleanup-daily",
            "cron_expr": "0 9 * * *",
            "timezone": "Asia/Shanghai",
        },
    ).json()
    assert created["code"] == 0
    project_schedule_id = created["data"]["id"]

    # 多态主体引用不要求指向真实 run（测试库未启用外键强制；API 映射只从
    # subject 字段转换，见 schedule_service.project_execution_log_out）。
    monitor_run_id = 424242
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        db.add(
            GeoScheduleExecutionLog(
                schedule_id=project_schedule_id,
                planned_fire_time=now,
                actual_fire_time=now,
                status="success",
                idempotency_key="cleanup-api-log",
                task_class="business",
                task_type="monitor_run",
                trigger_type="cron",
                scope_type="project",
                scope_id=project_id,
                subject_type="monitor_run",
                subject_id=str(monitor_run_id),
                attempt_count=1,
            )
        )
        db.commit()

    detail = client.get(
        f"/api/geo-monitoring/schedules/{project_schedule_id}"
    ).json()["data"]
    assert detail["project_id"] == project_id
    logs = client.get(
        f"/api/geo-monitoring/projects/{project_id}/schedule-execution-logs"
    ).json()["data"]["items"]
    assert logs[0]["run_id"] == monitor_run_id


def test_schedule_cleanup_no_runtime_code_reads_legacy_columns_or_missed_time_helper():
    """运行时代码不再读取兼容列、missed-time 辅助函数或旧兼容视图（brief Step 1）。"""
    source = read_runtime_schedule_sources()
    assert "resolve_missed_fire_time" not in source
    assert "align_planned_fire_time" not in source
    assert "LegacyCompatibleScheduleView" not in source


def test_schedule_cleanup_downgrade_restores_legacy_columns_and_backfills(connection):
    """0054 downgrade 重建可空兼容列并确定性回填；全局与其他 subject 保持 NULL。

    0050 种子行经 0051~0053 已是通用列形态：schedule scope_type=project/scope_id=7，
    log subject_type=monitor_run/subject_id='55'。补一条平台日志（global/subject 空）
    验证非项目数据不产生伪造 project_id/run_id（brief Step 3 downgrade 语义）。
    """
    upgrade_to("geo_monitoring_0055")
    connection.execute(
        text(
            """
            INSERT INTO geo_schedule_execution_log (
                created_at, updated_at, schedule_id, planned_fire_time,
                actual_fire_time, status, idempotency_key,
                task_class, task_type, trigger_type, scope_type, scope_id,
                subject_type, subject_id, attempt_count
            )
            VALUES (
                :now, :now, 1, :now, :now, 'skipped', 'cleanup-platform-log',
                'system', 'fact_integrity_audit', 'interval', 'global', NULL,
                NULL, NULL, 1
            )
            """
        ),
        {"now": utc_now()},
    )
    downgrade_to("geo_monitoring_0054")
    assert "project_id" in columns(connection, "geo_schedule")
    assert {"project_id", "run_id", "blocking_run_id"} <= columns(
        connection, "geo_schedule_execution_log"
    )
    schedule_row = connection.execute(
        text("SELECT project_id, scope_id, scope_type FROM geo_schedule WHERE id = 1")
    ).one()
    assert schedule_row.project_id == 7
    assert schedule_row.scope_id == 7
    log_row = connection.execute(
        text(
            "SELECT project_id, run_id, blocking_run_id, subject_type, subject_id "
            "FROM geo_schedule_execution_log WHERE id = 1"
        )
    ).one()
    assert log_row.project_id == 7
    assert log_row.run_id == 55
    assert log_row.blocking_run_id is None
    assert log_row.subject_id == "55"
    platform_log = connection.execute(
        text(
            "SELECT project_id, run_id, blocking_run_id "
            "FROM geo_schedule_execution_log "
            "WHERE idempotency_key = 'cleanup-platform-log'"
        )
    ).one()
    assert platform_log.project_id is None
    assert platform_log.run_id is None
    assert platform_log.blocking_run_id is None


def test_schedule_cleanup_upgrade_rejects_stale_project_id(connection):
    """0054 升级守卫：旧 project_id 与 scope_id 不一致必须受控拒绝。"""
    upgrade_to("geo_monitoring_0054")
    connection.execute(
        text(
            """
            INSERT INTO geo_schedule (
                created_at, updated_at, project_id, name, code, task_class, task_type,
                scope_type, scope_id, managed_by, trigger_type, cron_expr, timezone,
                task_payload, enabled, misfire_policy
            )
            VALUES (
                :now, :now, 999, 'stale-project-id', NULL, 'business', 'monitor_run',
                'project', 7, 'project', 'cron', '0 9 * * *', 'Asia/Shanghai',
                '{}', 1, 'fire_once'
            )
            """
        ),
        {"now": utc_now()},
    )
    with pytest.raises(RuntimeError):
        _run_cleanup_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")


def test_schedule_cleanup_upgrade_rejects_unmapped_run_id(connection):
    """0054 升级守卫：非空 run_id/blocking_run_id 未映射到 subject_* 必须拒绝。"""
    upgrade_to("geo_monitoring_0054")
    connection.execute(
        text(
            """
            INSERT INTO geo_schedule_execution_log (
                created_at, updated_at, schedule_id, project_id, planned_fire_time,
                actual_fire_time, status, run_id, blocking_run_id, idempotency_key,
                task_class, task_type, trigger_type, scope_type, scope_id,
                subject_type, subject_id, blocking_subject_type, blocking_subject_id,
                attempt_count
            )
            VALUES (
                :now, :now, 1, 7, :now, :now, 'started', 99, 100,
                'cleanup-unmapped-run', 'business', 'monitor_run', 'cron',
                'project', 7, NULL, NULL, NULL, NULL, 1
            )
            """
        ),
        {"now": utc_now()},
    )
    with pytest.raises(RuntimeError):
        _run_cleanup_migration(_ACTIVE_CONTRACT_ENGINE, "upgrade")


def test_schedule_cleanup_upgrade_sql_renders_column_drops():
    """离线 SQL 渲染（PostgreSQL）：0054 渲染三组兼容列删除，不含数据校验/回填。"""
    sql = _run_alembic_sql("upgrade", "geo_monitoring_0054:geo_monitoring_0055")

    assert "ALTER TABLE geo_schedule DROP COLUMN project_id" in sql
    assert (
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN project_id" in sql
    )
    assert "ALTER TABLE geo_schedule_execution_log DROP COLUMN run_id" in sql
    assert (
        "ALTER TABLE geo_schedule_execution_log DROP COLUMN blocking_run_id" in sql
    )
    assert "version_num='geo_monitoring_0055'" in sql
    # 只删列：升级方向不得出现数据回填/改名/删表
    assert "UPDATE geo_schedule" not in sql
    assert "RENAME TO" not in sql
    assert "DROP TABLE" not in sql


def test_schedule_cleanup_downgrade_sql_restores_columns_and_backfills():
    """离线 SQL 渲染（PostgreSQL）：0054 downgrade 重建可空兼容列并确定性回填。"""
    sql = _run_alembic_sql("downgrade", "geo_monitoring_0055:geo_monitoring_0054")

    assert "ALTER TABLE geo_schedule ADD COLUMN project_id BIGINT" in sql
    assert (
        "ALTER TABLE geo_schedule_execution_log ADD COLUMN project_id BIGINT" in sql
    )
    assert "ALTER TABLE geo_schedule_execution_log ADD COLUMN run_id BIGINT" in sql
    assert (
        "ALTER TABLE geo_schedule_execution_log "
        "ADD COLUMN blocking_run_id BIGINT" in sql
    )
    assert "UPDATE geo_schedule" in sql
    assert "UPDATE geo_schedule_execution_log" in sql
    assert "version_num='geo_monitoring_0054'" in sql
def _run_geo_report_0051(engine, mode: str) -> None:
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            getattr(_geo_report_regeneration_migration_module(), mode)()


def test_geo_report_0051_sqlite_upgrade_and_downgrade_schema():
    """0050 → 0051 的 SQLite batch 迁移：列/唯一键/外键/检查约束齐全，数据保留。"""
    engine = create_engine("sqlite://")
    _seed_geo_report_0050_sqlite(engine)

    _run_geo_report_0051(engine, "upgrade")

    inspector = inspect(engine)
    columns = {
        column["name"]
        for column in inspector.get_columns("geo_report")
    }
    assert {"generation_no", "supersedes_report_id"} <= columns
    # 历史行回填为第 1 代（server_default 生效），数据保留
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT generation_no, file_name FROM geo_report WHERE id = 1")
        ).one()
        assert row.generation_no == 1
        assert row.file_name == "历史报告.pdf"
    # 唯一约束已含 generation_no：同逻辑周期不同版本可并存、同版本被拒
    unique_by_name = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints("geo_report")
    }
    assert unique_by_name["uq_geo_report_period"] == [
        "project_id",
        "report_type",
        "period_start",
        "period_end",
        "format",
        "template_code",
        "generation_no",
    ]
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO geo_report (
                    project_id, report_type, template_code, status, format,
                    file_name, period_start, period_end, generation_no
                ) VALUES (1, 'weekly', 'competitive_periodic_v2', 'pending',
                          'pdf', '第2版.pdf', '2026-08-10 00:00:00',
                          '2026-08-17 00:00:00', 2)
                """
            )
        )
    # 同六元组 + 同 generation_no → 唯一键拒绝
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_report (
                        project_id, report_type, template_code, status, format,
                        file_name, period_start, period_end, generation_no
                    ) VALUES (1, 'weekly', 'competitive_periodic_v2', 'pending',
                              'pdf', '重复版.pdf', '2026-08-10 00:00:00',
                              '2026-08-17 00:00:00', 2)
                    """
                )
            )
    # generation_no < 1 违反检查约束
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO geo_report (
                        project_id, report_type, template_code, status, format,
                        file_name, period_start, period_end, generation_no
                    ) VALUES (2, 'weekly', 'competitive_periodic_v2', 'pending',
                              'pdf', '非法版.pdf', '2026-08-10 00:00:00',
                              '2026-08-17 00:00:00', 0)
                    """
                )
            )
    # 外键与索引存在
    fk_names = {
        constraint["name"]
        for constraint in inspector.get_foreign_keys("geo_report")
    }
    assert "fk_geo_report_supersedes_report" in fk_names
    assert {
        "ix_geo_report_supersedes"
    } <= {
        index["name"] for index in inspector.get_indexes("geo_report")
    }

    # downgrade 前置：清理多版本验证行，恢复单一版本（六列唯一约束不允许
    # 同六元组多版本共存——生产升级后不回滚数据库，此处仅验证结构逆转）
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM geo_report WHERE file_name = '第2版.pdf'")
        )

    # downgrade：完整逆转，恢复六列唯一约束，数据保留
    _run_geo_report_0051(engine, "downgrade")
    inspector = inspect(engine)
    columns_after = {
        column["name"] for column in inspector.get_columns("geo_report")
    }
    assert "generation_no" not in columns_after
    assert "supersedes_report_id" not in columns_after
    unique_after = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints("geo_report")
    }
    assert unique_after["uq_geo_report_period"] == [
        "project_id",
        "report_type",
        "period_start",
        "period_end",
        "format",
        "template_code",
    ]
    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT COUNT(*) FROM geo_report")
        ).scalar_one()
        assert count >= 1  # 历史行数据保留


PROJECT_SORT_ORDER_NAME = "20260912_0060_geo_monitoring_project_sort_order.py"


def _project_sort_order_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0060_project_sort_order",
        VERSIONS_DIR / PROJECT_SORT_ORDER_NAME,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_project_sort_order(engine, direction: str) -> None:
    # 必须用 begin()：batch_alter_table 的 SQLite 重建路径在 connect() 未提交时会被回滚
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            getattr(_project_sort_order_module(), direction)()


def _seed_projects_for_sort_order(engine, project_ids: list[int]) -> None:
    """构造加列前的最小 schema：不含 sort_order。"""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE geo_monitor_project (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_name VARCHAR(100) NOT NULL,
                    is_deleted BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
        )
        for project_id in project_ids:
            conn.execute(
                text(
                    "INSERT INTO geo_monitor_project (id, project_name) "
                    "VALUES (:pid, :name)"
                ),
                {"pid": project_id, "name": f"项目{project_id}"},
            )


def test_project_sort_order_upgrade_backfills_newest_project_first():
    """回填后升序展示结果必须等于改动前的 ORDER BY id DESC，且列满足 NOT NULL。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])

    _run_project_sort_order(engine, "upgrade")

    columns = {
        column["name"]: column for column in inspect(engine).get_columns("geo_monitor_project")
    }
    assert columns["sort_order"]["nullable"] is False
    with engine.connect() as conn:
        # 先断言列默认值：新增但与业务无关的行应落到 0
        conn.execute(
            text(
                "INSERT INTO geo_monitor_project (id, project_name) "
                "VALUES (99, '回填后新增')"
            )
        )
        defaulted = conn.execute(
            text("SELECT sort_order FROM geo_monitor_project WHERE id = 99")
        ).scalar_one()
        assert defaulted == 0
        ordered = conn.execute(
            text(
                "SELECT id FROM geo_monitor_project "
                "WHERE id <> 99 ORDER BY sort_order ASC, id DESC"
            )
        ).scalars().all()
        assigned = dict(
            conn.execute(
                text(
                    "SELECT id, sort_order FROM geo_monitor_project WHERE id <> 99"
                )
            ).all()
        )
    assert ordered == [20, 11, 3]
    # 最新项目序号最小、排最前；步长 10 预留插入空隙
    assert assigned == {20: 10, 11: 20, 3: 30}


def test_project_sort_order_upgrade_skips_backfill_when_column_exists():
    """列已存在（测试库按新 ORM 建表或重复执行）时不得重写既有排序。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])
    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE geo_monitor_project "
                "ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"
            )
        )
        conn.execute(
            text("UPDATE geo_monitor_project SET sort_order = 99 WHERE id = 3")
        )

    _run_project_sort_order(engine, "upgrade")

    with engine.connect() as conn:
        assigned = dict(
            conn.execute(
                text("SELECT id, sort_order FROM geo_monitor_project")
            ).all()
        )
    assert assigned == {3: 99, 11: 0, 20: 0}


def test_project_sort_order_downgrade_drops_column_only():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11])
    _run_project_sort_order(engine, "upgrade")

    _run_project_sort_order(engine, "downgrade")

    inspector = inspect(engine)
    assert "sort_order" not in {
        column["name"] for column in inspector.get_columns("geo_monitor_project")
    }
    with engine.connect() as conn:
        remaining = conn.execute(
            text("SELECT id FROM geo_monitor_project ORDER BY id")
        ).scalars().all()
    assert remaining == [3, 11]


PROJECT_SORT_ORDER_RENUMBER_NAME = (
    "20260914_0061_geo_monitoring_project_sort_order_renumber.py"
)


def _project_sort_order_renumber_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0061_project_sort_order_renumber",
        VERSIONS_DIR / PROJECT_SORT_ORDER_RENUMBER_NAME,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_project_sort_order_renumber(engine, direction: str) -> None:
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            getattr(_project_sort_order_renumber_module(), direction)()


def _apply_project_sort_order_column(engine, values: dict[int, int]) -> None:
    """构造「0060 已执行」的状态：列已存在，序号为按 id DESC 编号的 10/20/30…"""
    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE geo_monitor_project "
                "ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"
            )
        )
        for project_id, sort_order in values.items():
            conn.execute(
                text(
                    "UPDATE geo_monitor_project SET sort_order = :sort_order "
                    "WHERE id = :pid"
                ),
                {"sort_order": sort_order, "pid": project_id},
            )


def _project_display_order(engine, *, scheme: str) -> list[int]:
    """展示顺序：``desc`` 为改造后的降序方案，``asc`` 为改造前 0060 的升序方案。"""
    order_by = {
        "desc": "sort_order DESC, id DESC",
        "asc": "sort_order ASC, id DESC",
    }[scheme]
    with engine.connect() as conn:
        return list(
            conn.execute(
                text(f"SELECT id FROM geo_monitor_project ORDER BY {order_by}")
            ).scalars().all()
        )


def _project_sort_order_values(engine) -> dict[int, int]:
    with engine.connect() as conn:
        return dict(
            conn.execute(
                text("SELECT id, sort_order FROM geo_monitor_project")
            ).all()
        )


def test_project_sort_order_renumber_is_one_based_and_keeps_display_order():
    """0061 重编号：最小值为 1，且降序展示等于重编号前的升序展示顺序。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])
    _apply_project_sort_order_column(engine, {20: 10, 11: 20, 3: 30})
    before = _project_display_order(engine, scheme="asc")
    assert before == [20, 11, 3]  # 0060 后：最新项目在最前

    _run_project_sort_order_renumber(engine, "upgrade")

    assert _project_display_order(engine, scheme="desc") == before
    assigned = _project_sort_order_values(engine)
    assert assigned == {20: 3, 11: 2, 3: 1}
    assert min(assigned.values()) == 1


def test_project_sort_order_renumber_gives_newest_project_largest_number():
    """降序下最大值即最前，因此最新项目必须拿到最大序号。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])
    _apply_project_sort_order_column(engine, {20: 10, 11: 20, 3: 30})

    _run_project_sort_order_renumber(engine, "upgrade")

    assigned = _project_sort_order_values(engine)
    assert assigned[20] == max(assigned.values()) == 3


def test_project_sort_order_renumber_preserves_manual_order():
    """用户手动调整过的展示顺序必须保留，不能退化为按 id 重排。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])
    _apply_project_sort_order_column(engine, {3: 5, 11: 99, 20: 50})
    before = _project_display_order(engine, scheme="asc")
    assert before == [3, 20, 11]  # 非 id 顺序：项目 3 被手动置顶

    _run_project_sort_order_renumber(engine, "upgrade")

    assert _project_display_order(engine, scheme="desc") == before == [3, 20, 11]
    # 展示最前的项目拿到最大序号
    assert _project_sort_order_values(engine) == {11: 1, 20: 2, 3: 3}


def test_project_sort_order_renumber_is_one_shot_and_rerun_inverts_order():
    """一次性数据迁移：重跑会把展示顺序整体反转，因此每个库只应执行一次。

    重编号依赖「当前序号仍是升序语义」，而该前提无法从数据自身判定，故重编号是
    对合变换而非幂等变换。此用例把这一限制固化为已知行为，避免被误当作可重跑。
    """
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])
    _apply_project_sort_order_column(engine, {20: 10, 11: 20, 3: 30})

    _run_project_sort_order_renumber(engine, "upgrade")
    first_pass_order = _project_display_order(engine, scheme="desc")
    first_pass_values = _project_sort_order_values(engine)
    assert first_pass_order == [20, 11, 3]
    assert first_pass_values == {20: 3, 11: 2, 3: 1}

    _run_project_sort_order_renumber(engine, "upgrade")

    assert _project_sort_order_values(engine) == {20: 1, 11: 2, 3: 3}
    assert _project_display_order(engine, scheme="desc") == list(
        reversed(first_pass_order)
    )


def test_project_sort_order_renumber_downgrade_restores_0060_numbering():
    """downgrade 落回 0060 的编号口径（按 id 倒序 10/20/30…），迁移链可逆。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [3, 11, 20])
    _apply_project_sort_order_column(engine, {20: 10, 11: 20, 3: 30})
    _run_project_sort_order_renumber(engine, "upgrade")

    _run_project_sort_order_renumber(engine, "downgrade")

    assert _project_sort_order_values(engine) == {20: 10, 11: 20, 3: 30}
    assert _project_display_order(engine, scheme="asc") == [20, 11, 3]


def test_project_sort_order_renumber_handles_empty_table():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [])
    _apply_project_sort_order_column(engine, {})

    _run_project_sort_order_renumber(engine, "upgrade")

    assert _project_sort_order_values(engine) == {}


def test_project_sort_order_renumber_handles_single_project():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_projects_for_sort_order(engine, [42])
    _apply_project_sort_order_column(engine, {42: 10})

    _run_project_sort_order_renumber(engine, "upgrade")

    assert _project_sort_order_values(engine) == {42: 1}


# ---------- 周期报告跨格式逻辑版本键与 html：geo_monitoring_0064 ----------

PERIODIC_HTML_NAME = "20260917_0064_geo_monitoring_periodic_html.py"

_GEO_REPORT_0062_COLUMNS = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id BIGINT NOT NULL,
    run_id BIGINT,
    report_type VARCHAR(20) NOT NULL DEFAULT 'single_run',
    template_code VARCHAR(64) NOT NULL DEFAULT 'structured',
    period_start DATETIME,
    period_end DATETIME,
    generation_no INTEGER NOT NULL DEFAULT 1,
    supersedes_report_id BIGINT,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    format VARCHAR(20) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    relative_storage_path VARCHAR(500)
"""

_LEGACY_PERIOD_UNIQUE_SQL = (
    "(project_id, report_type, period_start, period_end, format, "
    "template_code, generation_no)"
)


def _seed_geo_report_0062_sqlite(engine) -> None:
    """建 0062 基线 geo_report（含 format 的七列唯一约束）与一行历史 PDF 周报。

    注意：SQLAlchemy 2.0.51 的 SQLite 约束反射正则不支持 ``UNIQUE`` 与 ``(``
    之间的换行，约束必须与左括号保持同一行。
    """
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE geo_report (
                    {_GEO_REPORT_0062_COLUMNS},
                    CONSTRAINT uq_geo_report_period UNIQUE {_LEGACY_PERIOD_UNIQUE_SQL},
                    CONSTRAINT ck_geo_report_type_combo CHECK (((report_type = 'single_run' AND run_id IS NOT NULL AND period_start IS NULL AND period_end IS NULL) OR (report_type IN ('weekly','monthly','quarterly','yearly') AND run_id IS NULL AND period_start IS NOT NULL AND period_end IS NOT NULL AND format = 'pdf'))),
                    CONSTRAINT ck_geo_report_format CHECK (format IN ('md', 'html', 'pdf'))
                )
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO geo_report (
                    project_id, report_type, template_code, status, format,
                    file_name, period_start, period_end, generation_no
                ) VALUES (1, 'weekly', 'competitive_periodic_v2', 'completed',
                          'pdf', '历史周报.pdf', '2026-08-10 00:00:00',
                          '2026-08-17 00:00:00', 1)
                """
            )
        )


def _periodic_html_migration_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0064_periodic_html",
        VERSIONS_DIR / PERIODIC_HTML_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_periodic_html_migration(engine, operation: str) -> None:
    """执行 0064 的 upgrade/downgrade；SQLite 需 per-migration 真实事务提交。"""
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            with context.begin_transaction(_per_migration=True):
                getattr(_periodic_html_migration_module(), operation)()


def _insert_geo_report_row(
    engine,
    *,
    period_start: str,
    period_end: str,
    fmt: str,
    generation_no: int,
    file_name: str,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO geo_report (
                    project_id, report_type, template_code, status, format,
                    file_name, period_start, period_end, generation_no
                ) VALUES (1, 'weekly', 'competitive_periodic_v2', 'pending',
                          :fmt, :file_name, :period_start, :period_end, :generation_no)
                """
            ),
            {
                "fmt": fmt,
                "file_name": file_name,
                "period_start": period_start,
                "period_end": period_end,
                "generation_no": generation_no,
            },
        )


def _assert_insert_rejected(engine, *, expect: str, **row) -> None:
    with pytest.raises(Exception, match=expect):
        _insert_geo_report_row(engine, **row)


def test_periodic_html_migration_sqlite_upgrade_schema_and_data():
    """0064 SQLite upgrade：跨格式逻辑版本键 + 周期 html 合法，历史行原样保留。"""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_geo_report_0062_sqlite(engine)

    _run_periodic_html_migration(engine, "upgrade")

    inspector = inspect(engine)
    unique_by_name = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints("geo_report")
    }
    assert unique_by_name["uq_geo_report_period"] == [
        "project_id",
        "report_type",
        "period_start",
        "period_end",
        "template_code",
        "generation_no",
    ]

    # 历史 PDF 周报行不被改写
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT format, file_name, generation_no, status FROM geo_report "
                "WHERE id = 1"
            )
        ).one()
    assert tuple(row) == ("pdf", "历史周报.pdf", 1, "completed")

    # 新周期：html 周期报告合法
    _insert_geo_report_row(
        engine,
        period_start="2026-09-14 00:00:00",
        period_end="2026-09-21 00:00:00",
        fmt="html",
        generation_no=1,
        file_name="新周报.html",
    )
    # 同一逻辑周期：不同 format 不能复用同一 generation_no
    _assert_insert_rejected(
        engine,
        expect="UNIQUE",
        period_start="2026-08-10 00:00:00",
        period_end="2026-08-17 00:00:00",
        fmt="html",
        generation_no=1,
        file_name="历史周报(html).html",
    )
    # 跨格式版本序号连续：同一逻辑周期 generation_no=2 / html 合法
    _insert_geo_report_row(
        engine,
        period_start="2026-08-10 00:00:00",
        period_end="2026-08-17 00:00:00",
        fmt="html",
        generation_no=2,
        file_name="历史周报(2).html",
    )
    # md 仍不是合法周期格式
    _assert_insert_rejected(
        engine,
        expect="CHECK constraint failed: ck_geo_report_type_combo",
        period_start="2026-09-21 00:00:00",
        period_end="2026-09-28 00:00:00",
        fmt="md",
        generation_no=1,
        file_name="非法周报.md",
    )


def test_periodic_html_migration_sqlite_downgrade_restores_legacy_constraints():
    """0064 SQLite downgrade：恢复含 format 的七列唯一键与「周期仅 pdf」检查。

    含 html 周期报告的数据无法通过重建，需先按业务处理这些行（生产回滚默认
    不 downgrade 数据库）。
    """
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _seed_geo_report_0062_sqlite(engine)
    _run_periodic_html_migration(engine, "upgrade")
    _insert_geo_report_row(
        engine,
        period_start="2026-08-10 00:00:00",
        period_end="2026-08-17 00:00:00",
        fmt="html",
        generation_no=2,
        file_name="历史周报(2).html",
    )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM geo_report WHERE format = 'html'"))

    _run_periodic_html_migration(engine, "downgrade")

    inspector = inspect(engine)
    unique_by_name = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints("geo_report")
    }
    assert unique_by_name["uq_geo_report_period"] == [
        "project_id",
        "report_type",
        "period_start",
        "period_end",
        "format",
        "template_code",
        "generation_no",
    ]
    with engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM geo_report")).scalar_one()
    assert count == 1  # 历史 PDF 行保留
    # 恢复后 html 周期报告重新被拒（周期仅 pdf）
    _assert_insert_rejected(
        engine,
        expect="CHECK constraint failed: ck_geo_report_type_combo",
        period_start="2026-09-14 00:00:00",
        period_end="2026-09-21 00:00:00",
        fmt="html",
        generation_no=1,
        file_name="回滚后周报.html",
    )


# ---------- geo_monitoring_0067 周报运营复盘输入表 ----------

WEEKLY_OPERATIONS_NAME = (
    "20261103_0070-geo_monitoring_0067_weekly_report_inputs.py"
)


def _weekly_operations_migration_module():
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_0067_weekly_report_inputs",
        VERSIONS_DIR / WEEKLY_OPERATIONS_NAME,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_weekly_operations_migration(engine, operation: str) -> None:
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            with context.begin_transaction(_per_migration=True):
                getattr(_weekly_operations_migration_module(), operation)()


def test_weekly_operations_upgrade_sql_renders_table_and_report_columns():
    sql = _run_alembic_sql(
        "upgrade", "geo_monitoring_0066:geo_monitoring_0067"
    )
    for fragment in (
        "CREATE TABLE geo_weekly_report_input",
        "uq_geo_weekly_report_input_project_period_revision",
        "uq_geo_weekly_report_input_project_period_submission",
        "ck_geo_weekly_report_input_period_order",
        "ck_geo_weekly_report_input_base_revision",
        "ALTER TABLE geo_report ADD COLUMN report_weekly_operations_snapshot JSON",
        "ALTER TABLE geo_report ADD COLUMN report_weekly_operations_hash VARCHAR(64)",
    ):
        assert fragment in sql


def test_weekly_operations_sqlite_upgrade_preserves_old_reports_and_constraints():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE geo_monitor_project (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE geo_report (id INTEGER PRIMARY KEY)"))
        conn.execute(text("INSERT INTO geo_monitor_project (id) VALUES (1)"))
        conn.execute(text("INSERT INTO geo_report (id) VALUES (7)"))

    _run_weekly_operations_migration(engine, "upgrade")

    inspector = inspect(engine)
    assert "geo_weekly_report_input" in inspector.get_table_names()
    report_columns = {
        column["name"] for column in inspector.get_columns("geo_report")
    }
    assert {
        "report_weekly_operations_snapshot",
        "report_weekly_operations_hash",
    } <= report_columns
    # 老报告升级后两列为 NULL，可直接读取
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT report_weekly_operations_snapshot, "
                "report_weekly_operations_hash FROM geo_report WHERE id = 7"
            )
        ).one()
    assert row == (None, None)

    insert_sql = text(
        """
        INSERT INTO geo_weekly_report_input (
            created_at, updated_at, is_deleted, project_id, period_start,
            period_end, revision_no, base_revision, submission_key,
            payload_hash, schema_version, payload, confirmed_at
        ) VALUES (
            :confirmed_at, :confirmed_at, 0, :project_id, :period_start,
            :period_end, :revision_no, :base_revision, :submission_key,
            :payload_hash, 1, '{}', :confirmed_at
        )
        """
    )
    with engine.begin() as conn:
        conn.execute(
            insert_sql,
            {
                "project_id": 1,
                "period_start": "2026-08-09 16:00:00",
                "period_end": "2026-08-16 16:00:00",
                "revision_no": 1,
                "base_revision": 0,
                "submission_key": "k1",
                "payload_hash": "a" * 64,
                "confirmed_at": "2026-08-17 01:00:00",
            },
        )
    with pytest.raises(IntegrityError, match="UNIQUE"):
        with engine.begin() as conn:
            conn.execute(
                insert_sql,
                {
                    "project_id": 1,
                    "period_start": "2026-08-09 16:00:00",
                    "period_end": "2026-08-16 16:00:00",
                    "revision_no": 1,
                    "base_revision": 0,
                    "submission_key": "k2",
                    "payload_hash": "b" * 64,
                    "confirmed_at": "2026-08-17 01:00:00",
                },
            )

    _run_weekly_operations_migration(engine, "downgrade")
    inspector = inspect(engine)
    assert "geo_weekly_report_input" not in inspector.get_table_names()
    report_columns = {
        column["name"] for column in inspector.get_columns("geo_report")
    }
    assert "report_weekly_operations_snapshot" not in report_columns
    assert "report_weekly_operations_hash" not in report_columns
