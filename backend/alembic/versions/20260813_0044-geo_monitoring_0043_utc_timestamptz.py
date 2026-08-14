"""Convert every sc_geo time point to timestamptz with UTC runtime semantics.

The 79 legacy ``timestamp without time zone`` values were confirmed by the
operator on 2026-08-13 to be Asia/Shanghai wall-clock values.  Converting them
with ``AT TIME ZONE 'Asia/Shanghai'`` preserves their actual instant.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0043"
down_revision = "geo_generate_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TARGET_SCHEMA = "sc_geo"
HISTORICAL_STORE_TIMEZONE = "Asia/Shanghai"
LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "30min"

# 这些字段已经是 timestamptz。它们只能参与结构校验，绝不能二次解释或转换。
EXPECTED_TIMESTAMPTZ_COLUMNS: dict[str, tuple[str, ...]] = {
    "geo_agent_execution": (
        "created_at",
        "updated_at",
        "deleted_at",
        "started_at",
        "finished_at",
    ),
    "geo_ai_platform": ("created_at", "updated_at", "deleted_at"),
    "geo_brand": ("created_at", "updated_at", "deleted_at"),
    "geo_brand_alias": ("created_at", "updated_at", "deleted_at"),
    "geo_core_keyword": ("created_at", "updated_at", "deleted_at"),
    "geo_domain_source_type": (
        "created_at",
        "updated_at",
        "deleted_at",
        "classified_at",
    ),
    "geo_monitor_project": ("created_at", "updated_at", "deleted_at"),
    "geo_monitor_run": (
        "created_at",
        "updated_at",
        "deleted_at",
        "started_at",
        "finished_at",
        "completed_at",
    ),
    "geo_monitor_schedule": (
        "created_at",
        "updated_at",
        "deleted_at",
        "next_run_at",
        "last_run_at",
    ),
    "geo_monitor_schedule_execution_log": (
        "planned_fire_time",
        "actual_fire_time",
        "finished_at",
        "created_at",
        "updated_at",
        "deleted_at",
    ),
    "geo_project_draft": ("created_at", "updated_at", "deleted_at"),
    "geo_prompt": ("created_at", "updated_at", "deleted_at"),
    "geo_prompt_library": ("created_at", "updated_at", "deleted_at"),
    "geo_prompt_set": (
        "created_at",
        "updated_at",
        "deleted_at",
        "activated_at",
    ),
    "geo_provider_batch": (
        "created_at",
        "updated_at",
        "deleted_at",
        "submitted_at",
        "completed_at",
    ),
    "geo_report": ("created_at", "updated_at", "deleted_at", "completed_at"),
    # geo_generate_0007（test 分支）新增的骨架子任务表；其 8 个时间列已由该迁移
    # 建为 timestamptz，此处仅参与结构校验，绝不二次解释或转换。
    "geo_skeleton_task": (
        "created_at",
        "updated_at",
        "deleted_at",
        "dispatched_at",
        "next_dispatch_at",
        "lease_expires_at",
        "started_at",
        "completed_at",
    ),
}

# 这些字段均已由操作人确认是 Asia/Shanghai 墙上时间。
EXPECTED_TIMESTAMP_COLUMNS: dict[str, tuple[str, ...]] = {
    "geo_brand_kb_item": ("created_at", "updated_at", "deleted_at"),
    "geo_brand_kb_revision": ("created_at", "updated_at", "deleted_at"),
    "geo_brand_kb_task": (
        "created_at",
        "updated_at",
        "deleted_at",
        "completed_at",
    ),
    "geo_brand_material": (
        "created_at",
        "updated_at",
        "deleted_at",
        "parsed_at",
    ),
    "geo_collection_attempt": ("started_at", "finished_at"),
    "geo_competitor_kb": ("created_at", "updated_at", "deleted_at"),
    "geo_generate_article": (
        "created_at",
        "updated_at",
        "deleted_at",
        "generation_started_at",
        "generation_completed_at",
    ),
    "geo_id_segment": ("updated_at",),
    "geo_kb_image": ("created_at", "updated_at", "deleted_at"),
    "geo_kb_image_group": ("created_at", "updated_at", "deleted_at"),
    "geo_kb_link": ("created_at", "updated_at", "deleted_at"),
    "geo_llm_call_log": (
        "created_at",
        "updated_at",
        "deleted_at",
        "started_at",
        "finished_at",
    ),
    "geo_monitor_run": ("fact_integrity_checked_at",),
    "geo_observation": ("collected_at",),
    "geo_observation_analysis_state": ("started_at", "finished_at"),
    "geo_optimization_analysis": (
        "created_at",
        "updated_at",
        "deleted_at",
        "period_start",
        "period_end",
        "started_at",
        "completed_at",
    ),
    "geo_optimization_issue": (
        "created_at",
        "updated_at",
        "deleted_at",
        "analyzed_at",
    ),
    "geo_report": ("period_start", "period_end"),
    "geo_skeleton_analysis_run": (
        "created_at",
        "updated_at",
        "deleted_at",
        "window_start",
        "window_end",
        "started_at",
        "completed_at",
    ),
    "geo_skeleton_article_guide": ("created_at", "updated_at", "deleted_at"),
    "geo_skeleton_url_classification": (
        "created_at",
        "updated_at",
        "deleted_at",
    ),
    "geo_tracked_work": (
        "created_at",
        "updated_at",
        "deleted_at",
        "published_at",
        "last_checked_at",
        "next_check_at",
    ),
    "geo_tracked_work_url_alias": (
        "created_at",
        "updated_at",
        "deleted_at",
        "discovered_at",
    ),
}

# 34 个 BaseModel 派生表各有 created_at / updated_at，共 68 个现有 now() 默认值。
AUDIT_TABLES = (
    "geo_agent_execution",
    "geo_ai_platform",
    "geo_brand",
    "geo_brand_alias",
    "geo_brand_kb_item",
    "geo_brand_kb_revision",
    "geo_brand_kb_task",
    "geo_brand_material",
    "geo_competitor_kb",
    "geo_core_keyword",
    "geo_domain_source_type",
    "geo_generate_article",
    "geo_kb_image",
    "geo_kb_image_group",
    "geo_kb_link",
    "geo_llm_call_log",
    "geo_monitor_project",
    "geo_monitor_run",
    "geo_monitor_schedule",
    "geo_monitor_schedule_execution_log",
    "geo_optimization_analysis",
    "geo_optimization_issue",
    "geo_project_draft",
    "geo_prompt",
    "geo_prompt_library",
    "geo_prompt_set",
    "geo_provider_batch",
    "geo_report",
    "geo_skeleton_analysis_run",
    "geo_skeleton_article_guide",
    "geo_skeleton_task",
    "geo_skeleton_url_classification",
    "geo_tracked_work",
    "geo_tracked_work_url_alias",
)


def _quote_identifier(value: str) -> str:
    return f'"{value.replace(chr(34), chr(34) * 2)}"'


def _quote_literal(value: str) -> str:
    return f"'{value.replace(chr(39), chr(39) * 2)}'"


def _expected_columns(columns: dict[str, tuple[str, ...]]) -> set[tuple[str, str]]:
    return {(table, column) for table, names in columns.items() for column in names}


def _actual_columns(connection, *, udt_name: str) -> set[tuple[str, str]]:
    rows = connection.execute(
        sa.text(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = :table_schema
              AND udt_name = :udt_name
            ORDER BY table_name, ordinal_position
            """
        ),
        {"table_schema": TARGET_SCHEMA, "udt_name": udt_name},
    ).fetchall()
    return {(str(table_name), str(column_name)) for table_name, column_name in rows}


def _validate_target(connection) -> None:
    current_schema = connection.execute(sa.text("SELECT current_schema()")).scalar_one()
    if current_schema != TARGET_SCHEMA:
        raise RuntimeError(
            "geo_monitoring_0043 requires search_path to select "
            f"{TARGET_SCHEMA!r}, got current_schema={current_schema!r}"
        )

    expected_timestamptz = _expected_columns(EXPECTED_TIMESTAMPTZ_COLUMNS)
    expected_timestamp = _expected_columns(EXPECTED_TIMESTAMP_COLUMNS)
    actual_timestamptz = _actual_columns(connection, udt_name="timestamptz")
    actual_timestamp = _actual_columns(connection, udt_name="timestamp")
    if actual_timestamptz != expected_timestamptz or actual_timestamp != expected_timestamp:
        raise RuntimeError(
            "geo_monitoring_0043 schema precheck failed: expected 71 timestamptz "
            "columns and 79 timestamp columns in sc_geo; restore the production "
            "baseline and investigate schema drift before retrying"
        )


def _alter_timestamp_to_timestamptz(table_name: str, column_name: str) -> None:
    qualified_table = ".".join(
        (_quote_identifier(TARGET_SCHEMA), _quote_identifier(table_name))
    )
    quoted_column = _quote_identifier(column_name)
    op.execute(
        sa.text(
            f"ALTER TABLE {qualified_table} ALTER COLUMN {quoted_column} "
            "TYPE TIMESTAMP WITH TIME ZONE "
            f"USING {quoted_column} AT TIME ZONE "
            f"{_quote_literal(HISTORICAL_STORE_TIMEZONE)}"
        )
    )


def _set_audit_defaults() -> None:
    for table_name in AUDIT_TABLES:
        qualified_table = ".".join(
            (_quote_identifier(TARGET_SCHEMA), _quote_identifier(table_name))
        )
        for column_name in ("created_at", "updated_at"):
            op.execute(
                sa.text(
                    f"ALTER TABLE {qualified_table} ALTER COLUMN "
                    f"{_quote_identifier(column_name)} "
                    "SET DEFAULT CURRENT_TIMESTAMP"
                )
            )


def upgrade() -> None:
    migration_context = op.get_context()
    if migration_context.dialect.name != "postgresql":
        raise RuntimeError("geo_monitoring_0043 supports PostgreSQL only")

    if migration_context.as_sql:
        migration_context.impl.static_output(
            "-- geo_monitoring_0043 precheck requires online execution against sc_geo"
        )
    else:
        _validate_target(op.get_bind())
        op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        op.execute(sa.text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))

    for table_name, columns in EXPECTED_TIMESTAMP_COLUMNS.items():
        for column_name in columns:
            _alter_timestamp_to_timestamptz(table_name, column_name)
    _set_audit_defaults()

    if not migration_context.as_sql:
        actual_timestamptz = _actual_columns(op.get_bind(), udt_name="timestamptz")
        actual_timestamp = _actual_columns(op.get_bind(), udt_name="timestamp")
        expected_all = _expected_columns(EXPECTED_TIMESTAMPTZ_COLUMNS) | _expected_columns(
            EXPECTED_TIMESTAMP_COLUMNS
        )
        if actual_timestamptz != expected_all or actual_timestamp:
            raise RuntimeError(
                "geo_monitoring_0043 schema postcheck failed: expected 150 "
                "timestamptz columns and no timestamp columns in sc_geo"
            )


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0043 has no automatic downgrade; restore the verified "
        "database backup/PITR point to avoid reinterpreting timestamps"
    )
