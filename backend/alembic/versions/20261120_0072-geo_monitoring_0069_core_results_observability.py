"""geo_monitoring: 核心业务结果监控关联与业务证据字段。

Revision ID: geo_monitoring_0069
Revises: geo_monitoring_0068
Create Date: 2026-11-20

- ``geo_schedule_execution_log`` 新增业务结果证据列：新执行日志由运行时写入
  ``business_status='pending'``，旧日志保持 NULL，观测层据此区分历史未知与
  新任务处理中；同时增加 ``planned_fire_time`` 单列索引供时间窗聚合。
- ``geo_report`` / ``geo_optimization_analysis`` / ``geo_skeleton_analysis_run``
  新增 nullable ``schedule_execution_log_id`` 与索引，把计划批次创建的子业务
  对象关联到唯一执行日志；旧数据不 backfill，保持历史未知。
- 不建立新表、不复制状态机，不修改既有业务状态列。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_monitoring_0069"
down_revision = "geo_monitoring_0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXECUTION_LOG = "geo_schedule_execution_log"
REPORT = "geo_report"
OPTIMIZATION = "geo_optimization_analysis"
SKELETON = "geo_skeleton_analysis_run"

JSON_VALUE = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.add_column(
        EXECUTION_LOG, sa.Column("business_status", sa.String(20), nullable=True)
    )
    op.add_column(
        EXECUTION_LOG,
        sa.Column("business_finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        EXECUTION_LOG,
        sa.Column("business_expected_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        EXECUTION_LOG,
        sa.Column("business_error_code", sa.String(64), nullable=True),
    )
    op.add_column(
        EXECUTION_LOG, sa.Column("business_detail", JSON_VALUE, nullable=True)
    )
    op.create_index(
        "ix_geo_schedule_execution_log_planned_fire_time",
        EXECUTION_LOG,
        ["planned_fire_time"],
    )

    for table in (REPORT, OPTIMIZATION, SKELETON):
        op.add_column(
            table,
            sa.Column("schedule_execution_log_id", sa.BigInteger(), nullable=True),
        )
    op.create_index(
        "ix_geo_report_schedule_execution_log",
        REPORT,
        ["schedule_execution_log_id"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_schedule_execution_log",
        OPTIMIZATION,
        ["schedule_execution_log_id"],
    )
    op.create_index(
        "ix_geo_skeleton_analysis_run_schedule_execution_log",
        SKELETON,
        ["schedule_execution_log_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_analysis_run_schedule_execution_log", table_name=SKELETON
    )
    op.drop_index(
        "ix_geo_optimization_analysis_schedule_execution_log", table_name=OPTIMIZATION
    )
    op.drop_index(
        "ix_geo_report_schedule_execution_log", table_name=REPORT
    )
    for table in (SKELETON, OPTIMIZATION, REPORT):
        op.drop_column(table, "schedule_execution_log_id")

    op.drop_index(
        "ix_geo_schedule_execution_log_planned_fire_time",
        table_name=EXECUTION_LOG,
    )
    for column in (
        "business_detail",
        "business_error_code",
        "business_expected_count",
        "business_finished_at",
        "business_status",
    ):
        op.drop_column(EXECUTION_LOG, column)
