"""geo_monitoring: tracked works and versioned citation URL keys.

Revision ID: geo_monitoring_0040
Revises: geo_monitoring_0039
Create Date: 2026-08-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision = "geo_monitoring_0040"
down_revision = "geo_monitoring_0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column(
            "is_deleted", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
    ]


def upgrade() -> None:
    op.add_column(
        "geo_observation_citation",
        sa.Column("url_match_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_observation_citation",
        sa.Column("url_match_hash", sa.String(length=64), nullable=True),
    )
    op.create_table(
        "geo_tracked_work",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column(
            "url_match_version", sa.Integer(), server_default="1", nullable=False
        ),
        sa.Column("url_match_hash", sa.String(length=64), nullable=False),
        sa.Column("normalized_domain", sa.String(length=255), nullable=False),
        sa.Column("source_name", sa.String(length=255), nullable=True),
        sa.Column(
            "source_type", sa.String(length=50), server_default="other", nullable=False
        ),
        sa.Column("source_classifier_version", sa.String(length=50), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("published_at_source", sa.String(length=20), nullable=True),
        sa.Column(
            "link_status",
            sa.String(length=20),
            server_default="checking",
            nullable=False,
        ),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("next_check_at", sa.DateTime(), nullable=True),
        sa.Column("link_check_dispatch_token", sa.String(length=32), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("check_error_code", sa.String(length=64), nullable=True),
        sa.Column("resolved_url", sa.Text(), nullable=True),
        sa.Column("canonical_url", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "link_status IN ('checking', 'normal', 'invalid', 'unknown')",
            name="ck_geo_tracked_work_link_status",
        ),
        sa.CheckConstraint(
            "source_type IN ('ota_travel', 'government_official', 'enterprise_official', "
            "'news_media', 'content_social', 'local_life', 'encyclopedia_qa', 'other')",
            name="ck_geo_tracked_work_source_type",
        ),
        sa.CheckConstraint(
            "published_at_source IS NULL OR published_at_source IN "
            "('json_ld', 'open_graph', 'html_meta', 'article_record')",
            name="ck_geo_tracked_work_published_at_source",
        ),
        sa.CheckConstraint(
            "url_match_version > 0", name="ck_geo_tracked_work_match_version"
        ),
        sa.CheckConstraint(
            "consecutive_failures >= 0", name="ck_geo_tracked_work_consecutive_failures"
        ),
    )
    op.create_index(
        "uq_geo_tracked_work_active_url_hash",
        "geo_tracked_work",
        ["project_id", "url_match_version", "url_match_hash"],
        unique=True,
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_tracked_work_project_created",
        "geo_tracked_work",
        ["project_id", "is_deleted", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_tracked_work_project_status_created",
        "geo_tracked_work",
        ["project_id", "link_status", "is_deleted", "created_at"],
    )
    op.create_index(
        "ix_geo_tracked_work_project_domain",
        "geo_tracked_work",
        ["project_id", "normalized_domain", "is_deleted"],
    )
    op.create_index(
        "ix_geo_tracked_work_recheck",
        "geo_tracked_work",
        ["next_check_at", "id"],
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )

    op.create_table(
        "geo_tracked_work_url_alias",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("work_id", sa.BigInteger(), nullable=False),
        sa.Column("alias_type", sa.String(length=20), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column(
            "url_match_version", sa.Integer(), server_default="1", nullable=False
        ),
        sa.Column("url_match_hash", sa.String(length=64), nullable=False),
        sa.Column("discovered_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "alias_type IN ('submitted', 'redirect', 'canonical')",
            name="ck_geo_tracked_work_alias_type",
        ),
        sa.CheckConstraint(
            "url_match_version > 0", name="ck_geo_tracked_work_alias_match_version"
        ),
    )
    op.create_index(
        "uq_geo_tracked_work_alias_active_hash",
        "geo_tracked_work_url_alias",
        ["project_id", "url_match_version", "url_match_hash"],
        unique=True,
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_tracked_work_alias_work",
        "geo_tracked_work_url_alias",
        ["work_id", "is_deleted", "alias_type", "id"],
    )
    op.create_index(
        "ix_geo_tracked_work_alias_match",
        "geo_tracked_work_url_alias",
        ["project_id", "url_match_version", "url_match_hash", "work_id"],
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )


def downgrade() -> None:
    op.drop_table("geo_tracked_work_url_alias")
    op.drop_table("geo_tracked_work")
    op.drop_column("geo_observation_citation", "url_match_hash")
    op.drop_column("geo_observation_citation", "url_match_version")
