"""geo_generate_0008: skeleton guide_markdown replaces guide JSON columns.

Revision ID: geo_generate_0008
Revises: geo_generate_0007
Create Date: 2026-08-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0008"
down_revision = "geo_generate_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("guide_markdown", sa.Text(), nullable=True),
    )
    op.drop_column("geo_skeleton_article_guide", "guide")
    op.drop_column("geo_skeleton_article_guide", "evidence_summary")


def downgrade() -> None:
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("evidence_summary", sa.Text(), nullable=True),
    )
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("guide", JSON_VALUE, nullable=True),
    )
    op.drop_column("geo_skeleton_article_guide", "guide_markdown")
