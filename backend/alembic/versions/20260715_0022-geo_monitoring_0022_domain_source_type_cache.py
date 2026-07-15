"""Add global domain source type cache."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0022"
down_revision = "geo_monitoring_0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "geo_domain_source_type",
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
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("source_type", sa.String(length=50), nullable=False),
        sa.Column("classification_source", sa.String(length=20), nullable=False),
        sa.Column("classifier_version", sa.String(length=50), nullable=False),
        sa.Column("model_name", sa.String(length=255), nullable=True),
        sa.Column("classified_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "source_type IN ('official_site', 'industry_vertical', "
            "'authority_media', 'social_forum', 'video_platform', "
            "'ecommerce_ota', 'encyclopedia', 'other')",
            name="ck_geo_domain_source_type_source_type",
        ),
        sa.CheckConstraint(
            "classification_source IN ('rule', 'llm', 'manual', 'provider')",
            name="ck_geo_domain_source_type_classification_source",
        ),
        sa.UniqueConstraint("domain", name="uq_geo_domain_source_type_domain"),
    )
    op.create_index(
        "ix_geo_domain_source_type_source_type",
        "geo_domain_source_type",
        ["source_type"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_domain_source_type_source_type",
        table_name="geo_domain_source_type",
    )
    op.drop_table("geo_domain_source_type")
