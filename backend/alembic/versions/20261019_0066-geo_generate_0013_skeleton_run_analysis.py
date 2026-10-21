"""geo_generate: 骨架 run 级整体分析理由（run_analysis task 与证据存储）。

Revision ID: geo_generate_0013
Revises: geo_generate_0012
Create Date: 2026-10-19

- geo_skeleton_analysis_run 新增 analysis_reason（可空 TEXT）：run 级整体
  分析理由（Markdown），由 run_analysis task 一次整体 LLM 生成，成功后不
  可自动覆盖；历史 run 保持 NULL 不回填
- geo_skeleton_article_guide 新增 analysis_evidence（可空 JSONB / SQLite
  JSON）：组合成功时冻结的实际输入证据（原始摘录 + 来源 + 引用元数据），
  供整体分析读取，与可变正文缓存解耦；历史行 NULL 不回填
- geo_skeleton_task 的 ck_geo_skeleton_task_kind 扩 'run_analysis'；
  ck_geo_skeleton_task_article_type_by_kind 扩第三分支（domain 空串、
  一级 NULL、二级空串）；新增部分唯一索引 uq_geo_skeleton_task_run_analysis
  （run_id，仅未软删 run_analysis），同一 run 只允许一个有效汇总任务

只改结构，不回填理由或历史证据；downgrade 反向删除。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0013"
down_revision = "geo_generate_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_TASK_KIND_CK = "ck_geo_skeleton_task_kind"
_OLD_TASK_TYPE_CK = "ck_geo_skeleton_task_article_type_by_kind"


def upgrade() -> None:
    op.add_column(
        "geo_skeleton_analysis_run",
        sa.Column("analysis_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column(
            "analysis_evidence",
            postgresql.JSONB().with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
    )

    # 与 geo_generate_0011 同风格：check 约束整体替换（迁移仅在 PostgreSQL 执行；
    # SQLite 测试库由 metadata 直接建表，不走迁移）
    op.drop_constraint(_OLD_TASK_KIND_CK, "geo_skeleton_task", type_="check")
    op.create_check_constraint(
        _OLD_TASK_KIND_CK,
        "geo_skeleton_task",
        "kind IN ('classification','combo','run_analysis')",
    )
    op.drop_constraint(_OLD_TASK_TYPE_CK, "geo_skeleton_task", type_="check")
    op.create_check_constraint(
        _OLD_TASK_TYPE_CK,
        "geo_skeleton_task",
        "(kind = 'classification' AND article_type_code IS NULL AND"
        " article_subtype_code = '')"
        " OR (kind = 'combo' AND article_type_code IS NOT NULL)"
        " OR (kind = 'run_analysis' AND normalized_domain = '' AND"
        " article_type_code IS NULL AND article_subtype_code = '')",
    )

    op.create_index(
        "uq_geo_skeleton_task_run_analysis",
        "geo_skeleton_task",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'run_analysis' AND is_deleted = false"),
        sqlite_where=sa.text("kind = 'run_analysis' AND is_deleted = 0"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_geo_skeleton_task_run_analysis", table_name="geo_skeleton_task"
    )
    op.drop_constraint(_OLD_TASK_TYPE_CK, "geo_skeleton_task", type_="check")
    op.create_check_constraint(
        _OLD_TASK_TYPE_CK,
        "geo_skeleton_task",
        "(kind = 'classification' AND article_type_code IS NULL AND"
        " article_subtype_code = '')"
        " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
    )
    op.drop_constraint(_OLD_TASK_KIND_CK, "geo_skeleton_task", type_="check")
    op.create_check_constraint(
        _OLD_TASK_KIND_CK,
        "geo_skeleton_task",
        "kind IN ('classification','combo')",
    )
    op.drop_column("geo_skeleton_article_guide", "analysis_evidence")
    op.drop_column("geo_skeleton_analysis_run", "analysis_reason")
