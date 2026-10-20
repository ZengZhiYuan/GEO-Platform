"""geo_generate: 骨架分析周调度改为周日 22:00。

Revision ID: geo_generate_0014
Revises: geo_generate_0013
Create Date: 2026-10-20

仅更新存量 ``geo_schedule`` 平台行，不改表结构；Scheduler 下一次同步会按
新 cron 重算 ``next_run_at``。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_generate_0014"
down_revision = "geo_generate_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SCHEDULE_CODE = "skeleton_analysis.daily"
_OLD_CRON = "0 7 * * mon"
_NEW_CRON = "0 22 * * sun"
_TIMEZONE = "Asia/Shanghai"


def _schedule_table() -> sa.TableClause:
    return sa.table(
        "geo_schedule",
        sa.column("code", sa.String()),
        sa.column("managed_by", sa.String()),
        sa.column("cron_expr", sa.String()),
        sa.column("timezone", sa.String()),
        sa.column("is_deleted", sa.Boolean()),
    )


def _set_cron(cron_expr: str) -> None:
    table = _schedule_table()
    op.execute(
        table.update()
        .where(
            table.c.code == _SCHEDULE_CODE,
            table.c.managed_by == "platform",
            table.c.is_deleted.is_(False),
        )
        .values(cron_expr=cron_expr, timezone=_TIMEZONE)
    )


def upgrade() -> None:
    _set_cron(_NEW_CRON)


def downgrade() -> None:
    _set_cron(_OLD_CRON)
