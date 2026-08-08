"""geo_generate: article workbench analysis/issue/article tables.

Revision ID: geo_generate_0005
Revises: geo_generate_0004
Create Date: 2026-08-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0005"
down_revision = "geo_generate_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "geo_optimization_analysis",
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
        sa.Column("target_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("period_end", sa.DateTime(), nullable=False),
        sa.Column("monitor_run_ids", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("reason_model", sa.String(length=255), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_optimization_analysis_status",
        ),
        sa.CheckConstraint(
            "period_end > period_start",
            name="ck_geo_optimization_analysis_period",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_optimization_analysis_project_status_period",
        "geo_optimization_analysis",
        ["project_id", "status", "period_end", "completed_at", "id"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_project_period",
        "geo_optimization_analysis",
        ["project_id", "period_start", "period_end"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_status_created",
        "geo_optimization_analysis",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_tenant_project",
        "geo_optimization_analysis",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_optimization_issue",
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
        sa.Column("analysis_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_text", sa.Text(), nullable=False),
        sa.Column("prompt_type", sa.String(length=50), nullable=False),
        sa.Column("prompt_type_label", sa.String(length=100), nullable=False),
        sa.Column("core_keyword_id", sa.BigInteger(), nullable=True),
        sa.Column("core_keyword", sa.String(length=100), nullable=True),
        sa.Column("contains_brand", sa.Boolean(), nullable=False),
        sa.Column("platform_results", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("reason_prompt", JSON_VALUE, nullable=False),
        sa.Column("optimization_reason", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "priority IN ('high','medium','low')",
            name="ck_geo_optimization_issue_priority",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "analysis_id",
            "prompt_id",
            name="uq_geo_optimization_issue_analysis_prompt",
        ),
    )
    op.create_index(
        "ix_geo_optimization_issue_analysis",
        "geo_optimization_issue",
        ["analysis_id", "id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_project_analysis",
        "geo_optimization_issue",
        ["project_id", "analysis_id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_project_prompt_history",
        "geo_optimization_issue",
        ["project_id", "prompt_id", "analysis_id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_tenant_project",
        "geo_optimization_issue",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_generate_article",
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
        sa.Column("target_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("optimization_analysis_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "optimization_issue_ids",
            JSON_VALUE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("optimization_snapshot", JSON_VALUE, nullable=False),
        sa.Column("publication_source", JSON_VALUE, nullable=False),
        sa.Column("adapted_platform", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("article_type", JSON_VALUE, nullable=False),
        sa.Column("image", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("content_markdown", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("generation_started_at", sa.DateTime(), nullable=True),
        sa.Column("generation_completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','generating','completed','failed')",
            name="ck_geo_generate_article_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_generate_article_project_created",
        "geo_generate_article",
        ["project_id", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_project_status_created",
        "geo_generate_article",
        ["project_id", "status", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_analysis",
        "geo_generate_article",
        ["optimization_analysis_id", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_tenant_project",
        "geo_generate_article",
        ["tenant_id", "project_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_geo_generate_article_tenant_project", table_name="geo_generate_article")
    op.drop_index("ix_geo_generate_article_analysis", table_name="geo_generate_article")
    op.drop_index(
        "ix_geo_generate_article_project_status_created",
        table_name="geo_generate_article",
    )
    op.drop_index("ix_geo_generate_article_project_created", table_name="geo_generate_article")
    op.drop_table("geo_generate_article")

    op.drop_index("ix_geo_optimization_issue_tenant_project", table_name="geo_optimization_issue")
    op.drop_index(
        "ix_geo_optimization_issue_project_prompt_history",
        table_name="geo_optimization_issue",
    )
    op.drop_index(
        "ix_geo_optimization_issue_project_analysis",
        table_name="geo_optimization_issue",
    )
    op.drop_index("ix_geo_optimization_issue_analysis", table_name="geo_optimization_issue")
    op.drop_table("geo_optimization_issue")

    op.drop_index(
        "ix_geo_optimization_analysis_tenant_project",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_status_created",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_project_period",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_project_status_period",
        table_name="geo_optimization_analysis",
    )
    op.drop_table("geo_optimization_analysis")
