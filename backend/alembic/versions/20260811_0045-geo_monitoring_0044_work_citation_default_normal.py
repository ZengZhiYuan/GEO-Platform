"""geo_monitoring: default new tracked works to normal.

Revision ID: geo_monitoring_0044
Revises: geo_monitoring_0043
Create Date: 2026-08-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0044"
down_revision = "geo_monitoring_0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("geo_tracked_work") as batch_op:
        batch_op.alter_column(
            "link_status",
            existing_type=sa.String(length=20),
            existing_nullable=False,
            server_default="normal",
        )


def downgrade() -> None:
    with op.batch_alter_table("geo_tracked_work") as batch_op:
        batch_op.alter_column(
            "link_status",
            existing_type=sa.String(length=20),
            existing_nullable=False,
            server_default="checking",
        )
