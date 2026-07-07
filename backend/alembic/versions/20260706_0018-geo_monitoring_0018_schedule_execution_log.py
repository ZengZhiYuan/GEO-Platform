"""Add schedule execution log table."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

try:
    from sqlalchemy.dialects import postgresql
except ImportError:  # pragma: no cover
    postgresql = None

revision = "geo_monitoring_0018"
down_revision = "geo_monitoring_0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.TypeEngine:
    if op.get_context().dialect.name == "postgresql" and postgresql is not None:
        return postgresql.JSONB()
    return sa.JSON()


def upgrade() -> None:
    op.create_table(
        "geo_monitor_schedule_execution_log",
        sa.Column("schedule_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("planned_fire_time", sa.DateTime(), nullable=False),
        sa.Column("actual_fire_time", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="started", nullable=False),
        sa.Column("skip_reason", sa.String(length=64), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column("blocking_run_id", sa.BigInteger(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("details_json", _json_type(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "status IN ('started', 'success', 'skipped', 'failed')",
            name="ck_geo_schedule_execution_log_status",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["geo_monitor_project.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["geo_monitor_run.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["schedule_id"],
            ["geo_monitor_schedule.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_geo_schedule_execution_log_idempotency_key",
        ),
    )
    op.create_index(
        "ix_geo_schedule_execution_log_project_planned",
        "geo_monitor_schedule_execution_log",
        ["project_id", "planned_fire_time"],
    )
    op.create_index(
        "ix_geo_schedule_execution_log_schedule_planned",
        "geo_monitor_schedule_execution_log",
        ["schedule_id", "planned_fire_time"],
    )
    op.create_index(
        "ix_geo_schedule_execution_log_status",
        "geo_monitor_schedule_execution_log",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_schedule_execution_log_status",
        table_name="geo_monitor_schedule_execution_log",
    )
    op.drop_index(
        "ix_geo_schedule_execution_log_schedule_planned",
        table_name="geo_monitor_schedule_execution_log",
    )
    op.drop_index(
        "ix_geo_schedule_execution_log_project_planned",
        table_name="geo_monitor_schedule_execution_log",
    )
    op.drop_table("geo_monitor_schedule_execution_log")
