"""Add is_citation flag to geo_answer_citation."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0024"
down_revision = "geo_monitoring_0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 模力指数采集链路以 referenceList 为基底落库：未在 citationList 中匹配到的来源
    # 标记为 is_citation=false（参考资料），匹配到的标记为 is_citation=true（正文引用）。
    # 历史行全部为 citationList 来源，server_default=true 回填即可对齐既有口径。
    op.add_column(
        "geo_answer_citation",
        sa.Column(
            "is_citation",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("geo_answer_citation", "is_citation")
