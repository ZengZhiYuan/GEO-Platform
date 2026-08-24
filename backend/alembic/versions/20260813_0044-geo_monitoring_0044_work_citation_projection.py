"""geo_monitoring: work citation event + daily projection + run state tables.

Revision ID: geo_monitoring_0044
Revises: geo_monitoring_0043 (utc_timestamptz)
Create Date: 2026-08-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0044"
down_revision = "geo_monitoring_0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamptz_base_columns() -> list[sa.Column]:
    """新增投影表专用基列：所有审计时间戳均为 TIMESTAMPTZ。"""
    return [
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_deleted", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "geo_work_citation_event",
        *_timestamptz_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("work_id", sa.BigInteger(), nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_id", sa.BigInteger(), nullable=False),
        sa.Column("platform_code", sa.String(length=32), nullable=False),
        sa.Column("business_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stat_date", sa.Date(), nullable=False),
        sa.Column("source_collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("matched_citation_count", sa.Integer(), nullable=False),
        sa.Column("projection_version", sa.Integer(), nullable=False),
        sa.Column("source_fact_schema_version", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "work_id",
            "observation_id",
            name="uq_geo_work_citation_event_work_observation",
        ),
        sa.CheckConstraint(
            "matched_citation_count > 0",
            name="ck_geo_work_citation_event_matched_count",
        ),
        sa.CheckConstraint(
            "projection_version > 0",
            name="ck_geo_work_citation_event_projection_version",
        ),
        sa.CheckConstraint(
            "source_fact_schema_version > 0",
            name="ck_geo_work_citation_event_source_fact_version",
        ),
    )
    op.create_index(
        "ix_geo_work_citation_event_project_run",
        "geo_work_citation_event",
        ["project_id", "run_id"],
    )
    op.create_index(
        "ix_geo_work_citation_event_project_date_platform_work",
        "geo_work_citation_event",
        ["project_id", "stat_date", "platform_code", "work_id"],
    )
    op.create_index(
        "ix_geo_work_citation_event_work_date_platform_business",
        "geo_work_citation_event",
        ["work_id", "stat_date", "platform_code", "business_at"],
    )
    op.create_index(
        "ix_geo_work_citation_event_work_prompt_date",
        "geo_work_citation_event",
        ["work_id", "prompt_id", "stat_date"],
    )
    op.create_index(
        "ix_geo_work_citation_event_observation",
        "geo_work_citation_event",
        ["observation_id"],
    )

    op.create_table(
        "geo_work_citation_daily",
        *_timestamptz_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("work_id", sa.BigInteger(), nullable=False),
        sa.Column("stat_date", sa.Date(), nullable=False),
        sa.Column("platform_code", sa.String(length=32), nullable=False),
        sa.Column("citation_count", sa.Integer(), nullable=False),
        sa.Column("matched_citation_count", sa.Integer(), nullable=False),
        sa.Column("daily_citing_prompt_count", sa.Integer(), nullable=False),
        sa.Column("first_cited_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_cited_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("projection_version", sa.Integer(), nullable=False),
        sa.Column("rebuilt_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "work_id",
            "stat_date",
            "platform_code",
            name="uq_geo_work_citation_daily_work_date_platform",
        ),
        sa.CheckConstraint(
            "citation_count > 0", name="ck_geo_work_citation_daily_citation_count"
        ),
        sa.CheckConstraint(
            "matched_citation_count >= citation_count",
            name="ck_geo_work_citation_daily_matched_ge_citation",
        ),
        sa.CheckConstraint(
            "daily_citing_prompt_count > 0",
            name="ck_geo_work_citation_daily_prompt_count",
        ),
        sa.CheckConstraint(
            "first_cited_at <= last_cited_at",
            name="ck_geo_work_citation_daily_first_le_last",
        ),
    )
    op.create_index(
        "ix_geo_work_citation_daily_project_date_platform_work",
        "geo_work_citation_daily",
        ["project_id", "stat_date", "platform_code", "work_id"],
    )
    op.create_index(
        "ix_geo_work_citation_daily_work_date_platform",
        "geo_work_citation_daily",
        ["work_id", "stat_date", "platform_code"],
    )
    op.create_index(
        "ix_geo_work_citation_daily_project_platform_date",
        "geo_work_citation_daily",
        ["project_id", "platform_code", "stat_date"],
    )

    op.create_table(
        "geo_work_citation_projection_state",
        *_timestamptz_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("projection_version", sa.Integer(), nullable=False),
        sa.Column("source_fact_schema_version", sa.Integer(), nullable=True),
        sa.Column(
            "source_integrity_checked_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("project_timezone_snapshot", sa.String(length=64), nullable=False),
        sa.Column("dispatch_token", sa.String(length=32), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "attempt_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "projected_event_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "run_id", name="uq_geo_work_citation_projection_state_run"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'stale', 'failed')",
            name="ck_geo_work_citation_projection_state_status",
        ),
        sa.CheckConstraint(
            "projection_version > 0",
            name="ck_geo_work_citation_projection_state_version",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_geo_work_citation_projection_state_attempt_count",
        ),
        sa.CheckConstraint(
            "projected_event_count >= 0",
            name="ck_geo_work_citation_projection_state_projected_events",
        ),
    )
    op.create_index(
        "ix_geo_work_citation_projection_state_scan",
        "geo_work_citation_projection_state",
        ["status", "lease_until", "id"],
    )
    op.create_index(
        "ix_geo_work_citation_projection_state_project",
        "geo_work_citation_projection_state",
        ["project_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_work_citation_projection_state_project",
        table_name="geo_work_citation_projection_state",
    )
    op.drop_index(
        "ix_geo_work_citation_projection_state_scan",
        table_name="geo_work_citation_projection_state",
    )
    op.drop_table("geo_work_citation_projection_state")
    op.drop_index(
        "ix_geo_work_citation_daily_project_platform_date",
        table_name="geo_work_citation_daily",
    )
    op.drop_index(
        "ix_geo_work_citation_daily_work_date_platform",
        table_name="geo_work_citation_daily",
    )
    op.drop_index(
        "ix_geo_work_citation_daily_project_date_platform_work",
        table_name="geo_work_citation_daily",
    )
    op.drop_table("geo_work_citation_daily")
    op.drop_index(
        "ix_geo_work_citation_event_observation",
        table_name="geo_work_citation_event",
    )
    op.drop_index(
        "ix_geo_work_citation_event_work_prompt_date",
        table_name="geo_work_citation_event",
    )
    op.drop_index(
        "ix_geo_work_citation_event_work_date_platform_business",
        table_name="geo_work_citation_event",
    )
    op.drop_index(
        "ix_geo_work_citation_event_project_date_platform_work",
        table_name="geo_work_citation_event",
    )
    op.drop_index(
        "ix_geo_work_citation_event_project_run",
        table_name="geo_work_citation_event",
    )
    op.drop_table("geo_work_citation_event")
