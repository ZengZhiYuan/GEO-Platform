"""geo_monitoring: tracked work title from VARCHAR(255) to TEXT.

Revision ID: geo_monitoring_0046
Revises: geo_monitoring_0045
Create Date: 2026-08-18

- geo_tracked_work.title 由 VARCHAR(255) 放宽为 TEXT：作品引用导入/手工创建
  不再限制标题字符数（应用层 TrackedWorkCreateInput 同步取消 max_length）。
- 不修改现有数据，不新增表或索引。
- downgrade 恢复 VARCHAR(255) 前先检查是否已存在超长标题；存在则显式失败，
  禁止静默截断。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0046"
down_revision = "geo_monitoring_0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _alter_title_column(*, to_text: bool) -> None:
    """SQLite 必须用 batch_alter_table 重建表；PostgreSQL 直接 alter_column。"""
    target_type = sa.Text() if to_text else sa.String(length=255)
    existing_type = sa.String(length=255) if to_text else sa.Text()
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_tracked_work") as batch_op:
            batch_op.alter_column(
                "title",
                existing_type=existing_type,
                type_=target_type,
                existing_nullable=False,
                nullable=False,
            )
    else:
        op.alter_column(
            "geo_tracked_work",
            "title",
            existing_type=existing_type,
            type_=target_type,
            existing_nullable=False,
            nullable=False,
        )


def upgrade() -> None:
    _alter_title_column(to_text=True)


def downgrade() -> None:
    context = op.get_context()
    if context.as_sql:
        # offline --sql 不读表数据，回退 DDL 交由联机执行时再守卫
        context.impl.static_output(
            "-- geo_monitoring_0046 downgrade guard skipped in offline "
            "SQL mode; run this migration online to apply it."
        )
    else:
        bind = op.get_bind()
        max_title_length = bind.execute(
            sa.text("SELECT COALESCE(MAX(length(title)), 0) FROM geo_tracked_work")
        ).scalar_one()
        if max_title_length > 255:
            raise RuntimeError(
                "cannot downgrade geo_tracked_work.title while titles exceed "
                "255 characters"
            )
    _alter_title_column(to_text=False)
