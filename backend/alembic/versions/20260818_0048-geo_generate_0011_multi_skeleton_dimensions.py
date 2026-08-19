"""geo_generate: 多维度文章骨架分析任务与评分字段。

- URL 分类行保存问题/批次覆盖数和单信源评分审计信息；
- combo task 增加 source_type、cross_source_type、source_champion、
  global_champion 四种分析维度；
- guide 保存冠军文章的原始/实际选择摘要；
- 历史 combo task 回填为 source_type，不重算历史评分和 guide。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0011"
down_revision = "geo_monitoring_0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

DIMENSION_CHECK = (
    "(kind = 'classification' AND analysis_dimension IS NULL "
    "AND normalized_domain IS NOT NULL AND article_type_code IS NULL)"
    " OR (kind = 'combo' AND analysis_dimension IS NOT NULL AND ("
    "(analysis_dimension = 'source_type' "
    "AND normalized_domain IS NOT NULL AND article_type_code IS NOT NULL)"
    " OR (analysis_dimension = 'cross_source_type' "
    "AND normalized_domain IS NULL AND article_type_code IS NOT NULL)"
    " OR (analysis_dimension = 'source_champion' "
    "AND normalized_domain IS NOT NULL AND article_type_code IS NULL)"
    " OR (analysis_dimension = 'global_champion' "
    "AND normalized_domain IS NULL AND article_type_code IS NULL)))"
)


def _create_dimension_indexes() -> None:
    op.create_index(
        "uq_geo_skeleton_task_source_type",
        "geo_skeleton_task",
        ["run_id", "normalized_domain", "article_type_code"],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'source_type' "
            "AND is_deleted = false"
        ),
        sqlite_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'source_type' "
            "AND is_deleted = 0"
        ),
    )
    op.create_index(
        "uq_geo_skeleton_task_cross_source_type",
        "geo_skeleton_task",
        ["run_id", "article_type_code"],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'cross_source_type' "
            "AND is_deleted = false"
        ),
        sqlite_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'cross_source_type' "
            "AND is_deleted = 0"
        ),
    )
    op.create_index(
        "uq_geo_skeleton_task_source_champion",
        "geo_skeleton_task",
        ["run_id", "normalized_domain"],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'source_champion' "
            "AND is_deleted = false"
        ),
        sqlite_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'source_champion' "
            "AND is_deleted = 0"
        ),
    )
    op.create_index(
        "uq_geo_skeleton_task_global_champion",
        "geo_skeleton_task",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'global_champion' "
            "AND is_deleted = false"
        ),
        sqlite_where=sa.text(
            "kind = 'combo' AND analysis_dimension = 'global_champion' "
            "AND is_deleted = 0"
        ),
    )


def _drop_dimension_indexes() -> None:
    for name in (
        "uq_geo_skeleton_task_global_champion",
        "uq_geo_skeleton_task_source_champion",
        "uq_geo_skeleton_task_cross_source_type",
        "uq_geo_skeleton_task_source_type",
    ):
        op.drop_index(name, table_name="geo_skeleton_task")


def _refuse_new_dimensions_on_downgrade() -> None:
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0011 downgrade skips new-dimension row guard in offline SQL mode; "
            "run online to refuse downgrade when new-dimension tasks exist."
        )
        return
    count = op.get_bind().execute(
        sa.text(
            "SELECT COUNT(*) FROM geo_skeleton_task "
            "WHERE kind = 'combo' AND analysis_dimension <> 'source_type'"
        )
    ).scalar_one()
    if count:
        raise RuntimeError(
            "geo_generate_0011 downgrade refused: new skeleton dimensions exist; "
            "remove those tasks before downgrading."
        )


def upgrade() -> None:
    op.add_column(
        "geo_skeleton_url_classification",
        sa.Column("prompt_coverage_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_skeleton_url_classification",
        sa.Column("run_coverage_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_skeleton_url_classification",
        sa.Column("source_score", sa.Numeric(7, 3), nullable=True),
    )
    op.add_column(
        "geo_skeleton_url_classification",
        sa.Column("source_score_breakdown", JSON_VALUE, nullable=True),
    )
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("selection_summary", JSON_VALUE, nullable=True),
    )

    op.add_column(
        "geo_skeleton_task",
        sa.Column("analysis_dimension", sa.String(length=32), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE geo_skeleton_task SET analysis_dimension = 'source_type' "
            "WHERE kind = 'combo'"
        )
    )
    op.drop_index(
        "uq_geo_skeleton_task_combo_domain_type",
        table_name="geo_skeleton_task",
    )
    with op.batch_alter_table("geo_skeleton_task") as batch_op:
        batch_op.drop_constraint(
            "ck_geo_skeleton_task_article_type_by_kind", type_="check"
        )
        batch_op.alter_column("normalized_domain", nullable=True)
        batch_op.create_check_constraint(
            "ck_geo_skeleton_task_dimension_identity", DIMENSION_CHECK
        )
    _create_dimension_indexes()
    op.create_index(
        "ix_geo_skeleton_task_run_dimension_status",
        "geo_skeleton_task",
        ["run_id", "analysis_dimension", "status", "id"],
    )


def downgrade() -> None:
    _refuse_new_dimensions_on_downgrade()
    op.drop_index(
        "ix_geo_skeleton_task_run_dimension_status",
        table_name="geo_skeleton_task",
    )
    _drop_dimension_indexes()
    with op.batch_alter_table("geo_skeleton_task") as batch_op:
        batch_op.drop_constraint(
            "ck_geo_skeleton_task_dimension_identity", type_="check"
        )
        batch_op.alter_column("normalized_domain", nullable=False)
        batch_op.create_check_constraint(
            "ck_geo_skeleton_task_article_type_by_kind",
            "(kind = 'classification' AND article_type_code IS NULL)"
            " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
        )
        batch_op.drop_column("analysis_dimension")
    op.create_index(
        "uq_geo_skeleton_task_combo_domain_type",
        "geo_skeleton_task",
        ["run_id", "normalized_domain", "article_type_code"],
        unique=True,
        postgresql_where=sa.text("kind = 'combo' AND is_deleted = false"),
        sqlite_where=sa.text("kind = 'combo' AND is_deleted = 0"),
    )
    op.drop_column("geo_skeleton_article_guide", "selection_summary")
    op.drop_column("geo_skeleton_url_classification", "source_score_breakdown")
    op.drop_column("geo_skeleton_url_classification", "source_score")
    op.drop_column("geo_skeleton_url_classification", "run_coverage_count")
    op.drop_column("geo_skeleton_url_classification", "prompt_coverage_count")
