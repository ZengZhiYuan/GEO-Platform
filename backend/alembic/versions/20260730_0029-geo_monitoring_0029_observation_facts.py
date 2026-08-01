"""Expand: geo_id_segment + observation fact tables + MonitorRun version fields.

Revision ID: geo_monitoring_0029
Revises: geo_monitoring_0028
Create Date: 2026-07-30

只增不删：
- 创建 geo_id_segment 与全部新事实表（无库级外键、无自增/序列默认值）
- MonitorRun 增加可空版本/完整性字段
- 不插入 namespace 行、不复制旧数据、不 drop/rename 旧表
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_monitoring_0029"
down_revision = "geo_monitoring_0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")
FACT_ID = sa.BigInteger()


def upgrade() -> None:
    op.create_table(
        "geo_id_segment",
        sa.Column("biz_tag", sa.String(length=64), nullable=False),
        sa.Column("namespace", sa.SmallInteger(), nullable=False),
        sa.Column("range_start", sa.BigInteger(), nullable=False),
        sa.Column("range_end", sa.BigInteger(), nullable=False),
        sa.Column("next_value", sa.BigInteger(), nullable=False),
        sa.Column("segment_size", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("biz_tag", "namespace", name="pk_geo_id_segment"),
        sa.CheckConstraint(
            "namespace BETWEEN 10 AND 99",
            name="ck_geo_id_segment_namespace",
        ),
        sa.CheckConstraint(
            "segment_size = 10000",
            name="ck_geo_id_segment_segment_size",
        ),
        sa.CheckConstraint(
            "version >= 0",
            name="ck_geo_id_segment_version",
        ),
        sa.CheckConstraint(
            "next_value BETWEEN range_start AND (range_end + 1)",
            name="ck_geo_id_segment_next_value",
        ),
        sa.CheckConstraint(
            "range_end = range_start + 9999999999",
            name="ck_geo_id_segment_range_span",
        ),
        sa.CheckConstraint(
            "range_start = CAST(namespace AS BIGINT) * 10000000000",
            name="ck_geo_id_segment_range_start_namespace",
        ),
    )

    op.add_column(
        "geo_monitor_run",
        sa.Column("brand_scope_version", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("fact_schema_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("normalization_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("metric_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("fact_integrity_status", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("fact_integrity_checked_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("fact_integrity_report_json", JSON_VALUE, nullable=True),
    )
    op.create_check_constraint(
        "ck_geo_monitor_run_fact_integrity_status",
        "geo_monitor_run",
        "fact_integrity_status IS NULL OR fact_integrity_status IN "
        "('pending', 'running', 'passed', 'failed')",
    )

    op.create_table(
        "geo_observation",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_id", sa.BigInteger(), nullable=False),
        sa.Column("platform_code", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column(
            "is_valid",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("invalid_reason", sa.Text(), nullable=True),
        sa.Column("contains_brand", sa.Boolean(), nullable=False),
        sa.Column("contains_brand_match_json", JSON_VALUE, nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("normalized_text", sa.Text(), nullable=True),
        sa.Column("model_name", sa.String(length=255), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("collected_at", sa.DateTime(), nullable=True),
        sa.Column("page_screenshot_url", sa.Text(), nullable=True),
        sa.Column("provider_sentiment", sa.String(length=30), nullable=True),
        sa.Column("reasoning_summary", sa.Text(), nullable=True),
        sa.Column("reasoning_content", sa.Text(), nullable=True),
        sa.Column("search_keywords", JSON_VALUE, nullable=True),
        sa.Column("raw_response_json", JSON_VALUE, nullable=True),
        sa.Column("normalization_version", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_id_range",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'cancelled')",
            name="ck_geo_observation_status",
        ),
        sa.UniqueConstraint(
            "run_id",
            "prompt_id",
            "platform_code",
            name="uq_geo_observation_run_prompt_platform",
        ),
    )
    op.create_index(
        "ix_geo_observation_project_run_prompt_platform_status",
        "geo_observation",
        ["project_id", "run_id", "prompt_id", "platform_code", "status"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_project_prompt_platform_collected",
        "geo_observation",
        ["project_id", "prompt_id", "platform_code", "collected_at"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_run_status_valid_brand",
        "geo_observation",
        ["run_id", "status", "is_valid", "contains_brand"],
        unique=False,
    )

    op.create_table(
        "geo_collection_attempt",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("provider_batch_id", sa.BigInteger(), nullable=True),
        sa.Column("provider_request_id", sa.String(length=128), nullable=True),
        sa.Column("provider_task_id", sa.String(length=128), nullable=True),
        sa.Column("provider_subtask_id", sa.String(length=128), nullable=True),
        sa.Column("provider_platform_code", sa.String(length=32), nullable=True),
        sa.Column("provider_mode", sa.String(length=32), nullable=True),
        sa.Column("request_json", JSON_VALUE, nullable=True),
        sa.Column("response_http_status", sa.Integer(), nullable=True),
        sa.Column("provider_status", sa.String(length=32), nullable=True),
        sa.Column("provider_result_json", JSON_VALUE, nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_collection_attempt_id_range",
        ),
        sa.CheckConstraint(
            "observation_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_collection_attempt_observation_id_range",
        ),
        sa.UniqueConstraint(
            "observation_id",
            "attempt_no",
            name="uq_geo_collection_attempt_observation_no",
        ),
    )
    op.create_index(
        "uq_geo_collection_attempt_provider_task",
        "geo_collection_attempt",
        ["provider_mode", "provider_task_id", "provider_subtask_id"],
        unique=True,
        postgresql_where=sa.text(
            "provider_task_id IS NOT NULL AND provider_subtask_id IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "provider_task_id IS NOT NULL AND provider_subtask_id IS NOT NULL"
        ),
    )
    op.create_index(
        "ix_geo_collection_attempt_observation_status_no",
        "geo_collection_attempt",
        ["observation_id", "provider_status", "attempt_no"],
        unique=False,
    )
    op.create_index(
        "ix_geo_collection_attempt_batch_status",
        "geo_collection_attempt",
        ["provider_batch_id", "provider_status"],
        unique=False,
    )
    op.create_index(
        "ix_geo_collection_attempt_observation_id",
        "geo_collection_attempt",
        ["observation_id"],
        unique=False,
    )

    op.create_table(
        "geo_brand_identity",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("configured_brand_id", sa.BigInteger(), nullable=True),
        sa.Column("canonical_key", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("identity_type", sa.String(length=32), nullable=False),
        sa.Column("normalization_version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_brand_identity_id_range",
        ),
        sa.CheckConstraint(
            "identity_type IN ('configured', 'provider_only')",
            name="ck_geo_brand_identity_type",
        ),
        sa.UniqueConstraint(
            "project_id",
            "normalization_version",
            "canonical_key",
            name="uq_geo_brand_identity_project_version_key",
        ),
    )
    op.create_index(
        "ix_geo_brand_identity_project_canonical",
        "geo_brand_identity",
        ["project_id", "canonical_key"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_identity_configured_brand_id",
        "geo_brand_identity",
        ["configured_brand_id"],
        unique=False,
    )

    op.create_table(
        "geo_brand_identity_alias",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_identity_id", sa.BigInteger(), nullable=False),
        sa.Column("raw_name", sa.String(length=255), nullable=False),
        sa.Column("normalized_alias_key", sa.String(length=255), nullable=False),
        sa.Column("alias_source", sa.String(length=32), nullable=False),
        sa.Column("normalization_version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_brand_identity_alias_id_range",
        ),
        sa.CheckConstraint(
            "brand_identity_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_brand_identity_alias_identity_id_range",
        ),
        sa.UniqueConstraint(
            "project_id",
            "normalization_version",
            "normalized_alias_key",
            name="uq_geo_brand_identity_alias_project_version_key",
        ),
        sa.UniqueConstraint(
            "brand_identity_id",
            "raw_name",
            "alias_source",
            name="uq_geo_brand_identity_alias_identity_raw_source",
        ),
    )
    op.create_index(
        "ix_geo_brand_identity_alias_identity_id",
        "geo_brand_identity_alias",
        ["brand_identity_id"],
        unique=False,
    )

    op.create_table(
        "geo_run_brand_scope",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_identity_id", sa.BigInteger(), nullable=False),
        sa.Column("configured_brand_id_snapshot", sa.BigInteger(), nullable=True),
        sa.Column("brand_key_snapshot", sa.String(length=255), nullable=False),
        sa.Column("display_name_snapshot", sa.String(length=255), nullable=False),
        sa.Column("brand_role", sa.String(length=32), nullable=False),
        sa.Column("is_configured", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_run_brand_scope_id_range",
        ),
        sa.CheckConstraint(
            "brand_identity_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_run_brand_scope_identity_id_range",
        ),
        sa.CheckConstraint(
            "brand_role IN ('target', 'competitor', 'provider_only')",
            name="ck_geo_run_brand_scope_role",
        ),
        sa.UniqueConstraint(
            "run_id",
            "brand_identity_id",
            name="uq_geo_run_brand_scope_run_identity",
        ),
    )
    op.create_index(
        "ix_geo_run_brand_scope_run_identity",
        "geo_run_brand_scope",
        ["run_id", "brand_identity_id"],
        unique=False,
    )

    op.create_table(
        "geo_observation_brand",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("run_brand_scope_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "is_mentioned",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "mention_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("first_position", sa.Integer(), nullable=True),
        sa.Column("rank_no", sa.Integer(), nullable=True),
        sa.Column("rank_source", sa.String(length=32), nullable=True),
        sa.Column("rank_source_detail", sa.String(length=64), nullable=True),
        sa.Column(
            "in_provider_global_ranking",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("sentiment_label", sa.String(length=20), nullable=True),
        sa.Column("source_rank_json", JSON_VALUE, nullable=True),
        sa.Column("analysis_version", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_brand_id_range",
        ),
        sa.CheckConstraint(
            "observation_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_brand_observation_id_range",
        ),
        sa.CheckConstraint(
            "run_brand_scope_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_brand_scope_id_range",
        ),
        sa.UniqueConstraint(
            "observation_id",
            "run_brand_scope_id",
            name="uq_geo_observation_brand_observation_scope",
        ),
    )
    op.create_index(
        "ix_geo_observation_brand_scope_observation",
        "geo_observation_brand",
        ["run_brand_scope_id", "observation_id"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_brand_observation_mentioned_rank",
        "geo_observation_brand",
        ["observation_id", "is_mentioned", "rank_no"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_brand_scope_mentioned_rank",
        "geo_observation_brand",
        ["run_brand_scope_id", "is_mentioned", "rank_no"],
        unique=False,
    )

    op.create_table(
        "geo_observation_citation",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("citation_no", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("domain", sa.String(length=255), nullable=True),
        sa.Column("normalized_url", sa.Text(), nullable=True),
        sa.Column("normalized_domain", sa.String(length=255), nullable=True),
        sa.Column("source_type", sa.String(length=50), nullable=True),
        sa.Column("classifier_version", sa.Integer(), nullable=True),
        sa.Column("quoted_text", sa.Text(), nullable=True),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("icon_url", sa.Text(), nullable=True),
        sa.Column(
            "is_citation",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_citation_id_range",
        ),
        sa.CheckConstraint(
            "observation_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_citation_observation_id_range",
        ),
        sa.UniqueConstraint(
            "observation_id",
            "citation_no",
            name="uq_geo_observation_citation_observation_no",
        ),
    )
    op.create_index(
        "ix_geo_observation_citation_observation_is_citation",
        "geo_observation_citation",
        ["observation_id", "is_citation"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_citation_source_domain_observation",
        "geo_observation_citation",
        ["source_type", "normalized_domain", "observation_id"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_citation_domain_observation",
        "geo_observation_citation",
        ["normalized_domain", "observation_id"],
        unique=False,
    )

    op.create_table(
        "geo_observation_sentiment_phrase",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("observation_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("sentiment", sa.String(length=20), nullable=False),
        sa.Column("raw_phrase", sa.String(length=100), nullable=False),
        sa.Column("normalized_phrase", sa.String(length=100), nullable=False),
        sa.Column("evidence_text", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Numeric(8, 4), nullable=False),
        sa.Column("extraction_model_provider", sa.String(length=100), nullable=True),
        sa.Column("extraction_model_name", sa.String(length=255), nullable=True),
        sa.Column("extraction_version", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_sentiment_phrase_id_range",
        ),
        sa.CheckConstraint(
            "observation_brand_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_sentiment_phrase_brand_id_range",
        ),
        sa.CheckConstraint(
            "sentiment IN ('positive', 'negative', 'neutral')",
            name="ck_geo_observation_sentiment_phrase_sentiment",
        ),
        sa.UniqueConstraint(
            "observation_brand_id",
            "sentiment",
            "normalized_phrase",
            name="uq_geo_observation_sentiment_phrase_brand_sent_norm",
        ),
    )
    op.create_index(
        "ix_geo_observation_sentiment_phrase_brand_sentiment",
        "geo_observation_sentiment_phrase",
        ["observation_brand_id", "sentiment"],
        unique=False,
    )
    op.create_index(
        "ix_geo_observation_sentiment_phrase_sentiment_norm",
        "geo_observation_sentiment_phrase",
        ["sentiment", "normalized_phrase"],
        unique=False,
    )

    op.create_table(
        "geo_observation_analysis_state",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("observation_brand_id", sa.BigInteger(), nullable=True),
        sa.Column("analyzer_code", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("analysis_version", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_analysis_state_id_range",
        ),
        sa.CheckConstraint(
            "observation_id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_observation_analysis_state_observation_id_range",
        ),
        sa.CheckConstraint(
            "(observation_brand_id IS NULL OR "
            "observation_brand_id BETWEEN 100000000000 AND 999999999999)",
            name="ck_geo_observation_analysis_state_brand_id_range",
        ),
        sa.CheckConstraint(
            "(analyzer_code IN ('brand', 'citation') AND observation_brand_id IS NULL) "
            "OR (analyzer_code = 'sentiment' AND observation_brand_id IS NOT NULL)",
            name="ck_geo_analysis_state_target_kind",
        ),
        sa.CheckConstraint(
            "analyzer_code IN ('brand', 'citation', 'sentiment')",
            name="ck_geo_analysis_state_analyzer_code",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'skipped')",
            name="ck_geo_analysis_state_status",
        ),
    )
    op.create_index(
        "uq_geo_analysis_state_observation_analyzer",
        "geo_observation_analysis_state",
        ["observation_id", "analyzer_code"],
        unique=True,
        postgresql_where=sa.text("observation_brand_id IS NULL"),
        sqlite_where=sa.text("observation_brand_id IS NULL"),
    )
    op.create_index(
        "uq_geo_analysis_state_brand_analyzer",
        "geo_observation_analysis_state",
        ["observation_id", "analyzer_code", "observation_brand_id"],
        unique=True,
        postgresql_where=sa.text("observation_brand_id IS NOT NULL"),
        sqlite_where=sa.text("observation_brand_id IS NOT NULL"),
    )
    op.create_index(
        "ix_geo_observation_analysis_state_observation_brand",
        "geo_observation_analysis_state",
        ["observation_id", "observation_brand_id"],
        unique=False,
    )

    op.create_table(
        "geo_platform_insight",
        sa.Column("id", FACT_ID, autoincrement=False, nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("platform_code", sa.String(length=32), nullable=False),
        sa.Column("insight_code", sa.String(length=64), nullable=False),
        sa.Column("analysis_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("content_json", JSON_VALUE, nullable=True),
        sa.Column("model_provider", sa.String(length=100), nullable=True),
        sa.Column("model_name", sa.String(length=255), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "id BETWEEN 100000000000 AND 999999999999",
            name="ck_geo_platform_insight_id_range",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'skipped')",
            name="ck_geo_platform_insight_status",
        ),
        sa.UniqueConstraint(
            "run_id",
            "platform_code",
            "insight_code",
            "analysis_version",
            name="uq_geo_platform_insight_run_platform_code_version",
        ),
    )
    op.create_index(
        "ix_geo_platform_insight_run_platform",
        "geo_platform_insight",
        ["run_id", "platform_code"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_platform_insight_run_platform", table_name="geo_platform_insight"
    )
    op.drop_table("geo_platform_insight")
    op.drop_index(
        "ix_geo_observation_analysis_state_observation_brand",
        table_name="geo_observation_analysis_state",
    )
    op.drop_index(
        "uq_geo_analysis_state_brand_analyzer",
        table_name="geo_observation_analysis_state",
    )
    op.drop_index(
        "uq_geo_analysis_state_observation_analyzer",
        table_name="geo_observation_analysis_state",
    )
    op.drop_table("geo_observation_analysis_state")
    op.drop_index(
        "ix_geo_observation_sentiment_phrase_sentiment_norm",
        table_name="geo_observation_sentiment_phrase",
    )
    op.drop_index(
        "ix_geo_observation_sentiment_phrase_brand_sentiment",
        table_name="geo_observation_sentiment_phrase",
    )
    op.drop_table("geo_observation_sentiment_phrase")
    op.drop_index(
        "ix_geo_observation_citation_domain_observation",
        table_name="geo_observation_citation",
    )
    op.drop_index(
        "ix_geo_observation_citation_source_domain_observation",
        table_name="geo_observation_citation",
    )
    op.drop_index(
        "ix_geo_observation_citation_observation_is_citation",
        table_name="geo_observation_citation",
    )
    op.drop_table("geo_observation_citation")
    op.drop_index(
        "ix_geo_observation_brand_scope_mentioned_rank",
        table_name="geo_observation_brand",
    )
    op.drop_index(
        "ix_geo_observation_brand_observation_mentioned_rank",
        table_name="geo_observation_brand",
    )
    op.drop_index(
        "ix_geo_observation_brand_scope_observation",
        table_name="geo_observation_brand",
    )
    op.drop_table("geo_observation_brand")
    op.drop_index(
        "ix_geo_run_brand_scope_run_identity", table_name="geo_run_brand_scope"
    )
    op.drop_table("geo_run_brand_scope")
    op.drop_index(
        "ix_geo_brand_identity_alias_identity_id",
        table_name="geo_brand_identity_alias",
    )
    op.drop_table("geo_brand_identity_alias")
    op.drop_index(
        "ix_geo_brand_identity_configured_brand_id", table_name="geo_brand_identity"
    )
    op.drop_index(
        "ix_geo_brand_identity_project_canonical", table_name="geo_brand_identity"
    )
    op.drop_table("geo_brand_identity")
    op.drop_index(
        "ix_geo_collection_attempt_observation_id",
        table_name="geo_collection_attempt",
    )
    op.drop_index(
        "ix_geo_collection_attempt_batch_status",
        table_name="geo_collection_attempt",
    )
    op.drop_index(
        "ix_geo_collection_attempt_observation_status_no",
        table_name="geo_collection_attempt",
    )
    op.drop_index(
        "uq_geo_collection_attempt_provider_task",
        table_name="geo_collection_attempt",
    )
    op.drop_table("geo_collection_attempt")
    op.drop_index(
        "ix_geo_observation_run_status_valid_brand", table_name="geo_observation"
    )
    op.drop_index(
        "ix_geo_observation_project_prompt_platform_collected",
        table_name="geo_observation",
    )
    op.drop_index(
        "ix_geo_observation_project_run_prompt_platform_status",
        table_name="geo_observation",
    )
    op.drop_table("geo_observation")
    op.drop_constraint(
        "ck_geo_monitor_run_fact_integrity_status",
        "geo_monitor_run",
        type_="check",
    )
    op.drop_column("geo_monitor_run", "fact_integrity_report_json")
    op.drop_column("geo_monitor_run", "fact_integrity_checked_at")
    op.drop_column("geo_monitor_run", "fact_integrity_status")
    op.drop_column("geo_monitor_run", "metric_version")
    op.drop_column("geo_monitor_run", "normalization_version")
    op.drop_column("geo_monitor_run", "fact_schema_version")
    op.drop_column("geo_monitor_run", "brand_scope_version")
    op.drop_table("geo_id_segment")
