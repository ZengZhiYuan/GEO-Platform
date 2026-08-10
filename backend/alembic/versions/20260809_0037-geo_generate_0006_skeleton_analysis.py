"""geo_generate: skeleton analysis run/classification/guide tables.

Revision ID: geo_generate_0006
Revises: geo_generate_0005
Create Date: 2026-08-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0006"
down_revision = "geo_generate_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "geo_skeleton_analysis_run",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("window_end", sa.DateTime(), nullable=False),
        sa.Column("top_n", sa.Integer(), nullable=False),
        sa.Column("params", JSON_VALUE, nullable=True),
        sa.Column("source_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("url_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("url_classified", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "url_classification_failed",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("combo_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("combo_succeeded", sa.Integer(), server_default="0", nullable=False),
        sa.Column("combo_skipped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','partial_success','failed')",
            name="ck_geo_skeleton_analysis_run_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_skeleton_analysis_run_project_status",
        "geo_skeleton_analysis_run",
        ["project_id", "status"],
    )
    op.create_index(
        "ix_geo_skeleton_analysis_run_project_created",
        "geo_skeleton_analysis_run",
        ["project_id", "created_at"],
    )

    op.create_table(
        "geo_skeleton_url_classification",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("normalized_domain", sa.String(length=255), nullable=False),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column("url_hash", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("article_type_code", sa.String(length=64), nullable=True),
        sa.Column("citation_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ai_platform_counts", JSON_VALUE, nullable=True),
        sa.Column("quoted_texts", JSON_VALUE, nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column(
            "classification_prompt_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
        sa.Column(
            "fetch_status",
            sa.String(length=20),
            server_default="not_attempted",
            nullable=False,
        ),
        sa.Column("fetch_method", sa.String(length=20), nullable=True),
        sa.Column("fetch_error", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "fetch_status IN ('not_attempted','succeeded','skipped')",
            name="ck_geo_skeleton_url_classification_fetch_status",
        ),
        sa.CheckConstraint(
            "fetch_status != 'succeeded' OR fetch_method IS NOT NULL",
            name="ck_geo_skeleton_url_classification_fetch_method",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id",
            "url_hash",
            name="uq_geo_skeleton_url_classification_run_url_hash",
        ),
    )
    op.create_index(
        "ix_geo_skeleton_url_classification_run_domain_type",
        "geo_skeleton_url_classification",
        ["run_id", "normalized_domain", "article_type_code"],
    )
    op.create_index(
        "ix_geo_skeleton_url_classification_project_domain",
        "geo_skeleton_url_classification",
        ["project_id", "normalized_domain"],
    )

    op.create_table(
        "geo_skeleton_article_guide",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("normalized_domain", sa.String(length=255), nullable=False),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("article_type_code", sa.String(length=64), nullable=False),
        sa.Column("article_type_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column("url_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("citation_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ai_platform_counts", JSON_VALUE, nullable=True),
        sa.Column("fetch_total", sa.Integer(), nullable=True),
        sa.Column("fetch_attempted", sa.Integer(), nullable=True),
        sa.Column("fetch_succeeded", sa.Integer(), nullable=True),
        sa.Column("fetch_skipped", sa.Integer(), nullable=True),
        sa.Column("fetch_method_counts", JSON_VALUE, nullable=True),
        sa.Column("guide", JSON_VALUE, nullable=True),
        sa.Column("evidence_summary", sa.Text(), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint(
            "status IN ('succeeded','skipped')",
            name="ck_geo_skeleton_article_guide_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id",
            "normalized_domain",
            "article_type_code",
            name="uq_geo_skeleton_article_guide_run_domain_type",
        ),
    )
    op.create_index(
        "ix_geo_skeleton_article_guide_project_domain_type",
        "geo_skeleton_article_guide",
        ["project_id", "normalized_domain", "article_type_code"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_article_guide_project_domain_type",
        table_name="geo_skeleton_article_guide",
    )
    op.drop_table("geo_skeleton_article_guide")

    op.drop_index(
        "ix_geo_skeleton_url_classification_project_domain",
        table_name="geo_skeleton_url_classification",
    )
    op.drop_index(
        "ix_geo_skeleton_url_classification_run_domain_type",
        table_name="geo_skeleton_url_classification",
    )
    op.drop_table("geo_skeleton_url_classification")

    op.drop_index(
        "ix_geo_skeleton_analysis_run_project_created",
        table_name="geo_skeleton_analysis_run",
    )
    op.drop_index(
        "ix_geo_skeleton_analysis_run_project_status",
        table_name="geo_skeleton_analysis_run",
    )
    op.drop_table("geo_skeleton_analysis_run")
