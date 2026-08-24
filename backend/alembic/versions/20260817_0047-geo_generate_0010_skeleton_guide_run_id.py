"""geo_generate: guide 冗余不可变 run_id。

Revision ID: geo_generate_0010
Revises: geo_generate_0009
Create Date: 2026-08-17

- geo_skeleton_article_guide 回升 run_id BIGINT NOT NULL：冗余自
  geo_skeleton_task.run_id 的不可变批次归属（task.run_id 创建即固定，
  无更新异常），批次维度查询不必 join task，task 软删后归属不丢；
  不建数据库外键
- 新增索引 ix_geo_skeleton_article_guide_run_status (run_id, status)，
  匹配「按批次 + 状态列 guide」的主要查询形态
- online 升级先以可空列添加，按 skeleton_task_id 从 task 回填；
  回填后仍存在无匹配 task 的孤儿 guide 时 fail-fast（0009 已清理孤儿，
  残留即数据异常，需人工介入），不静默删行
- offline --sql 只输出 DDL，不读取 guide 计数、不输出回填 UPDATE

downgrade 删除索引与 run_id 列。
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger("alembic.runtime.migration")

revision = "geo_generate_0010"
down_revision = "geo_generate_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# skeleton_task_id 有唯一约束，标量子查询回填是 1:1 安全的
_BACKFILL_GUIDE_RUN_ID = """
    UPDATE geo_skeleton_article_guide AS g
    SET run_id = (
        SELECT t.run_id FROM geo_skeleton_task t
        WHERE t.id = g.skeleton_task_id
    )
"""

_ORPHAN_GUIDE_COUNT = """
    SELECT COUNT(*) FROM geo_skeleton_article_guide WHERE run_id IS NULL
"""


def _backfill_run_id() -> None:
    """online：按 skeleton_task_id 回填 run_id，孤儿行 fail-fast。

    孤儿指 skeleton_task_id 无法匹配任何 task 的 guide 行；geo_generate_0009
    已物理删除孤儿，此处残留即数据异常，必须人工介入，不静默删行。
    offline --sql 不读查询结果，回填不进入离线 DDL 输出。
    """
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0010 skips guide run_id backfill in "
            "offline SQL mode; run this migration online to apply it."
        )
        return

    bind = op.get_bind()
    total = int(
        bind.execute(
            sa.text("SELECT COUNT(*) FROM geo_skeleton_article_guide")
        ).scalar_one()
    )
    if total == 0:
        return

    bind.execute(sa.text(_BACKFILL_GUIDE_RUN_ID))
    orphan_count = int(bind.execute(sa.text(_ORPHAN_GUIDE_COUNT)).scalar_one())
    if orphan_count:
        raise RuntimeError(
            f"geo_generate_0010: {orphan_count} guide rows have no matching "
            "skeleton task (run_id backfill left NULL); investigate orphans "
            "before re-running this migration."
        )


def upgrade() -> None:
    # 先加可空列完成回填，再由 batch 收紧 NOT NULL，recreate 拷贝旧行不缺值
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("run_id", sa.BigInteger(), nullable=True),
    )
    _backfill_run_id()
    with op.batch_alter_table("geo_skeleton_article_guide") as batch_op:
        batch_op.alter_column("run_id", nullable=False)
        batch_op.create_index(
            "ix_geo_skeleton_article_guide_run_status", ["run_id", "status"]
        )


def downgrade() -> None:
    with op.batch_alter_table("geo_skeleton_article_guide") as batch_op:
        batch_op.drop_index("ix_geo_skeleton_article_guide_run_status")
        batch_op.drop_column("run_id")
