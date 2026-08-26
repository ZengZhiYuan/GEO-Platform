import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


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

    assert 'coalesce(platform_code, \'\')' in migration
    assert "coalesce(prompt_id, -1)" in migration
    for name in {
        "uq_geo_agent_execution_run_agent",
        "uq_geo_metric_snapshot_dimension",
        "uq_geo_source_stat_run_platform_domain",
    }:
        assert f'"{name}"' in migration
        assert 'unique=True' in migration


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

    assert (
        source_drop
        < prompt_comp_drop
        < snapshot_drop
        < platform_drop
        < agent_drop
    )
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
    return (VERSIONS_DIR / MOLIZHISHU_COLLECTION_SOURCE_NAME).read_text(encoding="utf-8")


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
    assert "for code, name, molizhishu_platform, extra_config in MOLIZHISHU_PLATFORM_ROWS" in migration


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
    assert "geo_provider_batch" not in migration or "INSERT INTO geo_provider_batch" not in migration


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


def _seed_schedule_table_with_partial_index(engine, rows: list[tuple[int, str, int]]) -> None:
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
    sql = _run_alembic_sql(
        "upgrade", "geo_monitoring_0041:geo_monitoring_0042"
    )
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
