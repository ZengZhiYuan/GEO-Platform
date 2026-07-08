"""Add geo_answer_reasoning table for full reasoning content."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0020"
down_revision = "geo_monitoring_0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 独立表存储 provider 返回的完整推理内容，避免超长 reasoningProcess.content
    # 放入 geo_answer 主表；answer_id 唯一，一条 answer 最多一条 reasoning。
    op.create_table(
        "geo_answer_reasoning",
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
        sa.Column(
            "answer_id",
            sa.BigInteger(),
            sa.ForeignKey("geo_answer.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider_name", sa.String(length=64), nullable=True),
        sa.Column("reasoning_summary", sa.Text(), nullable=True),
        sa.Column("reasoning_content", sa.Text(), nullable=False),
        sa.UniqueConstraint("answer_id", name="uq_geo_answer_reasoning_answer"),
    )


def downgrade() -> None:
    op.drop_table("geo_answer_reasoning")
