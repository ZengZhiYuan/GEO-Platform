"""geo_monitoring: work/project projection control state tables + run state dispatched.

Revision ID: geo_monitoring_0045
Revises: geo_monitoring_0044 (work_citation_projection)
Create Date: 2026-08-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0045"
down_revision = "geo_monitoring_0044"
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
    # RunState 支持 dispatched 与下次可认领时间（重试门禁）
    op.add_column(
        "geo_work_citation_projection_state",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_constraint(
        "ck_geo_work_citation_projection_state_status",
        "geo_work_citation_projection_state",
        type_="check",
    )
    op.create_check_constraint(
        "ck_geo_work_citation_projection_state_status",
        "geo_work_citation_projection_state",
        "status IN ('pending', 'dispatched', 'running', 'completed', 'stale', 'failed')",
    )

    # 作品级投影状态表：一行一件作品当前最新一代投影/清理请求
    op.create_table(
        "geo_work_citation_work_projection_state",
        *_timestamptz_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "work_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_tracked_work.id"),
            nullable=False,
        ),
        sa.Column("operation", sa.String(length=20), nullable=False),
        sa.Column("request_reason", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("requested_generation", sa.Integer(), nullable=False),
        sa.Column(
            "completed_generation", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("window_start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("projection_version", sa.Integer(), nullable=False),
        sa.Column(
            "dispatch_not_before", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("dispatch_token", sa.String(length=32), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "attempt_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "projected_event_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("coverage_start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_generation_snapshot", sa.Integer(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.UniqueConstraint(
            "work_id", name="uq_geo_work_citation_work_projection_state_work"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'dispatched', 'running', 'completed', 'stale', 'failed')",
            name="ck_geo_work_citation_work_projection_state_status",
        ),
        sa.CheckConstraint(
            "requested_generation >= 1",
            name="ck_geo_work_citation_work_projection_state_requested_generation",
        ),
        sa.CheckConstraint(
            "completed_generation >= 0",
            name="ck_geo_work_citation_work_projection_state_completed_generation",
        ),
        sa.CheckConstraint(
            "completed_generation <= requested_generation",
            name="ck_geo_work_citation_work_projection_state_completed_le_req",
        ),
        sa.CheckConstraint(
            "operation IN ('rebuild', 'purge')",
            name="ck_geo_work_citation_work_projection_state_operation",
        ),
        sa.CheckConstraint(
            "operation = 'purge' OR window_start_at < requested_at",
            name="ck_geo_work_citation_work_projection_state_window",
        ),
        sa.CheckConstraint(
            "priority IN (1, 2, 3)",
            name="ck_geo_work_citation_work_projection_state_priority",
        ),
    )
    op.create_index(
        "ix_geo_work_citation_work_projection_state_scan",
        "geo_work_citation_work_projection_state",
        ["status", "priority", "next_retry_at", "requested_at"],
    )
    op.create_index(
        "ix_geo_work_citation_work_projection_state_lease",
        "geo_work_citation_work_projection_state",
        ["lease_until"],
        postgresql_where=sa.text("status IN ('dispatched', 'running')"),
    )
    op.create_index(
        "ix_geo_work_citation_work_projection_state_project_status",
        "geo_work_citation_work_projection_state",
        ["project_id", "status", "requested_at"],
    )

    # 项目级投影控制状态表：一项目一行
    op.create_table(
        "geo_work_citation_project_projection_state",
        *_timestamptz_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "source_generation", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "run_barrier_active",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("run_barrier_run_state_id", sa.BigInteger(), nullable=True),
        sa.Column("run_barrier_token", sa.String(length=32), nullable=True),
        sa.Column(
            "run_barrier_lease_until", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("last_maintenance_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("maintenance_token", sa.String(length=32), nullable=True),
        sa.Column(
            "maintenance_lease_until", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "run_cursor_completed_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("run_cursor_id", sa.BigInteger(), nullable=True),
        sa.Column("work_cursor_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "reconcile_watermark_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.UniqueConstraint(
            "project_id",
            name="uq_geo_work_citation_project_projection_state_project",
        ),
    )

    # 首次 URL 检查轻量候选部分索引：尚未完成过首次检查的作品到期扫描
    op.create_index(
        "ix_geo_tracked_work_first_check_due",
        "geo_tracked_work",
        ["next_check_at", "id"],
        postgresql_where=sa.text(
            "is_deleted = false AND last_checked_at IS NULL"
        ),
        sqlite_where=sa.text("is_deleted = 0 AND last_checked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_tracked_work_first_check_due", table_name="geo_tracked_work"
    )
    op.drop_table("geo_work_citation_project_projection_state")
    op.drop_index(
        "ix_geo_work_citation_work_projection_state_project_status",
        table_name="geo_work_citation_work_projection_state",
    )
    op.drop_index(
        "ix_geo_work_citation_work_projection_state_lease",
        table_name="geo_work_citation_work_projection_state",
    )
    op.drop_index(
        "ix_geo_work_citation_work_projection_state_scan",
        table_name="geo_work_citation_work_projection_state",
    )
    op.drop_table("geo_work_citation_work_projection_state")
    op.drop_constraint(
        "ck_geo_work_citation_projection_state_status",
        "geo_work_citation_projection_state",
        type_="check",
    )
    op.create_check_constraint(
        "ck_geo_work_citation_projection_state_status",
        "geo_work_citation_projection_state",
        "status IN ('pending', 'running', 'completed', 'stale', 'failed')",
    )
    op.drop_column("geo_work_citation_projection_state", "next_retry_at")
