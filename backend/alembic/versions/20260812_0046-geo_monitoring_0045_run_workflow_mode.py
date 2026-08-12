"""geo_monitoring: persist immutable Run workflow mode.

Revision ID: geo_monitoring_0045
Revises: geo_monitoring_0044
Create Date: 2026-08-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0045"
down_revision = "geo_monitoring_0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("geo_monitor_run") as batch_op:
        batch_op.add_column(
            sa.Column(
                "workflow_mode",
                sa.String(length=30),
                nullable=False,
                server_default="full",
            )
        )
        batch_op.create_check_constraint(
            "ck_geo_monitor_run_workflow_mode",
            "workflow_mode IN ('full', 'collection_only')",
        )


def downgrade() -> None:
    with op.batch_alter_table("geo_monitor_run") as batch_op:
        batch_op.drop_constraint(
            "ck_geo_monitor_run_workflow_mode", type_="check"
        )
        batch_op.drop_column("workflow_mode")
