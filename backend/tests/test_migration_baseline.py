import importlib.util
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


VERSIONS_DIR = Path(__file__).parents[1] / "alembic" / "versions"
BASELINE_NAME = "20260615_0001-ai_monitoring_baseline.py"
COLLECTION_NAME = "20260615_0002-geo_monitoring_0002_collection.py"
ANALYSIS_NAME = "20260615_0003-geo_monitoring_0003_analysis_metrics.py"
SCHEDULE_REPORT_NAME = "20260615_0004-geo_monitoring_0004_schedule_report.py"
MONITOR_SETUP_NAME = "20260622_0005-geo_monitoring_0005_monitor_setup.py"
REPORT_PDF_NAME = "20260623_0006-geo_monitoring_0006_report_pdf_format.py"
AIDSO_COLLECTION_SOURCE_NAME = (
    "20260624_0007-geo_monitoring_0007_aidso_collection_source.py"
)
METRIC_SNAPSHOT_BRAND_NAME = (
    "20260625_0008-geo_monitoring_0008_metric_snapshot_brand.py"
)
PROJECT_MONITORING_PAUSED_NAME = (
    "20260626_0009-geo_monitoring_0009_project_monitoring_paused.py"
)
PROJECT_DRAFT_NAME = "20260626_0010-geo_monitoring_0010_project_draft.py"
MOLIZHISHU_COLLECTION_SOURCE_NAME = (
    "20260629_0011-geo_monitoring_0011_molizhishu_collection_source.py"
)
PROVIDER_BATCH_NAME = (
    "20260630_0012-geo_monitoring_0012_provider_batch.py"
)
TENANT_INDEXES_NAME = (
    "20260630_0013-geo_monitoring_0013_tenant_indexes.py"
)
PROJECT_PLATFORM_TOGGLES_NAME = (
    "20260630_0014-geo_monitoring_0014_project_platform_toggles.py"
)
TIMESTAMP_WITHOUT_TZ_NAME = (
    "20260701_0015-geo_monitoring_0015_timestamp_without_tz.py"
)
MOLIZHISHU_PROVIDER_BACKFILL_NAME = (
    "20260702_0016-geo_monitoring_0016_molizhishu_provider_backfill.py"
)
SONGCHENG_PROMPT_LIBRARY_NAME = (
    "20260703_0017-geo_monitoring_0017_songcheng_prompt_library.py"
)
SCHEDULE_EXECUTION_LOG_NAME = (
    "20260706_0018-geo_monitoring_0018_schedule_execution_log.py"
)
ANSWER_PROVIDER_EXTRAS_NAME = (
    "20260707_0019-geo_monitoring_0019_answer_provider_extras.py"
)
ANSWER_REASONING_NAME = (
    "20260708_0020-geo_monitoring_0020_answer_reasoning.py"
)
ANSWER_PROVIDER_BRAND_RANKING_NAME = (
    "20260710_0021-geo_monitoring_0021_answer_provider_brand_ranking.py"
)
DOMAIN_SOURCE_TYPE_CACHE_NAME = (
    "20260715_0022-geo_monitoring_0022_domain_source_type_cache.py"
)
SOURCE_TYPE_ENUM_ADJUSTMENT_NAME = (
    "20260715_0023-geo_monitoring_0023_source_type_enum_adjustment.py"
)
ANSWER_CITATION_IS_CITATION_NAME = (
    "20260720_0024-geo_monitoring_0024_answer_citation_is_citation.py"
)
PERIOD_RUN_LOOKUP_INDEX_NAME = (
    "20260723_0025-geo_monitoring_0025_period_run_lookup_index.py"
)
BRAND_SENTIMENT_NAME = (
    "20260727_0026-geo_monitoring_0026_brand_sentiment.py"
)
PROJECT_PROVIDER_SCREENSHOT_NAME = (
    "20260728_0027-geo_monitoring_0027_project_provider_screenshot.py"
)
REPORT_PERIOD_OSS_NAME = (
    "20260729_0028-geo_monitoring_0028_report_period_oss.py"
)
OBSERVATION_FACTS_NAME = (
    "20260730_0029-geo_monitoring_0029_observation_facts.py"
)
CUTOVER_SUPPORT_NAME = (
    "20260730_0030-geo_monitoring_0030_cutover_support.py"
)
COVERING_INDEXES_NAME = (
    "20260802_0030c-geo_monitoring_0030_covering.py"
)
CONTRACT_0031_NAME = (
    "20260805_0031-geo_monitoring_0031_legacy_schema_contract.py"
)
BRAND_KB_NAME = (
    "20260805_0032-geo_generate_0001_brand_kb.py"
)
GEO_GENERATE_0002_VECTOR_RAW_ID_NAME = (
    "20260806_0033-geo_generate_0002_vector_raw_id.py"
)
GEO_GENERATE_0003_MATERIAL_USED_STATUS_NAME = (
    "20260807_0034-geo_generate_0003_material_used_status.py"
)
GEO_GENERATE_0004_BRAND_TYPE_KB_COMPETITOR_NAME = (
    "20260807_0035-geo_generate_0004_brand_type_kb_competitor.py"
)
LLM_CALL_LOG_NAME = (
    "20260807_0036-geo_monitoring_0036_llm_call_log.py"
)
PROMPT_SET_SCHEMA_FINGERPRINT_NAME = (
    "20260808_0037-geo_monitoring_0037_prompt_set_schema_fingerprint.py"
)
GEO_GENERATE_0005_ARTICLE_WORKBENCH_NAME = (
    "20260810_0038-geo_generate_0005_article_workbench.py"
)
UNIFIED_LLM_CALL_LOG_NAME = (
    "20260810_0038-geo_monitoring_0038_unified_llm_call_log.py"
)
SCHEDULE_ACTIVE_NAME_INDEX_NAME = (
    "20260810_0039-geo_monitoring_0039_schedule_active_name_index.py"
)
LLM_REPAIR_DIAGNOSTICS_NAME = (
    "20260811_0040-geo_monitoring_0040_llm_repair_diagnostics.py"
)
GEO_GENERATE_0006_ERROR_SUMMARY_NAME = (
    "20260811_0041-geo_generate_0006_error_summary_json.py"
)
WORK_CITATION_TRACKING_NAME = (
    "20260811_0042-geo_monitoring_0041_work_citation_tracking.py"
)
WORK_CITATION_MATCH_INDEX_NAME = (
    "20260811_0043-geo_monitoring_0042_work_citation_match_index.py"
)
SKELETON_GUIDE_JSON_NAME = (
    "20260813_0045-geo_generate_0008_skeleton_article_guide_json.py"
)
GEO_GENERATE_0007_SKELETON_TASKS_NAME = (
    "20260813_0044-geo_generate_0007_skeleton_tasks.py"
)
UTC_TIMESTAMPTZ_NAME = (
    "20260813_0044-geo_monitoring_0043_utc_timestamptz.py"
)
WORK_CITATION_PROJECTION_NAME = (
    "20260813_0044-geo_monitoring_0044_work_citation_projection.py"
)
WORK_CITATION_PROJECTION_CONCURRENCY_NAME = (
    "20260816_0045-geo_monitoring_0045_work_citation_projection_concurrency.py"
)
WORK_CITATION_IMPORT_DEDUP_NAME = (
    "20260818_0046-geo_monitoring_0046_work_citation_import_dedup.py"
)
WORK_AUTHOR_NAME = (
    "20260820_0047-geo_monitoring_0047_work_author.py"
)
COMPETITIVE_REPORT_V2_NAME = (
    "20260821_0048-geo_monitoring_0048_competitive_report_v2.py"
)
MOLIZHISHU_KEYWORD_EVALUATIONS_NAME = (
    "20260901_0059_geo_monitoring_molizhishu_keyword_evaluations.py"
)
PROJECT_SORT_ORDER_NAME = (
    "20260912_0060_geo_monitoring_project_sort_order.py"
)
PROJECT_SORT_ORDER_RENUMBER_NAME = (
    "20260914_0061_geo_monitoring_project_sort_order_renumber.py"
)
GEO_GENERATE_0009_SKELETON_TASK_GUIDE_KEY_NAME = (
    "20260817_0046-geo_generate_0009_skeleton_task_guide_business_key.py"
)
GEO_GENERATE_0010_SKELETON_GUIDE_RUN_ID_NAME = (
    "20260817_0047-geo_generate_0010_skeleton_guide_run_id.py"
)
DOMAIN_CANONICAL_SITE_NAME_NAME = (
    "20260917_0063_geo_monitoring_domain_canonical_site_name.py"
)
PERIODIC_HTML_NAME = "20260917_0064_geo_monitoring_periodic_html.py"
EXPECTED_MIGRATIONS = [
    BASELINE_NAME,
    COLLECTION_NAME,
    ANALYSIS_NAME,
    SCHEDULE_REPORT_NAME,
    MONITOR_SETUP_NAME,
    REPORT_PDF_NAME,
    AIDSO_COLLECTION_SOURCE_NAME,
    METRIC_SNAPSHOT_BRAND_NAME,
    PROJECT_MONITORING_PAUSED_NAME,
    PROJECT_DRAFT_NAME,
    MOLIZHISHU_COLLECTION_SOURCE_NAME,
    PROVIDER_BATCH_NAME,
    TENANT_INDEXES_NAME,
    PROJECT_PLATFORM_TOGGLES_NAME,
    TIMESTAMP_WITHOUT_TZ_NAME,
    MOLIZHISHU_PROVIDER_BACKFILL_NAME,
    SONGCHENG_PROMPT_LIBRARY_NAME,
    SCHEDULE_EXECUTION_LOG_NAME,
    ANSWER_PROVIDER_EXTRAS_NAME,
    ANSWER_REASONING_NAME,
    ANSWER_PROVIDER_BRAND_RANKING_NAME,
    DOMAIN_SOURCE_TYPE_CACHE_NAME,
    SOURCE_TYPE_ENUM_ADJUSTMENT_NAME,
    ANSWER_CITATION_IS_CITATION_NAME,
    PERIOD_RUN_LOOKUP_INDEX_NAME,
    BRAND_SENTIMENT_NAME,
    PROJECT_PROVIDER_SCREENSHOT_NAME,
    REPORT_PERIOD_OSS_NAME,
    OBSERVATION_FACTS_NAME,
    CUTOVER_SUPPORT_NAME,
    COVERING_INDEXES_NAME,
    CONTRACT_0031_NAME,
    BRAND_KB_NAME,
    GEO_GENERATE_0002_VECTOR_RAW_ID_NAME,
    GEO_GENERATE_0003_MATERIAL_USED_STATUS_NAME,
    GEO_GENERATE_0004_BRAND_TYPE_KB_COMPETITOR_NAME,
    LLM_CALL_LOG_NAME,
    PROMPT_SET_SCHEMA_FINGERPRINT_NAME,
    GEO_GENERATE_0005_ARTICLE_WORKBENCH_NAME,
    UNIFIED_LLM_CALL_LOG_NAME,
    SCHEDULE_ACTIVE_NAME_INDEX_NAME,
    LLM_REPAIR_DIAGNOSTICS_NAME,
    GEO_GENERATE_0006_ERROR_SUMMARY_NAME,
    WORK_CITATION_TRACKING_NAME,
    WORK_CITATION_MATCH_INDEX_NAME,
    GEO_GENERATE_0007_SKELETON_TASKS_NAME,
    UTC_TIMESTAMPTZ_NAME,
    WORK_CITATION_PROJECTION_NAME,
    SKELETON_GUIDE_JSON_NAME,
    WORK_CITATION_PROJECTION_CONCURRENCY_NAME,
    GEO_GENERATE_0009_SKELETON_TASK_GUIDE_KEY_NAME,
    GEO_GENERATE_0010_SKELETON_GUIDE_RUN_ID_NAME,
    WORK_CITATION_IMPORT_DEDUP_NAME,
    WORK_AUTHOR_NAME,
    # 骨架二级分类（合并 origin/main 0047-0064 后挂到链尾，文件序号保留创建时点）
    "20260820_0048-geo_generate_0011_geo_skeleton_subtype.py",
    COMPETITIVE_REPORT_V2_NAME,
    "20260824_0049-geo_monitoring_0049_report_llm_source_optimization.py",
    "20260824_0050-geo_monitoring_0050_remove_obsolete_report_tables.py",
    "20260825_0051-geo_monitoring_0051_periodic_report_regeneration.py",
    # 统一调度表迁移链（与 test 分支报告再生 0051 撞号后顺延为 0052-0055）
    "20260826_0052-geo_monitoring_0052_expand_unified_schedule.py",
    "20260826_0053-geo_monitoring_0053_contract_schedule_constraints.py",
    "20260826_0054-geo_monitoring_0054_rename_unified_schedule_tables.py",
    "20260826_0055-geo_monitoring_0055_drop_legacy_schedule_columns.py",
    # 竞品生命周期与指标作用域（合并 test 统一调度链后顺延为 0056）
    "20260827_0056-geo_monitoring_0056_competitor_lifecycle_metric_scope.py",
    # 历史目标范围重建基线（同步 origin/test 2026-08-29 批次）
    "20260829_0057_geo_monitoring_history_target_scope_rebaseline.py",
    # description 退出定义指纹（同步 origin/test 2026-08-31 批次）
    "20260831_0058_geo_monitoring_fingerprint_description_exclusion.py",
    # 模力指数 keywordEvaluations 接管品牌评价词（结构化 Provider 列与可空置信度）
    "20260901_0059_geo_monitoring_molizhishu_keyword_evaluations.py",
    # 首页项目卡片展示序号（新增列 + 按 id 倒序回填，保持既有观感）
    "20260912_0060_geo_monitoring_project_sort_order.py",
    # 展示序号改为「1 起、降序展示」并重编存量数据（一次性数据迁移）
    "20260914_0061_geo_monitoring_project_sort_order_renumber.py",
    # 周报 2.6 全部追踪文章历史引用的内部冻结快照列（同步 origin/test !210 批次）
    "20260914_0062_geo_monitoring_report_work_citation_history_snapshot.py",
    # 域名规范站点名：跨 provider siteName 统一信源展示名的三列与一致性约束
    DOMAIN_CANONICAL_SITE_NAME_NAME,
    # 周期报告跨格式逻辑版本唯一键 + 周期报告允许 html（二期周报新建首选 html）
    # 同步 origin/test 时原 0063 与「域名规范站点名」撞号，顺延为 0064
    PERIODIC_HTML_NAME,
    # 骨架周配置推送中台追溯记录表（geo_generate 链自 0011 顺延）
    "20261017_0065-geo_generate_0012_geo_skeleton_week_config_push.py",
    # 骨架 run 级整体分析理由（run_analysis task 与证据存储）
    "20261019_0066-geo_generate_0013_skeleton_run_analysis.py",
    # 骨架分析改为每周日 22:00，并同步存量平台调度行
    "20261020_0067-geo_generate_0014_skeleton_weekly_schedule.py",
    # 第一期评价词引用溯源：编号来源、解析元数据与当前关联表
    "20261031_0068-geo_monitoring_0065_sentiment_sources.py",
    "20261103_0069-geo_monitoring_0066_sentiment_source_nullable_tenant.py",
    # 周报运营复盘输入表与报告扩展快照列
    "20261103_0070-geo_monitoring_0067_weekly_report_inputs.py",
    # 作品引用总引用与实际引用双指标（事件/日桶/成功快照元数据/匹配索引）
    "20261114_0071-geo_monitoring_0068_work_citation_total_actual_metrics.py",
    # 核心业务结果监控：调度业务证据列、计划时刻索引与子业务关联列
    "20261120_0072-geo_monitoring_0069_core_results_observability.py",
]

def test_alembic_has_monitoring_migrations_in_order():
    versions = sorted(
        path.name
        for path in VERSIONS_DIR.glob("*.py")
        if path.name != "__init__.py"
    )

    assert versions == EXPECTED_MIGRATIONS


def test_alembic_migration_graph_has_one_unique_head():
    config = Config(str(VERSIONS_DIR.parent.parent / "alembic.ini"))
    script_directory = ScriptDirectory.from_config(config)
    assert script_directory.get_heads() == ["geo_monitoring_0069"]


def test_periodic_html_migration_extends_current_head():
    """0064 位于 0063 之后的单一 head 链上，且不改写历史报告数据。"""
    migration = (VERSIONS_DIR / PERIODIC_HTML_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0064"' in migration
    assert 'down_revision = "geo_monitoring_0063"' in migration
    # 只重建周期约束：不删除/改名任何表或列，不批量改写历史报告
    assert "op.drop_table" not in migration
    assert "op.drop_column" not in migration
    assert "DELETE" not in migration
    assert "UPDATE geo_report" not in migration


def test_molizhishu_keyword_evaluations_migration_extends_current_head():
    migration = (VERSIONS_DIR / MOLIZHISHU_KEYWORD_EVALUATIONS_NAME).read_text(
        encoding="utf-8"
    )
    assert 'revision = "geo_monitoring_0059"' in migration
    assert 'down_revision = "geo_monitoring_0058"' in migration


def test_project_sort_order_migration_extends_current_head():
    migration = (VERSIONS_DIR / PROJECT_SORT_ORDER_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0060"' in migration
    assert 'down_revision = "geo_monitoring_0059"' in migration
    # 回填按 id 倒序编号，保证升级后展示顺序与改动前一致
    assert "ROW_NUMBER() OVER (ORDER BY id DESC)" in migration
    # 列已存在时不得重写数据（防止覆盖用户已调整的排序）
    assert "_column_exists" in migration


def test_project_sort_order_renumber_migration_extends_current_head():
    migration = (VERSIONS_DIR / PROJECT_SORT_ORDER_RENUMBER_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_monitoring_0061"' in migration
    assert 'down_revision = "geo_monitoring_0060"' in migration
    # 重编号取「重编号前展示顺序」的逆序，保证降序展示结果与升级前一致
    assert "ROW_NUMBER() OVER (ORDER BY sort_order DESC, id ASC)" in migration
    # 一次性数据迁移：离线模式不读表数据，须联机执行
    assert "context.as_sql" in migration
    # downgrade 落回 0060 的编号口径，保持迁移链可逆
    assert "def downgrade" in migration


def test_domain_canonical_site_name_migration_extends_current_head():
    migration = (VERSIONS_DIR / DOMAIN_CANONICAL_SITE_NAME_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_monitoring_0063"' in migration
    assert 'down_revision = "geo_monitoring_0062"' in migration
    # 只新增可空列，不 backfill 历史数据
    assert (
        'sa.Column("canonical_site_name", sa.String(length=255), nullable=True)'
        in migration
    )
    assert (
        'sa.Column("canonical_site_name_source", sa.String(length=20), '
        "nullable=True)" in migration
    )
    assert (
        'sa.Column(\n            "canonical_site_name_updated_at",\n'
        "            sa.DateTime(timezone=True),\n"
        "            nullable=True,\n"
        "        )" in migration
    )
    assert migration.count("op.add_column") == 3
    # 三列要么同时为空、要么同时有值且来源受枚举约束：人工配置不被静默覆盖
    assert "ck_geo_domain_source_type_canonical_site_name" in migration
    assert "'manual', 'provider'" in migration
    assert migration.count("op.create_check_constraint") == 1
    assert "def downgrade" in migration


def test_work_tracking_migrations_extend_current_monitoring_revision_chain():
    create_migration = (VERSIONS_DIR / WORK_CITATION_TRACKING_NAME).read_text(
        encoding="utf-8"
    )
    index_migration = (VERSIONS_DIR / WORK_CITATION_MATCH_INDEX_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_monitoring_0041"' in create_migration
    assert 'down_revision = "geo_generate_0006"' in create_migration
    assert 'revision = "geo_monitoring_0042"' in index_migration
    assert 'down_revision = "geo_monitoring_0041"' in index_migration


def test_work_tracking_match_indexes_cover_hash_legacy_and_due_scan():
    migration = (VERSIONS_DIR / WORK_CITATION_MATCH_INDEX_NAME).read_text(
        encoding="utf-8"
    )

    assert "ix_geo_observation_citation_match_hash_observation" in migration
    assert "ix_geo_observation_citation_legacy_url_observation" in migration
    assert "substr(normalized_url, 1, 256)" in migration
    assert '"next_check_at ASC NULLS FIRST"' in migration
    assert "geo_prompt_set" not in migration


def test_skeleton_guide_json_migration_extends_current_head_chain():
    migration = (VERSIONS_DIR / SKELETON_GUIDE_JSON_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_generate_0008"' in migration
    assert 'down_revision = "geo_monitoring_0044"' in migration


def test_baseline_contains_only_monitoring_business_tables():
    migration = (VERSIONS_DIR / BASELINE_NAME).read_text(encoding="utf-8")
    expected_tables = {
        "geo_monitor_project",
        "geo_brand",
        "geo_brand_alias",
        "geo_prompt_set",
        "geo_prompt",
        "geo_ai_platform",
        "geo_monitor_run",
        "geo_query_task",
    }
    forbidden_tables = {
        "keyword_library",
        "title_inspiration",
        "image_asset",
        "writing_rule",
        "writing_task",
        "article",
        "content_category",
    }

    for table in expected_tables:
        assert f'"{table}"' in migration
    for table in forbidden_tables:
        assert table not in migration
    for code in {"doubao", "qwen", "yuanbao", "deepseek", "kimi"}:
        assert f'"{code}"' in migration


def test_baseline_is_a_single_root_revision():
    migration = (VERSIONS_DIR / BASELINE_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0001"' in migration
    assert "down_revision = None" in migration


def test_project_draft_migration_creates_draft_table():
    migration = (VERSIONS_DIR / PROJECT_DRAFT_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0010"' in migration
    assert 'down_revision = "geo_monitoring_0009"' in migration
    assert '"geo_project_draft"' in migration
    assert '"draft_key"' in migration
    assert '"current_step"' in migration
    assert '"project_data"' in migration
    assert '"monitor_setup_data"' in migration
    assert '"ix_geo_project_draft_key_updated"' in migration
    assert '"ck_geo_project_draft_current_step"' in migration
    assert 'op.drop_table("geo_project_draft")' in migration


def test_project_platform_toggles_migration_adds_project_columns():
    migration = (VERSIONS_DIR / PROJECT_PLATFORM_TOGGLES_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0014"' in migration
    assert 'down_revision = "geo_monitoring_0013"' in migration
    assert '"deep_thinking_enabled_by_platform"' in migration
    assert '"search_enabled_by_platform"' in migration
    assert 'op.drop_column("geo_monitor_project", "search_enabled_by_platform")' in migration
    assert 'op.drop_column("geo_monitor_project", "deep_thinking_enabled_by_platform")' in migration


def test_llm_repair_diagnostics_migration_adds_three_nullable_columns():
    migration = (VERSIONS_DIR / LLM_REPAIR_DIAGNOSTICS_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0040"' in migration
    assert 'down_revision = "geo_monitoring_0039"' in migration
    # 仅向 geo_llm_call_log 增加三列 nullable TEXT：无回填、无索引、无约束变更
    for column in ("initial_parse_error", "repair_raw_response", "repair_parse_error"):
        assert f'op.add_column(\n        "geo_llm_call_log",\n        sa.Column("{column}", sa.Text(), nullable=True)' in migration
        assert f'op.drop_column("geo_llm_call_log", "{column}")' in migration
    assert migration.count("op.add_column") == 3
    assert migration.count("op.drop_column") == 3
    assert "server_default" not in migration
    assert "op.create_index" not in migration
    assert "op.create_table" not in migration
    assert "op.drop_table" not in migration


def test_only_utc_migration_creates_timestamptz_columns():
    for migration_name in EXPECTED_MIGRATIONS:
        if migration_name in {
            TIMESTAMP_WITHOUT_TZ_NAME,
            GEO_GENERATE_0007_SKELETON_TASKS_NAME,
            UTC_TIMESTAMPTZ_NAME,
            WORK_CITATION_PROJECTION_NAME,
            WORK_CITATION_PROJECTION_CONCURRENCY_NAME,
            # 竞争周期报告 V2：投影/行动项/订阅表审计时间列有意使用 TIMESTAMPTZ
            COMPETITIVE_REPORT_V2_NAME,
            # 0049 报告 LLM 审计列 / 0050 投影表基线列沿用 TIMESTAMPTZ 约定
            "20260824_0049-geo_monitoring_0049_report_llm_source_optimization.py",
            "20260824_0050-geo_monitoring_0050_remove_obsolete_report_tables.py",
            # 统一调度链 0052-0055：调度触发时刻/租约列沿用 TIMESTAMPTZ 约定
            "20260826_0052-geo_monitoring_0052_expand_unified_schedule.py",
            "20260826_0053-geo_monitoring_0053_contract_schedule_constraints.py",
            "20260826_0054-geo_monitoring_0054_rename_unified_schedule_tables.py",
            "20260826_0055-geo_monitoring_0055_drop_legacy_schedule_columns.py",
            # 0063 域名规范站点名：与同表 classified_at 一致沿用 TIMESTAMPTZ 约定
            DOMAIN_CANONICAL_SITE_NAME_NAME,
            # geo_generate_0011 骨架正文缓存表：审计/抓取时间列沿用 TIMESTAMPTZ 约定
            "20260820_0048-geo_generate_0011_geo_skeleton_subtype.py",
            # geo_generate_0012 周配置推送追溯表：审计时间列与 0011 同约定
            "20261017_0065-geo_generate_0012_geo_skeleton_week_config_push.py",
            # 0065 评价词引用溯源关联表：created_at 沿用 now_store timestamptz 约定
            "20261031_0068-geo_monitoring_0065_sentiment_sources.py",
            # 0067 周报运营复盘输入表：审计/周期时间列沿用 TIMESTAMPTZ 约定
            "20261103_0070-geo_monitoring_0067_weekly_report_inputs.py",
            # 0068 作品引用总/实际双指标：日桶实际时间与成功快照覆盖上界
            # 与既有投影表 TIMESTAMPTZ 约定一致
            "20261114_0071-geo_monitoring_0068_work_citation_total_actual_metrics.py",
            # 0069 核心结果监控：business_finished_at 采用 TIMESTAMPTZ
            "20261120_0072-geo_monitoring_0069_core_results_observability.py",
        }:
            continue
        migration = (VERSIONS_DIR / migration_name).read_text(encoding="utf-8")
        assert "DateTime(timezone=True)" not in migration


def test_work_citation_projection_migration_extends_current_head():
    migration = (VERSIONS_DIR / WORK_CITATION_PROJECTION_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_monitoring_0044"' in migration
    assert 'down_revision = "geo_monitoring_0043"' in migration


def test_work_citation_projection_concurrency_migration_extends_current_head():
    migration = (VERSIONS_DIR / WORK_CITATION_PROJECTION_CONCURRENCY_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_monitoring_0045"' in migration
    assert 'down_revision = "geo_generate_0010"' in migration


def test_work_citation_projection_concurrency_migration_creates_control_tables():
    migration = (VERSIONS_DIR / WORK_CITATION_PROJECTION_CONCURRENCY_NAME).read_text(
        encoding="utf-8"
    )

    for table in (
        "geo_work_citation_work_projection_state",
        "geo_work_citation_project_projection_state",
    ):
        assert f'op.create_table(\n        "{table}"' in migration
        assert f'op.drop_table("{table}")' in migration
    # 业务列落库
    for column in (
        "work_id",
        "operation",
        "request_reason",
        "priority",
        "requested_generation",
        "completed_generation",
        "window_start_at",
        "requested_at",
        "projection_version",
        "dispatch_not_before",
        "dispatch_token",
        "lease_until",
        "attempt_count",
        "next_retry_at",
        "projected_event_count",
        "coverage_start_at",
        "source_generation_snapshot",
        "processed_at",
        "completed_at",
        "error_code",
        "run_barrier_active",
        "run_barrier_run_state_id",
        "run_barrier_token",
        "run_barrier_lease_until",
        "last_maintenance_at",
        "maintenance_token",
        "maintenance_lease_until",
        "run_cursor_completed_at",
        "run_cursor_id",
        "work_cursor_id",
        "reconcile_watermark_at",
    ):
        assert f'"{column}"' in migration


def test_work_citation_projection_concurrency_migration_updates_run_state():
    migration = (VERSIONS_DIR / WORK_CITATION_PROJECTION_CONCURRENCY_NAME).read_text(
        encoding="utf-8"
    )

    assert '"next_retry_at"' in migration
    assert "drop_constraint" in migration
    assert (
        "status IN ('pending', 'dispatched', 'running', 'completed', 'stale', 'failed')"
        in migration
    )


def test_work_citation_projection_concurrency_migration_adds_first_url_check_index():
    migration = (VERSIONS_DIR / WORK_CITATION_PROJECTION_CONCURRENCY_NAME).read_text(
        encoding="utf-8"
    )

    assert '"geo_tracked_work"' in migration
    assert "next_check_at" in migration
    assert "last_checked_at IS NULL" in migration
    assert "is_deleted = false" in migration
    assert "postgresql_where" in migration
    assert "sqlite_where" in migration


def test_work_citation_projection_concurrency_migration_keeps_fact_semantics():
    migration = (VERSIONS_DIR / WORK_CITATION_PROJECTION_CONCURRENCY_NAME).read_text(
        encoding="utf-8"
    )

    # 不修改 Event / Daily 事实口径，不对作品数据级联删除
    assert "geo_work_citation_event" not in migration
    assert "geo_work_citation_daily" not in migration
    assert "ondelete" not in migration


def test_timestamp_without_tz_migration_converts_existing_columns():
    migration = (VERSIONS_DIR / TIMESTAMP_WITHOUT_TZ_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0015"' in migration
    assert 'down_revision = "geo_monitoring_0014"' in migration
    assert "alter_timestamptz_to_timestamp_sql" in migration
    assert "list_timestamptz_columns" in migration


def test_utc_timestamptz_migration_has_explicit_shanghai_conversion_guardrails():
    migration = (VERSIONS_DIR / UTC_TIMESTAMPTZ_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0043"' in migration
    assert 'down_revision = "geo_generate_0007"' in migration
    assert "EXPECTED_TIMESTAMPTZ_COLUMNS" in migration
    assert "EXPECTED_TIMESTAMP_COLUMNS" in migration
    assert "Asia/Shanghai" in migration
    assert "AT TIME ZONE" in migration
    assert "def downgrade" in migration


def test_utc_timestamptz_migration_covers_the_verified_schema_exactly():
    path = VERSIONS_DIR / UTC_TIMESTAMPTZ_NAME
    spec = importlib.util.spec_from_file_location("utc_timestamptz_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    expected_timestamptz = {
        (table, column)
        for table, columns in module.EXPECTED_TIMESTAMPTZ_COLUMNS.items()
        for column in columns
    }
    expected_timestamp = {
        (table, column)
        for table, columns in module.EXPECTED_TIMESTAMP_COLUMNS.items()
        for column in columns
    }

    assert module.TARGET_SCHEMA == "sc_geo"
    assert module.HISTORICAL_STORE_TIMEZONE == "Asia/Shanghai"
    # 63 个既有 timestamptz + geo_skeleton_task 的 8 个时间列（0007 已建为 timestamptz）
    assert len(expected_timestamptz) == 71
    assert len(expected_timestamp) == 79
    assert not expected_timestamptz & expected_timestamp


def test_period_run_lookup_index_migration_creates_partial_desc_index():
    migration = (VERSIONS_DIR / PERIOD_RUN_LOOKUP_INDEX_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0025"' in migration
    assert 'down_revision = "geo_monitoring_0024"' in migration
    assert '"ix_geo_monitor_run_period_selection"' in migration
    assert '"geo_monitor_run"' in migration
    assert '"project_id"' in migration
    assert '"completed_at"' in migration
    assert '"id"' in migration
    assert "postgresql_ops" in migration
    assert '"completed_at": "DESC"' in migration
    assert '"id": "DESC"' in migration
    assert "postgresql_where" in migration
    assert "is_deleted = false" in migration
    assert "completed_at IS NOT NULL" in migration
    assert "analysis_status IN ('completed', 'partial_success')" in migration
    assert "sqlite_where" in migration
    assert "is_deleted = 0" in migration
    assert 'op.create_index(' in migration
    assert (
        'op.drop_index(\n        "ix_geo_monitor_run_period_selection",'
        in migration
        or 'op.drop_index("ix_geo_monitor_run_period_selection"' in migration
    )


def test_brand_sentiment_migration_creates_extraction_and_phrase_tables():
    migration = (VERSIONS_DIR / BRAND_SENTIMENT_NAME).read_text(encoding="utf-8")

    assert 'revision = "geo_monitoring_0026"' in migration
    assert 'down_revision = "geo_monitoring_0025"' in migration
    assert '"geo_brand_sentiment_extraction"' in migration
    assert '"geo_brand_sentiment_phrase"' in migration
    assert '"normalized_phrase"' in migration
    assert '"matched_alias"' in migration
    assert "status IN ('success', 'failed', 'skipped')" in migration
    assert "sentiment IN ('positive', 'negative')" in migration
    assert 'op.drop_table("geo_brand_sentiment_phrase")' in migration
    assert 'op.drop_table("geo_brand_sentiment_extraction")' in migration
