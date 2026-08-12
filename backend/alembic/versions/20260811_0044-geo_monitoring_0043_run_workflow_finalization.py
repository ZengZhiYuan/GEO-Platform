"""geo_monitoring: persist run workflow finalization and citation tracking.

Revision ID: geo_monitoring_0043
Revises: geo_monitoring_0042
Create Date: 2026-08-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0043"
down_revision = "geo_monitoring_0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_monitor_run",
        sa.Column("workflow_finalized_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column(
            "citation_tracking_status",
            sa.String(length=30),
            nullable=False,
            server_default="skipped",
        ),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("citation_tracking_started_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("citation_tracking_finished_at", sa.DateTime(), nullable=True),
    )
    with op.batch_alter_table("geo_monitor_run") as batch_op:
        batch_op.create_check_constraint(
            "ck_geo_monitor_run_citation_tracking_status",
            "citation_tracking_status IN "
            "('pending','running','completed','failed','skipped')",
        )
        batch_op.alter_column(
            "citation_tracking_status",
            existing_type=sa.String(length=30),
            server_default="pending",
        )


def downgrade() -> None:
    with op.batch_alter_table("geo_monitor_run") as batch_op:
        batch_op.drop_constraint(
            "ck_geo_monitor_run_citation_tracking_status", type_="check"
        )
    op.drop_column("geo_monitor_run", "citation_tracking_finished_at")
    op.drop_column("geo_monitor_run", "citation_tracking_started_at")
    op.drop_column("geo_monitor_run", "citation_tracking_status")
    op.drop_column("geo_monitor_run", "workflow_finalized_at")
