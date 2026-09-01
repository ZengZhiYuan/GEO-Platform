"""geo_monitoring: 二期竞争周期报告 LLM 信源优化分析审计列。

Revision ID: geo_monitoring_0049
Revises: geo_monitoring_0048
Create Date: 2026-08-24

为 geo_report 增加六个报告 LLM 审计列（competitive_periodic_v2 第 3 章）：

- report_llm_input_snapshot：已脱敏、JSON 可序列化的事实输入；
- report_llm_input_hash：输入快照的规范 JSON SHA256（重试复用判据）；
- report_llm_schema_version：输入/输出 Schema 版本；
- report_llm_result_json：经 Pydantic 校验后的结构化结果；
- report_llm_model / report_llm_generated_at：模型与生成时间。

仅新增列；不删除表、不删除数据、不操作生成域投影表
（其是否还有其他消费者不属于本迁移决策）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0049"
down_revision = "geo_monitoring_0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "geo_report",
        sa.Column("report_llm_input_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column("report_llm_input_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column("report_llm_schema_version", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column("report_llm_result_json", sa.JSON(), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column("report_llm_model", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column(
            "report_llm_generated_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("geo_report", "report_llm_generated_at")
    op.drop_column("geo_report", "report_llm_model")
    op.drop_column("geo_report", "report_llm_result_json")
    op.drop_column("geo_report", "report_llm_schema_version")
    op.drop_column("geo_report", "report_llm_input_hash")
    op.drop_column("geo_report", "report_llm_input_snapshot")
