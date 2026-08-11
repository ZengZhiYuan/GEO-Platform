"""Add nullable repair diagnostics columns to geo_llm_call_log.

域名分类结构化输出加固：失败审计需要区分首次解析错误与 repair 阶段
的原文 / 解析错误。三个字段均可空：未调用 repair 或 repair 无响应时为
NULL，repair 返回空字符串时存为空字符串（与 NULL 可区分）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0040"
down_revision = "geo_monitoring_0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_llm_call_log",
        sa.Column("initial_parse_error", sa.Text(), nullable=True),
    )
    op.add_column(
        "geo_llm_call_log",
        sa.Column("repair_raw_response", sa.Text(), nullable=True),
    )
    op.add_column(
        "geo_llm_call_log",
        sa.Column("repair_parse_error", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_llm_call_log", "repair_parse_error")
    op.drop_column("geo_llm_call_log", "repair_raw_response")
    op.drop_column("geo_llm_call_log", "initial_parse_error")
