"""Add partial index for period run selection lookups."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0025"
down_revision = "geo_monitoring_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PERIOD_RUN_SELECTION_WHERE = (
    "is_deleted = false AND completed_at IS NOT NULL "
    "AND analysis_status IN ('completed', 'partial_success')"
)
_PERIOD_RUN_SELECTION_SQLITE_WHERE = (
    "is_deleted = 0 AND completed_at IS NOT NULL "
    "AND analysis_status IN ('completed', 'partial_success')"
)


def upgrade() -> None:
    op.create_index(
        "ix_geo_monitor_run_period_selection",
        "geo_monitor_run",
        ["project_id", "completed_at", "id"],
        postgresql_ops={"completed_at": "DESC", "id": "DESC"},
        postgresql_where=sa.text(_PERIOD_RUN_SELECTION_WHERE),
        sqlite_where=sa.text(_PERIOD_RUN_SELECTION_SQLITE_WHERE),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_monitor_run_period_selection",
        table_name="geo_monitor_run",
    )
