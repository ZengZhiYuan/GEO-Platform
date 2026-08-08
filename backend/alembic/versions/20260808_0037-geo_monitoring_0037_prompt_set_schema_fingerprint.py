"""Add nullable schema_fingerprint to geo_prompt_set.

monitor-setup 保存幂等化：PromptSet 版本冻结五维结构配置指纹（平台/目标品牌/
竞品/核心词），草稿发布判定与 active 版本冻结配置比较；存量行为不变。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0037"
down_revision = "geo_monitoring_0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_prompt_set",
        sa.Column("schema_fingerprint", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_prompt_set", "schema_fingerprint")
