"""geo_monitoring: 二期竞争周期报告（模板元数据 / 投影 / 行动项 / 订阅）。

Revision ID: geo_monitoring_0047
Revises: geo_monitoring_0046
Create Date: 2026-08-21

本迁移合并了二期报告实施过程中的全部结构变更（原 0047-0050 四个版本，
同分支未合入未执行，合并为一个版本）：

1. geo_report 新增 template_code（varchar(64)，非空，默认 structured）、
   data_scope_snapshot（JSON）、data_completeness（varchar(16)）；历史行回填
   structured；周期唯一约束加入 template_code（同周期一期/二期报告可并存）。
2. 新建 geo_report_generation_projection：GEO 生成域（优化分析 / 文章生成）向
   监测域写入脱敏快照，二期报告只读本表与监测事实；(project_id, source_type,
   source_id) 唯一，source_type ∈ optimization_analysis/article，审计时间列
   使用 TIMESTAMPTZ（新增投影表约定）。
3. 新建 geo_report_operational_action：人工运营行动项（目标/实际结果字段隔离）。
4. 新建 geo_report_template_subscription：二期模板订阅（仅 competitive_periodic_v2
   + weekly/monthly/quarterly；prompt_ids 勾选配置，空 = 默认全量）。

说明：内容发布计划（2.3 排期）本期不上线，不建表；返稿事实统一由作品表
geo_tracked_work（published_at 发布/返稿窗口）提供，不建平行台账表。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0047"
down_revision = "geo_monitoring_0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BASE_COLUMNS = (
    sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    ),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False
    ),
    sa.Column("tenant_id", sa.BigInteger(), nullable=True),
    sa.Column("created_by", sa.BigInteger(), nullable=True),
    sa.Column("updated_by", sa.BigInteger(), nullable=True),
)


def upgrade() -> None:
    # ---------- 1) geo_report 模板元数据 ----------
    op.add_column(
        "geo_report",
        sa.Column("template_code", sa.String(length=64), server_default="structured", nullable=False),
    )
    op.add_column(
        "geo_report",
        sa.Column("data_scope_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        "geo_report",
        sa.Column("data_completeness", sa.String(length=16), nullable=True),
    )
    # 显式回填历史数据（server_default 已覆盖，双保险）
    op.execute(
        "UPDATE geo_report SET template_code = 'structured' WHERE template_code IS NULL"
    )
    # 周期唯一键加入 template_code：先删旧约束再建新约束
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        ["project_id", "report_type", "period_start", "period_end", "format", "template_code"],
    )

    # ---------- 2) 生成域报告只读投影表 ----------
    op.create_table(
        "geo_report_generation_projection",
        *_BASE_COLUMNS,
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("source_status", sa.String(length=32), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("snapshot_json", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "source_type",
            "source_id",
            name="uq_geo_report_generation_projection_source",
        ),
        sa.CheckConstraint(
            "source_type IN ('optimization_analysis', 'article')",
            name="ck_geo_report_generation_projection_source_type",
        ),
    )
    op.create_index(
        "ix_geo_report_generation_projection_project_type",
        "geo_report_generation_projection",
        ["project_id", "source_type"],
    )
    op.create_index(
        "ix_geo_report_generation_projection_tenant",
        "geo_report_generation_projection",
        ["tenant_id"],
    )

    # ---------- 3) 运营行动项表 ----------
    op.create_table(
        "geo_report_operational_action",
        *_BASE_COLUMNS,
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("priority", sa.String(length=8), nullable=False),
        sa.Column("action_type", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("linked_source_domain", sa.String(length=255), nullable=True),
        sa.Column("optimization_issue_id", sa.BigInteger(), nullable=True),
        sa.Column("article_id", sa.BigInteger(), nullable=True),
        sa.Column("tracked_work_id", sa.BigInteger(), nullable=True),
        sa.Column("target_prompt_ids", sa.JSON(), nullable=True),
        sa.Column("target_platform_codes", sa.JSON(), nullable=True),
        sa.Column("expected_metrics", sa.JSON(), nullable=True),
        sa.Column("owner", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_summary", sa.Text(), nullable=True),
        sa.Column("actual_metric_snapshot", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("priority IN ('P0', 'P1', 'P2')", name="ck_geo_report_action_priority"),
        sa.CheckConstraint(
            "action_type IN ('source', 'content', 'publication', 'other')",
            name="ck_geo_report_action_type",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'planned', 'in_progress', 'completed', 'cancelled')",
            name="ck_geo_report_action_status",
        ),
    )
    op.create_index(
        "ix_geo_report_action_project_period",
        "geo_report_operational_action",
        ["project_id", "period_start", "period_end"],
    )
    op.create_index(
        "ix_geo_report_action_tenant", "geo_report_operational_action", ["tenant_id"]
    )

    # ---------- 4) 二期模板订阅表 ----------
    op.create_table(
        "geo_report_template_subscription",
        *_BASE_COLUMNS,
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("template_code", sa.String(length=64), nullable=False),
        sa.Column("report_type", sa.String(length=20), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        # 勾选的 Prompt ID 列表；空/None 表示默认全量（所有活跃 Prompt）
        sa.Column("prompt_ids", sa.JSON(), nullable=True),
        sa.Column("location_label", sa.String(length=255), nullable=True),
        sa.Column("display_title", sa.String(length=255), nullable=True),
        sa.Column("display_subtitle", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "template_code",
            "report_type",
            name="uq_geo_report_template_subscription",
        ),
        sa.CheckConstraint(
            "template_code = 'competitive_periodic_v2'",
            name="ck_geo_report_subscription_template",
        ),
        sa.CheckConstraint(
            "report_type IN ('weekly', 'monthly', 'quarterly')",
            name="ck_geo_report_subscription_type",
        ),
    )
    op.create_index(
        "ix_geo_report_subscription_enabled",
        "geo_report_template_subscription",
        ["template_code", "report_type", "enabled"],
    )
    op.create_index(
        "ix_geo_report_subscription_tenant",
        "geo_report_template_subscription",
        ["tenant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_report_subscription_tenant",
        table_name="geo_report_template_subscription",
    )
    op.drop_index(
        "ix_geo_report_subscription_enabled",
        table_name="geo_report_template_subscription",
    )
    op.drop_table("geo_report_template_subscription")
    op.drop_index("ix_geo_report_action_tenant", table_name="geo_report_operational_action")
    op.drop_index(
        "ix_geo_report_action_project_period",
        table_name="geo_report_operational_action",
    )
    op.drop_table("geo_report_operational_action")
    op.drop_index(
        "ix_geo_report_generation_projection_tenant",
        table_name="geo_report_generation_projection",
    )
    op.drop_index(
        "ix_geo_report_generation_projection_project_type",
        table_name="geo_report_generation_projection",
    )
    op.drop_table("geo_report_generation_projection")
    op.drop_constraint("uq_geo_report_period", "geo_report", type_="unique")
    op.create_unique_constraint(
        "uq_geo_report_period",
        "geo_report",
        ["project_id", "report_type", "period_start", "period_end", "format"],
    )
    op.drop_column("geo_report", "data_completeness")
    op.drop_column("geo_report", "data_scope_snapshot")
    op.drop_column("geo_report", "template_code")
