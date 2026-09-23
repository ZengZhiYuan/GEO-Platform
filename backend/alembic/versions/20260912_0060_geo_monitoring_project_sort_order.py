"""geo_monitoring: 项目展示序号 ``geo_monitor_project.sort_order``。

Revision ID: geo_monitoring_0060
Revises: geo_monitoring_0059
Create Date: 2026-09-12

首页项目卡片（``GET /projects/overview``）改为按 ``sort_order ASC, id DESC``
展示，并新增批量更新序号的写接口：

- 新增 ``sort_order`` INTEGER NOT NULL DEFAULT 0；
- 回填保持改动前的既有观感：存量项目按 ``id`` 倒序依次取 10、20、30……，
  即最新项目序号最小、排在最前，与改动前的 ``ORDER BY id DESC`` 结果一致；
- 回填只在本迁移新建该列时执行；列已存在（例如测试库按新 ORM 建表）时完全不
  写数据，不覆盖用户已调整的顺序；
- 离线 ``--sql`` 模式不读取表数据，回填不进入离线 DDL 输出，须联机执行本迁移；
- 序号允许重复，重复时按 ``id DESC`` 稳定兜底；新项目序号取「当前最小值 -1」
  置顶，因此业务上允许出现负值，不做 CHECK 约束。

downgrade 只删除列，不保留序号数据。

注意：本迁移落地时的「升序展示 + 新项目取最小值 -1」语义已被
``geo_monitoring_0061`` 取代（现为「降序展示 + 序号从 1 起、新项目取最大值 +1」）。
本文件因其已在库上执行而保持原样、不改写回填与 DDL；当前语义以 ``0061`` 与本主题
change-note 为准，本文件上方描述仅代表 0060 落地时的事实。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0060"
down_revision = "geo_monitoring_0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "geo_monitor_project"
COLUMN_NAME = "sort_order"
# 回填步长：预留插入空隙，避免用户微调时频繁整体重排
BACKFILL_STEP = 10

# 按 id 倒序编号，保证回填后升序展示结果与改动前 ORDER BY id DESC 一致
_BACKFILL_SORT_ORDER = (
    "WITH ranked AS (\n"
    "    SELECT id, ROW_NUMBER() OVER (ORDER BY id DESC) * :step AS seq\n"
    f"    FROM {TABLE_NAME}\n"
    ")\n"
    f"UPDATE {TABLE_NAME} AS p\n"
    "SET sort_order = ranked.seq\n"
    "FROM ranked\n"
    "WHERE p.id = ranked.id"
)


def _column_exists(table_name: str, column_name: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return column_name in {col["name"] for col in insp.get_columns(table_name)}


def upgrade() -> None:
    context = op.get_context()
    if not context.as_sql and _column_exists(TABLE_NAME, COLUMN_NAME):
        # 列已存在（测试库按新 ORM 建表或迁移重复执行）：既有排序保持不变
        return

    op.add_column(
        TABLE_NAME,
        sa.Column(
            COLUMN_NAME,
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )

    if context.as_sql:
        context.impl.static_output(
            "-- geo_monitoring_0060 skips sort_order backfill in offline SQL "
            "mode; run this migration online to apply it."
        )
        return

    op.get_bind().execute(sa.text(_BACKFILL_SORT_ORDER), {"step": BACKFILL_STEP})


def downgrade() -> None:
    context = op.get_context()
    if not context.as_sql and not _column_exists(TABLE_NAME, COLUMN_NAME):
        return
    with op.batch_alter_table(TABLE_NAME) as batch:
        batch.drop_column(COLUMN_NAME)
