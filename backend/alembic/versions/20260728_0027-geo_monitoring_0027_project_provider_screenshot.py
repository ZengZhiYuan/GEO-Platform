"""Add nullable provider_screenshot to geo_monitor_project."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0027"
down_revision = "geo_monitoring_0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_monitor_project",
        sa.Column("provider_screenshot", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_monitor_project", "provider_screenshot")
