"""geo_generate_0007: skeleton URL classification reuse index.

Revision ID: geo_generate_0007
Revises: geo_generate_0006
Create Date: 2026-08-10
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "geo_generate_0007"
down_revision: Union[str, Sequence[str], None] = "geo_generate_0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_geo_skeleton_url_classification_project_url_hash",
        "geo_skeleton_url_classification",
        ["project_id", "url_hash"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_url_classification_project_url_hash",
        table_name="geo_skeleton_url_classification",
    )
