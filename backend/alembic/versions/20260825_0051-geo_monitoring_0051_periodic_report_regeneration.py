"""geo_monitoring: 周期报告强制再生版本链（generation_no / supersedes_report_id）。

Revision ID: geo_monitoring_0051
Revises: geo_monitoring_0050
Create Date: 2026-08-25

为 ``geo_report`` 引入同逻辑周期内的版本化：

1. ``generation_no``（integer，非空，默认 1）：同一逻辑周期报告
   （project_id + report_type + period_start + period_end + format +
   template_code）内的版本号；历史行全部回填为 1。
2. ``supersedes_report_id``（bigint，可空，自引用 ``geo_report.id``）：
   本版本直接重生成自的上一版本；第一代为 NULL。
3. 周期唯一约束 ``uq_geo_report_period`` 加入 ``generation_no``：同逻辑
   周期可并存多个版本，但同版本重复仍被拦截。
4. 新增 ``generation_no >= 1`` 检查约束。

single_run 报告的周期字段为 NULL，沿用数据库现有的 NULL 唯一性语义，
不因此改变其创建行为。升级不触碰报告文件与 OSS 对象。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0051"
down_revision = "geo_monitoring_0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_PERIOD_UNIQUE_COLUMNS = [
    "project_id",
    "report_type",
    "period_start",
    "period_end",
    "format",
    "template_code",
]


def _dialect_name() -> str:
    return op.get_bind().dialect.name


def _upgrade_postgresql() -> None:
    # 1) generation_no：先加可空 + 服务端默认 1，回填历史行后收紧为非空。
    #    server_default 保留，与 ORM 默认值（1）一致，手工 SQL 插入也不会漏填。
    op.add_column(
        "geo_report",
        sa.Column(
            "generation_no",
            sa.Integer(),
            server_default="1",
            nullable=True,
        ),
    )
    op.execute("UPDATE geo_report SET generation_no = 1 WHERE generation_no IS NULL")
    op.alter_column("geo_report", "generation_no", nullable=False)

    # 2) supersedes_report_id：可空自引用外键 + 索引（显式命名便于 downgrade）
    op.add_column(
        "geo_report",
        sa.Column("supersedes_report_id", sa.BigInteger(), nullable=True),
    )
    op.create_foreign_key(
        "fk_geo_report_supersedes_report",
        "geo_report",
        "geo_report",
        ["supersedes_report_id"],
        ["id"],
    )
    op.create_index(
        "ix_geo_report_supersedes", "geo_report", ["supersedes_report_id"]
    )

    # 3) 周期唯一约束加入 generation_no：先删旧约束再建同名新约束
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        [*_PERIOD_UNIQUE_COLUMNS, "generation_no"],
    )

    # 4) 版本号下限检查约束
    op.create_check_constraint(
        "ck_geo_report_generation_no", "geo_report", "generation_no >= 1"
    )


def _downgrade_postgresql() -> None:
    op.drop_constraint(
        "ck_geo_report_generation_no", "geo_report", type_="check"
    )
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.create_unique_constraint(
        "uq_geo_report_period", "geo_report", _PERIOD_UNIQUE_COLUMNS
    )
    op.drop_index("ix_geo_report_supersedes", table_name="geo_report")
    op.drop_constraint(
        "fk_geo_report_supersedes_report", "geo_report", type_="foreignkey"
    )
    op.drop_column("geo_report", "supersedes_report_id")
    op.drop_column("geo_report", "generation_no")


def _upgrade_sqlite() -> None:
    # SQLite 不支持直接 add column + 外键/约束 DDL，用 batch 模式重建表。
    # 列带服务端默认值 1：ADD COLUMN 时历史行自动填默认，无需显式回填。
    with op.batch_alter_table("geo_report") as batch_op:
        batch_op.add_column(
            sa.Column(
                "generation_no",
                sa.Integer(),
                server_default="1",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("supersedes_report_id", sa.BigInteger(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_geo_report_supersedes_report",
            "geo_report",
            ["supersedes_report_id"],
            ["id"],
        )
        batch_op.create_index(
            "ix_geo_report_supersedes", ["supersedes_report_id"]
        )
        batch_op.drop_constraint("uq_geo_report_period", type_="unique")
        batch_op.create_unique_constraint(
            "uq_geo_report_period",
            [*_PERIOD_UNIQUE_COLUMNS, "generation_no"],
        )
        batch_op.create_check_constraint(
            "ck_geo_report_generation_no", "generation_no >= 1"
        )


def _downgrade_sqlite() -> None:
    with op.batch_alter_table("geo_report") as batch_op:
        batch_op.drop_constraint(
            "ck_geo_report_generation_no", type_="check"
        )
        batch_op.drop_constraint("uq_geo_report_period", type_="unique")
        batch_op.create_unique_constraint(
            "uq_geo_report_period", _PERIOD_UNIQUE_COLUMNS
        )
        batch_op.drop_index("ix_geo_report_supersedes")
        batch_op.drop_constraint(
            "fk_geo_report_supersedes_report", type_="foreignkey"
        )
        batch_op.drop_column("supersedes_report_id")
        batch_op.drop_column("generation_no")


def upgrade() -> None:
    if _dialect_name() == "postgresql":
        _upgrade_postgresql()
        return
    _upgrade_sqlite()


def downgrade() -> None:
    if _dialect_name() == "postgresql":
        _downgrade_postgresql()
        return
    _downgrade_sqlite()
