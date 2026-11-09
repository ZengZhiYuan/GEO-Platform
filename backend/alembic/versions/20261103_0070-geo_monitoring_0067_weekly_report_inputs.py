"""geo_monitoring: 周报运营复盘输入表与报告扩展快照列。

Revision ID: geo_monitoring_0067
Revises: geo_monitoring_0066
Create Date: 2026-11-03

- 新增 ``geo_weekly_report_input``：项目 × 自然周的已确认运营材料，追加修订，
  同项目同周唯一 ``(period_start, period_end, revision_no)`` 与
  ``(period_start, period_end, submission_key)``；
- ``geo_report`` 新增两个可空列：``report_weekly_operations_snapshot``（第 4～6 章
  冻结事实与可渲染 sections 的整包快照）与 ``report_weekly_operations_hash``
  （整包规范 JSON SHA-256）。

旧报告两列保持 NULL，不回填；应用回滚到旧版本时新列被忽略，默认不 downgrade
数据库。downgrade 只删除本迁移新增对象，不触碰已上传的报告产物。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_monitoring_0067"
down_revision = "geo_monitoring_0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "geo_weekly_report_input"
# PostgreSQL 使用 JSONB；SQLite（本地/测试在线迁移）回退为通用 JSON。
_PAYLOAD_TYPE = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("submission_key", sa.String(length=128), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("payload", _PAYLOAD_TYPE, nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["geo_monitor_project.id"],
            name="fk_geo_weekly_report_input_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "period_start",
            "period_end",
            "revision_no",
            name="uq_geo_weekly_report_input_project_period_revision",
        ),
        sa.UniqueConstraint(
            "project_id",
            "period_start",
            "period_end",
            "submission_key",
            name="uq_geo_weekly_report_input_project_period_submission",
        ),
        sa.CheckConstraint(
            "period_start < period_end",
            name="ck_geo_weekly_report_input_period_order",
        ),
        sa.CheckConstraint(
            "revision_no >= 1",
            name="ck_geo_weekly_report_input_revision_no",
        ),
        sa.CheckConstraint(
            "base_revision >= 0 AND base_revision < revision_no",
            name="ck_geo_weekly_report_input_base_revision",
        ),
        sa.CheckConstraint(
            "schema_version >= 1",
            name="ck_geo_weekly_report_input_schema_version",
        ),
    )
    op.create_index(
        "ix_geo_weekly_report_input_project_period_revision",
        TABLE_NAME,
        ["project_id", "period_start", "period_end", "revision_no"],
    )
    op.create_index(
        "ix_geo_weekly_report_input_project_confirmed",
        TABLE_NAME,
        ["project_id", "confirmed_at"],
    )
    op.add_column(
        "geo_report",
        sa.Column("report_weekly_operations_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column(
            "report_weekly_operations_hash", sa.String(length=64), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("geo_report", "report_weekly_operations_hash")
    op.drop_column("geo_report", "report_weekly_operations_snapshot")
    op.drop_index(
        "ix_geo_weekly_report_input_project_confirmed", table_name=TABLE_NAME
    )
    op.drop_index(
        "ix_geo_weekly_report_input_project_period_revision", table_name=TABLE_NAME
    )
    op.drop_table(TABLE_NAME)
