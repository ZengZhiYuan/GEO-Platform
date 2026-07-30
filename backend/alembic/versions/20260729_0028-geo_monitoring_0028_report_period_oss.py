"""geo_report: periodic report types + OSS-only storage columns.

Revision ID: geo_monitoring_0028
Revises: geo_monitoring_0027
Create Date: 2026-07-29

变更：
- 新增 report_type / period_start / period_end / oss_id 字段。
- run_id、relative_storage_path 改为可空（周期报告 run_id 为空，OSS-only 报告无本地路径）。
- 历史 geo_report 回填 report_type='single_run'。
- 新增 report_type 检查约束与周期唯一约束。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0028"
down_revision = "geo_monitoring_0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 新增列
    op.add_column(
        "geo_report",
        sa.Column(
            "report_type",
            sa.String(length=20),
            server_default="single_run",
            nullable=False,
        ),
    )
    op.add_column("geo_report", sa.Column("period_start", sa.DateTime(), nullable=True))
    op.add_column("geo_report", sa.Column("period_end", sa.DateTime(), nullable=True))
    op.add_column("geo_report", sa.Column("oss_id", sa.String(length=128), nullable=True))

    # 显式回填历史数据（server_default 已覆盖，双保险）
    op.execute("UPDATE geo_report SET report_type = 'single_run' WHERE report_type IS NULL")

    # 放宽可空：周期报告 run_id 为空，OSS-only 报告无本地路径
    op.alter_column(
        "geo_report",
        "run_id",
        existing_type=sa.BigInteger(),
        nullable=True,
    )
    op.alter_column(
        "geo_report",
        "relative_storage_path",
        existing_type=sa.String(length=500),
        nullable=True,
    )

    op.create_check_constraint(
        "ck_geo_report_report_type",
        "geo_report",
        "report_type IN ('single_run', 'weekly', 'monthly', 'quarterly', 'yearly')",
    )
    # 报告类型组合契约：single_run 必须 run_id 非空且周期为空；
    # 周期报告必须 run_id 为空、周期非空、format='pdf'。
    op.create_check_constraint(
        "ck_geo_report_type_combo",
        "geo_report",
        "((report_type = 'single_run' AND run_id IS NOT NULL "
        "AND period_start IS NULL AND period_end IS NULL) "
        "OR (report_type IN ('weekly','monthly','quarterly','yearly') "
        "AND run_id IS NULL AND period_start IS NOT NULL "
        "AND period_end IS NOT NULL AND format = 'pdf'))",
    )
    # 周期唯一键：single_run 周期字段为 NULL，在 PG/SQLite 中均不参与唯一（NULL 不冲突），
    # 故该约束只对周期报告生效；软删除行仍占用此键（不排除 is_deleted）。
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        ["project_id", "report_type", "period_start", "period_end", "format"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.drop_constraint("ck_geo_report_type_combo", "geo_report", type_="check")
    op.drop_constraint("ck_geo_report_report_type", "geo_report", type_="check")
    op.alter_column(
        "geo_report",
        "relative_storage_path",
        existing_type=sa.String(length=500),
        nullable=False,
    )
    op.alter_column(
        "geo_report",
        "run_id",
        existing_type=sa.BigInteger(),
        nullable=False,
    )
    op.drop_column("geo_report", "oss_id")
    op.drop_column("geo_report", "period_end")
    op.drop_column("geo_report", "period_start")
    op.drop_column("geo_report", "report_type")
