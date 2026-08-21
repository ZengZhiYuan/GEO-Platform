"""geo_monitoring: tracked work author column.

Revision ID: geo_monitoring_0047
Revises: geo_monitoring_0046
Create Date: 2026-08-20

- geo_tracked_work 新增 author VARCHAR(255) NULL：作品上传模板「作者」列入库字段。
- 不修改现有数据，不新增索引。
- downgrade 直接删除列。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0047"
down_revision = "geo_monitoring_0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_tracked_work") as batch_op:
            batch_op.add_column(
                sa.Column("author", sa.String(length=255), nullable=True)
            )
    else:
        op.add_column(
            "geo_tracked_work",
            sa.Column("author", sa.String(length=255), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_tracked_work") as batch_op:
            batch_op.drop_column("author")
    else:
        op.drop_column("geo_tracked_work", "author")
