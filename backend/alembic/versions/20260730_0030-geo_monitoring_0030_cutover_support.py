"""Cutover support: eligible MonitorRun partial index only.

Revision ID: geo_monitoring_0030
Revises: geo_monitoring_0029
Create Date: 2026-07-30

非破坏：
- 仅补充 ``ix_geo_monitor_run_fact_eligible``（设计 §14.1）
- 不 drop/rename 旧表或旧列，不新增外键，不创建 0031
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0030"
down_revision = "geo_monitoring_0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_geo_monitor_run_fact_eligible",
        "geo_monitor_run",
        ["project_id", "completed_at", "id"],
        unique=False,
        postgresql_where=sa.text(
            "is_deleted = false "
            "AND status IN ('completed', 'partial_success') "
            "AND analysis_status IN ('completed', 'partial_success') "
            "AND fact_integrity_status = 'passed' "
            "AND completed_at IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "is_deleted = 0 "
            "AND status IN ('completed', 'partial_success') "
            "AND analysis_status IN ('completed', 'partial_success') "
            "AND fact_integrity_status = 'passed' "
            "AND completed_at IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_monitor_run_fact_eligible",
        table_name="geo_monitor_run",
    )
