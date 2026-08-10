"""Add geo_llm_call_log table for LLM failure diagnostics.

Revision ID: geo_monitoring_0036
Revises: geo_generate_0004
Create Date: 2026-08-07

spec 决策：run_id 不加外键（仅普通索引）；error_category 用 CheckConstraint。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0036"
down_revision = "geo_generate_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _common_columns() -> list[sa.Column]:
    return [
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
    ]


def upgrade() -> None:
    op.create_table(
        "geo_llm_call_log",
        *_common_columns(),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("agent_code", sa.String(length=64), nullable=False),
        sa.Column("platform_code", sa.String(length=32), nullable=True),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=50), nullable=True),
        sa.Column("error_category", sa.String(length=20), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("rendered_prompt", sa.Text(), nullable=True),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column(
            "repair_attempted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "error_category IN "
            "('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')",
            name="ck_geo_llm_call_log_category",
        ),
        sa.UniqueConstraint("run_id", "request_id", name="uq_geo_llm_call_log_run_request"),
    )
    op.create_index("ix_geo_llm_call_log_run", "geo_llm_call_log", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_geo_llm_call_log_run", table_name="geo_llm_call_log")
    op.drop_table("geo_llm_call_log")
