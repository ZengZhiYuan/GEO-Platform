"""Add provider extras to geo_answer and geo_answer_citation."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0019"
down_revision = "geo_monitoring_0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # geo_answer：对话原文截图 URL 与 provider 返回的整体情感
    op.add_column(
        "geo_answer",
        sa.Column("page_screenshot_url", sa.Text(), nullable=True),
    )
    op.add_column(
        "geo_answer",
        sa.Column("provider_sentiment", sa.String(length=30), nullable=True),
    )
    # geo_answer_citation：引用站点名称与站点图标 URL
    op.add_column(
        "geo_answer_citation",
        sa.Column("site_name", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "geo_answer_citation",
        sa.Column("icon_url", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_answer_citation", "icon_url")
    op.drop_column("geo_answer_citation", "site_name")
    op.drop_column("geo_answer", "provider_sentiment")
    op.drop_column("geo_answer", "page_screenshot_url")
