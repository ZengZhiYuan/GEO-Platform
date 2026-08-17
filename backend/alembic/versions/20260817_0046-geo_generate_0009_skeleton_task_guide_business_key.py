"""geo_generate: 骨架 task/guide 业务主键关联去重。

Revision ID: geo_generate_0009
Revises: geo_generate_0008
Create Date: 2026-08-17

- geo_skeleton_article_guide 新增 skeleton_task_id BIGINT NOT NULL UNIQUE，
  作为与 geo_skeleton_task.id 的逻辑关联键（不建数据库外键）
- 删除 guide 的 run_id/project_id/normalized_domain/site_name/
  article_type_code/article_type_name 与可推导的 fetch_attempted/fetch_skipped
- 删除 task 的 project_id 及 ix_geo_skeleton_task_tenant_project
- online 升级遇到非空 guide 表时，先删除无法匹配任何未删除 combo task 的
  孤儿行（测试期残留或对应 task 已清理，不参与任何查询与计数），再按业务键
  (run_id, normalized_domain, article_type_code) 回填其余行的 combo task id；
  不伪造 task
- offline --sql 只输出 DDL，不读取 guide 计数、不输出清理与回填数据迁移

downgrade 恢复被删除列（nullable/安全结构，不伪造业务值）与索引。
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

logger = logging.getLogger("alembic.runtime.migration")

revision = "geo_generate_0009"
down_revision = "geo_generate_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 与 geo_generate/models.py 的 JSON_VALUE（JSONB / SQLite JSON 变体）保持一致
JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

_GUIDE_DROPPED_COLUMNS = (
    "run_id",
    "project_id",
    "normalized_domain",
    "site_name",
    "article_type_code",
    "article_type_name",
    "fetch_attempted",
    "fetch_skipped",
)


# 旧 guide 与 combo task 的业务关联键；guide 表在迁移前已有
# uq_geo_skeleton_article_guide_run_domain_type 唯一约束，任务表有
# uq_geo_skeleton_task_combo_domain_type（仅 kind='combo' 且未软删），
# 因此该组合至多匹配一个未删除 combo task，标量子查询回填是 1:1 安全的。
_BACKFILL_TASK_MATCH = """
    EXISTS (
        SELECT 1 FROM geo_skeleton_task t
        WHERE t.kind = 'combo'
          AND t.is_deleted = false
          AND t.run_id = g.run_id
          AND t.normalized_domain = g.normalized_domain
          AND t.article_type_code = g.article_type_code
    )
"""

_BACKFILL_GUIDE_UPDATE = f"""
    UPDATE geo_skeleton_article_guide AS g
    SET skeleton_task_id = (
        SELECT t.id FROM geo_skeleton_task t
        WHERE t.kind = 'combo'
          AND t.is_deleted = false
          AND t.run_id = g.run_id
          AND t.normalized_domain = g.normalized_domain
          AND t.article_type_code = g.article_type_code
    )
    WHERE {_BACKFILL_TASK_MATCH}
"""

_BACKFILL_ORPHAN_DELETE = f"""
    DELETE FROM geo_skeleton_article_guide AS g
    WHERE NOT {_BACKFILL_TASK_MATCH}
"""

_BACKFILL_ORPHAN_DISTRIBUTION = f"""
    SELECT g.run_id, COUNT(*) AS orphan_count
    FROM geo_skeleton_article_guide g
    WHERE NOT {_BACKFILL_TASK_MATCH}
    GROUP BY g.run_id
    ORDER BY g.run_id
"""


def _cleanup_orphans_and_backfill_guides() -> None:
    """online：非空 guide 表先删孤儿行，其余按业务键回填 combo task。

    孤儿指无法匹配任何未删除 combo task 的历史 guide 行（测试期残留或
    对应 task 已清理），物理删除不影响任何业务查询与 run 计数；删除后
    剩余行全部回填 skeleton_task_id，再由 batch 收紧 NOT NULL 校验。
    offline --sql 不读查询结果，清理与回填不进入离线 DDL 输出。
    """
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0009 skips orphan cleanup and guide backfill in "
            "offline SQL mode; run this migration online to apply them."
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

    orphan_rows = bind.execute(sa.text(_BACKFILL_ORPHAN_DISTRIBUTION)).all()
    orphan_count = sum(int(row[1]) for row in orphan_rows)
    if orphan_count:
        bind.execute(sa.text(_BACKFILL_ORPHAN_DELETE))
        distribution = ", ".join(
            f"run_id={row[0]}({row[1]})" for row in orphan_rows
        )
        logger.info(
            "[geo_generate_0009] deleted %d orphan guide rows (%s)",
            orphan_count,
            distribution,
        )

    bind.execute(sa.text(_BACKFILL_GUIDE_UPDATE))


def _alter_guide_table(*, upgrade_direction: bool) -> None:
    with op.batch_alter_table("geo_skeleton_article_guide") as batch_op:
        if upgrade_direction:
            batch_op.drop_index("ix_geo_skeleton_article_guide_project_domain_type")
            batch_op.drop_constraint(
                "uq_geo_skeleton_article_guide_run_domain_type", type_="unique"
            )
            for column in _GUIDE_DROPPED_COLUMNS:
                batch_op.drop_column(column)
            # skeleton_task_id 已在 batch 前以可空列添加并完成回填，这里收紧为
            # NOT NULL + 唯一，recreate 拷贝旧行时不会因缺值失败。
            batch_op.alter_column("skeleton_task_id", nullable=False)
            batch_op.create_unique_constraint(
                "uq_geo_skeleton_article_guide_task", ["skeleton_task_id"]
            )
            return
        batch_op.drop_constraint(
            "uq_geo_skeleton_article_guide_task", type_="unique"
        )
        batch_op.drop_column("skeleton_task_id")
        # downgrade 恢复旧列使用 nullable 安全结构，不伪造 domain/type/project 业务值
        for column in _GUIDE_DROPPED_COLUMNS:
            batch_op.add_column(sa.Column(column, sa.BigInteger(), nullable=True))
        batch_op.create_unique_constraint(
            "uq_geo_skeleton_article_guide_run_domain_type",
            ["run_id", "normalized_domain", "article_type_code"],
        )
        batch_op.create_index(
            "ix_geo_skeleton_article_guide_project_domain_type",
            ["project_id", "normalized_domain", "article_type_code"],
        )


def _alter_task_table(*, upgrade_direction: bool) -> None:
    with op.batch_alter_table("geo_skeleton_task") as batch_op:
        if upgrade_direction:
            batch_op.drop_index("ix_geo_skeleton_task_tenant_project")
            batch_op.drop_column("project_id")
            return
        batch_op.add_column(sa.Column("project_id", sa.BigInteger(), nullable=True))
        batch_op.create_index(
            "ix_geo_skeleton_task_tenant_project", ["tenant_id", "project_id"]
        )


def upgrade() -> None:
    # 先加可空关联列：回填 UPDATE 依赖旧业务键列（batch 删列前）与新列同时存在
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("skeleton_task_id", sa.BigInteger(), nullable=True),
    )
    _cleanup_orphans_and_backfill_guides()
    _alter_guide_table(upgrade_direction=True)
    _alter_task_table(upgrade_direction=True)


def downgrade() -> None:
    _alter_guide_table(upgrade_direction=False)
    _alter_task_table(upgrade_direction=False)
