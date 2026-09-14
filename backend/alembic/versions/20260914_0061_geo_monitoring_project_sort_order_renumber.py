"""geo_monitoring: 项目展示序号改为「从 1 起、降序展示」并重编存量数据。

Revision ID: geo_monitoring_0061
Revises: geo_monitoring_0060
Create Date: 2026-09-14

``geo_monitoring_0060`` 已按 ``ORDER BY sort_order ASC`` 的展示语义落地，并把存量
项目编号为 10/20/30……（最新项目序号最小）。本次改为「降序展示 + 序号从 1 开始」：

- 展示规则由 ``sort_order ASC, id DESC`` 改为 ``sort_order DESC, id DESC``；
- 新建项目序号由「当前最小值 -1」改为「当前最大值 +1」，在降序下仍排在最前；
- 接口 ``PUT /projects/orders`` 限定 ``sort_order >= 1``；
- 本迁移把存量数据重编为从 1 开始的连续序号。

重编号按「重编号前的展示顺序」取逆序编号（``ORDER BY sort_order DESC, id ASC`` 为
``ORDER BY sort_order ASC, id DESC`` 的逐键取反），因此：

- 重编号后按 ``sort_order DESC`` 展示的结果与重编号前按 ``sort_order ASC`` 展示的
  结果逐项一致，升级不改变任何用户已经看到的顺序；
- 0060 之后被用户手动调整过的顺序同样保留，不会退化为按 id 重排；
- 未做调整的库（序号为 0060 的 10/20/30…）重编号后恰为「最新项目序号最大」，
  即最小序号为 1、最大值归最新项目，与新建项目取最大值 +1 的口径闭合。

本迁移是**一次性数据迁移，不可重复执行**：重编号依赖「当前序号仍是升序语义」这一
前提，而该前提无法从数据自身判定，因此重跑会把展示顺序整体反转（重编号是一个对合
变换而非幂等变换）。正常流程下 alembic 版本表保证每个库只执行一次；禁止手工重跑。

downgrade 把序号重算回 0060 的编号（按 ``id DESC`` 编号 10/20/30…），使迁移链
可逆；但重编号前的手动顺序不在业务表另存副本，无法自动还原——需要恢复手工顺序时
请恢复发布前数据库备份。离线 ``--sql`` 模式不读取表数据，重编号不进入离线 DDL
输出，须联机执行本迁移。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0061"
down_revision = "geo_monitoring_0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "geo_monitor_project"
# 与 geo_monitoring_0060 相同的回填步长，保证 downgrade 落回同一编号口径
BACKFILL_STEP = 10

# 重编号为 1..N：按重编号前展示顺序的逆序编号，使降序展示结果与升级前一致
_RENUMBER_TO_ONE_BASED = (
    "WITH ranked AS (\n"
    "    SELECT id, ROW_NUMBER() OVER (ORDER BY sort_order DESC, id ASC) AS seq\n"
    f"    FROM {TABLE_NAME}\n"
    ")\n"
    f"UPDATE {TABLE_NAME} AS p\n"
    "SET sort_order = ranked.seq\n"
    "FROM ranked\n"
    "WHERE p.id = ranked.id"
)

# downgrade：还原 geo_monitoring_0060 的编号（按 id 倒序 10/20/30…）
_RESTORE_PREVIOUS_NUMBERING = (
    "WITH ranked AS (\n"
    "    SELECT id, ROW_NUMBER() OVER (ORDER BY id DESC) * :step AS seq\n"
    f"    FROM {TABLE_NAME}\n"
    ")\n"
    f"UPDATE {TABLE_NAME} AS p\n"
    "SET sort_order = ranked.seq\n"
    "FROM ranked\n"
    "WHERE p.id = ranked.id"
)


def _reassign_sort_order(statement: str, params: dict) -> None:
    """统一的存量重编号入口：离线模式只提示、不读表数据。"""
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_monitoring_0061 skips sort_order renumbering in offline "
            "SQL mode; run this migration online to apply it."
        )
        return
    op.get_bind().execute(sa.text(statement), params)


def upgrade() -> None:
    _reassign_sort_order(_RENUMBER_TO_ONE_BASED, {})


def downgrade() -> None:
    _reassign_sort_order(_RESTORE_PREVIOUS_NUMBERING, {"step": BACKFILL_STEP})
