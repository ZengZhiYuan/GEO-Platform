"""Add brand sentiment extraction and phrase tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0026"
down_revision = "geo_monitoring_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _common_columns() -> list[sa.Column]:
    return [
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
    ]


def upgrade() -> None:
    op.create_table(
        "geo_brand_sentiment_extraction",
        *_common_columns(),
        sa.Column(
            "project_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "answer_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_answer.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "prompt_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_prompt.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("platform_code", sa.String(length=32), nullable=False),
        sa.Column(
            "brand_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_brand.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("matched_alias", sa.String(length=255), nullable=True),
        sa.Column(
            "positive_phrase_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "negative_phrase_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('success', 'failed', 'skipped')",
            name="ck_geo_brand_sentiment_extraction_status",
        ),
        sa.UniqueConstraint(
            "answer_id",
            "brand_id",
            name="uq_geo_brand_sentiment_extraction_answer_brand",
        ),
    )
    op.create_index(
        "ix_geo_brand_sentiment_extraction_run_platform",
        "geo_brand_sentiment_extraction",
        ["run_id", "platform_code", "status"],
    )
    op.create_index(
        "ix_geo_brand_sentiment_extraction_project_run",
        "geo_brand_sentiment_extraction",
        ["project_id", "run_id"],
    )

    op.create_table(
        "geo_brand_sentiment_phrase",
        *_common_columns(),
        sa.Column(
            "project_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "answer_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_answer.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "prompt_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_prompt.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("platform_code", sa.String(length=32), nullable=False),
        sa.Column(
            "brand_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_brand.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sentiment", sa.String(length=20), nullable=False),
        sa.Column("raw_phrase", sa.String(length=100), nullable=False),
        sa.Column("normalized_phrase", sa.String(length=100), nullable=False),
        sa.Column("evidence_text", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Numeric(8, 4), nullable=False),
        sa.Column("extraction_model_provider", sa.String(length=100), nullable=True),
        sa.Column("extraction_model_name", sa.String(length=255), nullable=True),
        sa.CheckConstraint(
            "sentiment IN ('positive', 'negative')",
            name="ck_geo_brand_sentiment_phrase_sentiment",
        ),
        sa.UniqueConstraint(
            "answer_id",
            "brand_id",
            "sentiment",
            "normalized_phrase",
            name="uq_geo_brand_sentiment_phrase_answer_brand_sent_norm",
        ),
    )
    op.create_index(
        "ix_geo_brand_sentiment_phrase_project_norm",
        "geo_brand_sentiment_phrase",
        ["project_id", "normalized_phrase", "sentiment"],
    )
    op.create_index(
        "ix_geo_brand_sentiment_phrase_run_platform",
        "geo_brand_sentiment_phrase",
        ["run_id", "platform_code", "sentiment"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_brand_sentiment_phrase_run_platform",
        table_name="geo_brand_sentiment_phrase",
    )
    op.drop_index(
        "ix_geo_brand_sentiment_phrase_project_norm",
        table_name="geo_brand_sentiment_phrase",
    )
    op.drop_table("geo_brand_sentiment_phrase")
    op.drop_index(
        "ix_geo_brand_sentiment_extraction_project_run",
        table_name="geo_brand_sentiment_extraction",
    )
    op.drop_index(
        "ix_geo_brand_sentiment_extraction_run_platform",
        table_name="geo_brand_sentiment_extraction",
    )
    op.drop_table("geo_brand_sentiment_extraction")
