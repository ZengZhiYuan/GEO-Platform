"""geo_generate: vector_raw_id on material and competitor_kb.

Revision ID: geo_generate_0002
Revises: geo_generate_0001
Create Date: 2026-08-06

只增不删：
- geo_brand_material.vector_raw_id
- geo_competitor_kb.vector_raw_id
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_generate_0002"
down_revision = "geo_generate_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_brand_material",
        sa.Column("vector_raw_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_competitor_kb",
        sa.Column("vector_raw_id", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_competitor_kb", "vector_raw_id")
    op.drop_column("geo_brand_material", "vector_raw_id")
