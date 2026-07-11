"""Add geo_answer_provider_brand_ranking table for molizhishu rankings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0021"
down_revision = "geo_monitoring_0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 模力指数第三方品牌排名结构化存储：每行表示一个 Answer 中一个品牌的一次排名
    # 观测，是 collection_source=molizhishu 运行的对外排名口径，取代 D6 的
    # “rankings 只入 raw/context_json” 决策（见 docs/change-notes/M-provider-brand-rankings.md）。
    op.create_table(
        "geo_answer_provider_brand_ranking",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column(
            "is_deleted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column(
            "answer_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_answer.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider_name", sa.String(length=64), nullable=False),
        sa.Column(
            "brand_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_brand.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("provider_brand_name", sa.String(length=255), nullable=False),
        sa.Column("normalized_brand_name", sa.String(length=255), nullable=False),
        sa.Column(
            "is_target",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "in_competitor_rankings",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "in_all_rankings",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("mention_position", sa.Integer(), nullable=True),
        sa.Column("competitor_rank", sa.Integer(), nullable=True),
        sa.Column("all_rank", sa.Integer(), nullable=True),
        sa.Column("effective_rank", sa.Integer(), nullable=True),
        sa.Column("effective_rank_source", sa.String(length=32), nullable=True),
        sa.Column(
            "rank_conflict",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "normalization_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
        sa.CheckConstraint(
            "mention_position IS NULL OR mention_position > 0",
            name="ck_geo_answer_provider_brand_ranking_mention_position",
        ),
        sa.CheckConstraint(
            "competitor_rank IS NULL OR competitor_rank > 0",
            name="ck_geo_answer_provider_brand_ranking_competitor_rank",
        ),
        sa.CheckConstraint(
            "all_rank IS NULL OR all_rank > 0",
            name="ck_geo_answer_provider_brand_ranking_all_rank",
        ),
        sa.CheckConstraint(
            "effective_rank IS NULL OR effective_rank > 0",
            name="ck_geo_answer_provider_brand_ranking_effective_rank",
        ),
        sa.CheckConstraint(
            "normalization_version > 0",
            name="ck_geo_answer_provider_brand_ranking_normalization_version",
        ),
        sa.CheckConstraint(
            "effective_rank_source IS NULL OR effective_rank_source IN "
            "('all_rankings', 'mention_position', 'competitor_rankings')",
            name="ck_geo_answer_provider_brand_ranking_effective_rank_source",
        ),
        sa.UniqueConstraint(
            "answer_id",
            "normalized_brand_name",
            name="uq_geo_answer_provider_brand_ranking_answer_name",
        ),
        sa.Index(
            "ix_geo_answer_provider_brand_ranking_answer_effective",
            "answer_id",
            "effective_rank",
        ),
        sa.Index(
            "ix_geo_answer_provider_brand_ranking_brand_answer",
            "brand_id",
            "answer_id",
        ),
        sa.Index(
            "ix_geo_answer_provider_brand_ranking_name_answer",
            "normalized_brand_name",
            "answer_id",
        ),
        sa.Index(
            "ix_geo_answer_provider_brand_ranking_answer_target",
            "answer_id",
            "is_target",
        ),
    )
    # 每个 Answer 至多一条 is_target=true 的排名行（与 PostgreSQL/SQLite 兼容的部分唯一索引）
    op.create_index(
        "uq_geo_answer_provider_brand_ranking_one_target",
        "geo_answer_provider_brand_ranking",
        ["answer_id"],
        unique=True,
        postgresql_where=sa.text("is_target = true AND is_deleted = false"),
        sqlite_where=sa.text("is_target = 1 AND is_deleted = 0"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_geo_answer_provider_brand_ranking_one_target",
        table_name="geo_answer_provider_brand_ranking",
    )
    op.drop_table("geo_answer_provider_brand_ranking")
