"""geo_monitoring: 删除无消费者的报告投影及历史行动项残留。

Revision ID: geo_monitoring_0050
Revises: geo_monitoring_0049
Create Date: 2026-08-24

``geo_report_generation_projection`` 已不被报告或其他生产链路读取，
生成域同步写入也随本变更删除。``geo_report_operational_action`` 已在
正式 0048 迁移中移除；这里使用 IF EXISTS 清理曾应用早期草稿迁移的历史实例。

升级会永久删除投影与历史行动项数据。降级只恢复 0049 基线所拥有的投影表结构；
不会恢复已删除的数据或不属于该基线的行动项表。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0050"
down_revision = "geo_monitoring_0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_BASE_COLUMNS = (
    sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    ),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False
    ),
    sa.Column("tenant_id", sa.BigInteger(), nullable=True),
    sa.Column("created_by", sa.BigInteger(), nullable=True),
    sa.Column("updated_by", sa.BigInteger(), nullable=True),
)


def upgrade() -> None:
    op.drop_table("geo_report_generation_projection")
    # 0048 的正式版本从未建此表；仅兼容清理早期草稿迁移产生的遗留表。
    op.execute("DROP TABLE IF EXISTS geo_report_operational_action")


def downgrade() -> None:
    op.create_table(
        "geo_report_generation_projection",
        *_BASE_COLUMNS,
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("source_status", sa.String(length=32), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("snapshot_json", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "source_type",
            "source_id",
            name="uq_geo_report_generation_projection_source",
        ),
        sa.CheckConstraint(
            "source_type IN ('optimization_analysis', 'article')",
            name="ck_geo_report_generation_projection_source_type",
        ),
    )
    op.create_index(
        "ix_geo_report_generation_projection_project_type",
        "geo_report_generation_projection",
        ["project_id", "source_type"],
    )
    op.create_index(
        "ix_geo_report_generation_projection_tenant",
        "geo_report_generation_projection",
        ["tenant_id"],
    )
