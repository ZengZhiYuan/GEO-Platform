"""Rebuild geo_llm_call_log as the unified LLM failure audit table.

Revision ID: geo_monitoring_0038
Revises: geo_monitoring_0037
Create Date: 2026-08-10

spec：geo_llm_call_log 空表，删除后按泛化结构重建（来源 / 操作 / 业务实体 /
项目与 Run 快捷关联 / 全阶段失败分类）。不添加外键，保持数据库兼容边界。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0038"
down_revision = "geo_generate_0005"  # 合并 origin/test 后顺延：!107 已把 0005 改接 0037，维持单链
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


def _old_0036_columns() -> list[sa.Column]:
    """0036 的旧表定义，仅用于 downgrade 重建以保持回退一致。"""
    return [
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
    ]


def upgrade() -> None:
    # 运维预检确认表为空并备份后执行；旧表无历史数据，直接删除重建
    op.drop_table("geo_llm_call_log")
    op.create_table(
        "geo_llm_call_log",
        *_common_columns(),
        sa.Column("call_id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("biz_type", sa.String(length=64), nullable=True),
        sa.Column("biz_id", sa.String(length=128), nullable=True),
        sa.Column("project_id", sa.BigInteger(), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column("platform_code", sa.String(length=32), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("template_key", sa.String(length=64), nullable=True),
        sa.Column("prompt_version", sa.String(length=50), nullable=True),
        sa.Column("failure_stage", sa.String(length=20), nullable=False),
        sa.Column("error_category", sa.String(length=20), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("rendered_prompt", sa.Text(), nullable=True),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "repair_attempted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "failure_stage IN ('setup', 'invoke', 'parse')",
            name="ck_geo_llm_call_log_stage",
        ),
        sa.CheckConstraint(
            "error_category IN ('config', 'initialization', 'timeout', "
            "'rate_limited', 'network', 'provider', 'parse', 'validation', 'unknown')",
            name="ck_geo_llm_call_log_category",
        ),
        sa.UniqueConstraint("call_id", name="uq_geo_llm_call_log_call_id"),
    )
    op.create_index("ix_geo_llm_call_log_run", "geo_llm_call_log", ["run_id"])
    op.create_index("ix_geo_llm_call_log_project", "geo_llm_call_log", ["project_id"])
    op.create_index(
        "ix_geo_llm_call_log_tenant_source_created",
        "geo_llm_call_log",
        ["tenant_id", "source", "created_at"],
    )
    op.create_index(
        "ix_geo_llm_call_log_tenant_biz_created",
        "geo_llm_call_log",
        ["tenant_id", "biz_type", "biz_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_geo_llm_call_log_tenant_biz_created", table_name="geo_llm_call_log")
    op.drop_index(
        "ix_geo_llm_call_log_tenant_source_created", table_name="geo_llm_call_log"
    )
    op.drop_index("ix_geo_llm_call_log_project", table_name="geo_llm_call_log")
    op.drop_index("ix_geo_llm_call_log_run", table_name="geo_llm_call_log")
    op.drop_table("geo_llm_call_log")
    # 恢复 0036 旧表定义，使回退到 0037 后模型与表结构一致
    op.create_table(
        "geo_llm_call_log",
        *_old_0036_columns(),
        sa.CheckConstraint(
            "error_category IN "
            "('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')",
            name="ck_geo_llm_call_log_category",
        ),
        sa.UniqueConstraint("run_id", "request_id", name="uq_geo_llm_call_log_run_request"),
    )
    op.create_index("ix_geo_llm_call_log_run", "geo_llm_call_log", ["run_id"])
