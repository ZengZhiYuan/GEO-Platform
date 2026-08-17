"""geo_generate: 骨架 task/guide 业务主键关联去重。

Revision ID: geo_generate_0009
Revises: geo_generate_0008
Create Date: 2026-08-17

- geo_skeleton_article_guide 新增 skeleton_task_id BIGINT NOT NULL UNIQUE，
  作为与 geo_skeleton_task.id 的逻辑关联键（不建数据库外键）
- 删除 guide 的 run_id/project_id/normalized_domain/site_name/
  article_type_code/article_type_name 与可推导的 fetch_attempted/fetch_skipped
- 删除 task 的 project_id 及 ix_geo_skeleton_task_tenant_project
- online 升级遇到非空 guide 表 fail-fast：不回填、不删除、不伪造 task
- offline --sql 只输出 DDL，不读取 guide 计数

downgrade 恢复被删除列（nullable/安全结构，不伪造业务值）与索引。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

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


def _refuse_non_empty_guides() -> None:
    """online 拒绝非空 guide 表；offline --sql 不读查询结果。"""
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0009 skips non-empty guide guard in offline SQL mode; "
            "run this migration online to refuse historical guide data."
        )
        return

    count = op.get_bind().execute(
        sa.text("SELECT COUNT(*) FROM geo_skeleton_article_guide")
    ).scalar_one()
    if int(count) > 0:
        raise RuntimeError(
            f"geo_skeleton_article_guide is not empty ({count} rows); "
            "historical guide migration is intentionally unsupported"
        )


def _alter_guide_table(*, upgrade_direction: bool) -> None:
    with op.batch_alter_table("geo_skeleton_article_guide") as batch_op:
        if upgrade_direction:
            batch_op.drop_index("ix_geo_skeleton_article_guide_project_domain_type")
            batch_op.drop_constraint(
                "uq_geo_skeleton_article_guide_run_domain_type", type_="unique"
            )
            for column in _GUIDE_DROPPED_COLUMNS:
                batch_op.drop_column(column)
            batch_op.add_column(
                sa.Column("skeleton_task_id", sa.BigInteger(), nullable=False)
            )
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
    _refuse_non_empty_guides()
    _alter_guide_table(upgrade_direction=True)
    _alter_task_table(upgrade_direction=True)


def downgrade() -> None:
    _alter_guide_table(upgrade_direction=False)
    _alter_task_table(upgrade_direction=False)
