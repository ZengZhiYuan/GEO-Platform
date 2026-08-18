"""geo_generate: article workbench + skeleton analysis final schema.

Revision ID: geo_generate_0005
Revises: geo_monitoring_0037
Create Date: 2026-08-10

合并原 geo_generate_0005～0008 为终态单迁移（未合入 test 前压平）：
- 工作台三表：geo_optimization_analysis / geo_optimization_issue / geo_generate_article
- 骨架三表：geo_skeleton_analysis_run / geo_skeleton_url_classification /
  geo_skeleton_article_guide（直接含 guide_markdown，无 guide / evidence_summary）
- URL 分类复用索引：ix_geo_skeleton_url_classification_project_url_hash
- 全部关联 ID 为普通 BIGINT，不创建数据库外键

接在 geo_monitoring_0037 之后，避免与监测侧 0036/0037 形成双 head。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0005"
down_revision = "geo_monitoring_0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "geo_optimization_analysis",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("target_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("period_end", sa.DateTime(), nullable=False),
        sa.Column("monitor_run_ids", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("reason_model", sa.String(length=255), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_optimization_analysis_status",
        ),
        sa.CheckConstraint(
            "period_end > period_start",
            name="ck_geo_optimization_analysis_period",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_optimization_analysis_project_status_period",
        "geo_optimization_analysis",
        ["project_id", "status", "period_end", "completed_at", "id"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_project_period",
        "geo_optimization_analysis",
        ["project_id", "period_start", "period_end"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_status_created",
        "geo_optimization_analysis",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_geo_optimization_analysis_tenant_project",
        "geo_optimization_analysis",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_optimization_issue",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("analysis_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_text", sa.Text(), nullable=False),
        sa.Column("prompt_type", sa.String(length=50), nullable=False),
        sa.Column("prompt_type_label", sa.String(length=100), nullable=False),
        sa.Column("core_keyword_id", sa.BigInteger(), nullable=True),
        sa.Column("core_keyword", sa.String(length=100), nullable=True),
        sa.Column("contains_brand", sa.Boolean(), nullable=False),
        sa.Column("platform_results", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("reason_prompt", JSON_VALUE, nullable=False),
        sa.Column("optimization_reason", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "priority IN ('high','medium','low')",
            name="ck_geo_optimization_issue_priority",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "analysis_id",
            "prompt_id",
            name="uq_geo_optimization_issue_analysis_prompt",
        ),
    )
    op.create_index(
        "ix_geo_optimization_issue_analysis",
        "geo_optimization_issue",
        ["analysis_id", "id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_project_analysis",
        "geo_optimization_issue",
        ["project_id", "analysis_id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_project_prompt_history",
        "geo_optimization_issue",
        ["project_id", "prompt_id", "analysis_id"],
    )
    op.create_index(
        "ix_geo_optimization_issue_tenant_project",
        "geo_optimization_issue",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_generate_article",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("target_brand_id", sa.BigInteger(), nullable=False),
        sa.Column("optimization_analysis_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "optimization_issue_ids",
            JSON_VALUE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("optimization_snapshot", JSON_VALUE, nullable=False),
        sa.Column("publication_source", JSON_VALUE, nullable=False),
        sa.Column("adapted_platform", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("article_type", JSON_VALUE, nullable=False),
        sa.Column("image", JSON_VALUE, server_default=sa.text("'[]'"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("content_markdown", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("generation_started_at", sa.DateTime(), nullable=True),
        sa.Column("generation_completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','generating','completed','failed')",
            name="ck_geo_generate_article_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_generate_article_project_created",
        "geo_generate_article",
        ["project_id", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_project_status_created",
        "geo_generate_article",
        ["project_id", "status", "created_at", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_analysis",
        "geo_generate_article",
        ["optimization_analysis_id", "id"],
    )
    op.create_index(
        "ix_geo_generate_article_tenant_project",
        "geo_generate_article",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "geo_skeleton_analysis_run",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("window_end", sa.DateTime(), nullable=False),
        sa.Column("top_n", sa.Integer(), nullable=False),
        sa.Column("params", JSON_VALUE, nullable=True),
        sa.Column("source_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("url_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("url_classified", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "url_classification_failed",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("combo_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("combo_succeeded", sa.Integer(), server_default="0", nullable=False),
        sa.Column("combo_skipped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','partial_success','failed')",
            name="ck_geo_skeleton_analysis_run_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geo_skeleton_analysis_run_project_status",
        "geo_skeleton_analysis_run",
        ["project_id", "status"],
    )
    op.create_index(
        "ix_geo_skeleton_analysis_run_project_created",
        "geo_skeleton_analysis_run",
        ["project_id", "created_at"],
    )

    op.create_table(
        "geo_skeleton_url_classification",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("normalized_domain", sa.String(length=255), nullable=False),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column("url_hash", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("article_type_code", sa.String(length=64), nullable=True),
        sa.Column("citation_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ai_platform_counts", JSON_VALUE, nullable=True),
        sa.Column("quoted_texts", JSON_VALUE, nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column(
            "classification_prompt_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
        sa.Column(
            "fetch_status",
            sa.String(length=20),
            server_default="not_attempted",
            nullable=False,
        ),
        sa.Column("fetch_method", sa.String(length=20), nullable=True),
        sa.Column("fetch_error", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "fetch_status IN ('not_attempted','succeeded','skipped')",
            name="ck_geo_skeleton_url_classification_fetch_status",
        ),
        sa.CheckConstraint(
            "fetch_status != 'succeeded' OR fetch_method IS NOT NULL",
            name="ck_geo_skeleton_url_classification_fetch_method",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id",
            "url_hash",
            name="uq_geo_skeleton_url_classification_run_url_hash",
        ),
    )
    op.create_index(
        "ix_geo_skeleton_url_classification_run_domain_type",
        "geo_skeleton_url_classification",
        ["run_id", "normalized_domain", "article_type_code"],
    )
    op.create_index(
        "ix_geo_skeleton_url_classification_project_domain",
        "geo_skeleton_url_classification",
        ["project_id", "normalized_domain"],
    )
    op.create_index(
        "ix_geo_skeleton_url_classification_project_url_hash",
        "geo_skeleton_url_classification",
        ["project_id", "url_hash"],
    )

    op.create_table(
        "geo_skeleton_article_guide",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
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
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("normalized_domain", sa.String(length=255), nullable=False),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("article_type_code", sa.String(length=64), nullable=False),
        sa.Column("article_type_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column("url_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("citation_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ai_platform_counts", JSON_VALUE, nullable=True),
        sa.Column("fetch_total", sa.Integer(), nullable=True),
        sa.Column("fetch_attempted", sa.Integer(), nullable=True),
        sa.Column("fetch_succeeded", sa.Integer(), nullable=True),
        sa.Column("fetch_skipped", sa.Integer(), nullable=True),
        sa.Column("fetch_method_counts", JSON_VALUE, nullable=True),
        sa.Column("guide_markdown", sa.Text(), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint(
            "status IN ('succeeded','skipped')",
            name="ck_geo_skeleton_article_guide_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id",
            "normalized_domain",
            "article_type_code",
            name="uq_geo_skeleton_article_guide_run_domain_type",
        ),
    )
    op.create_index(
        "ix_geo_skeleton_article_guide_project_domain_type",
        "geo_skeleton_article_guide",
        ["project_id", "normalized_domain", "article_type_code"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_article_guide_project_domain_type",
        table_name="geo_skeleton_article_guide",
    )
    op.drop_table("geo_skeleton_article_guide")

    op.drop_index(
        "ix_geo_skeleton_url_classification_project_url_hash",
        table_name="geo_skeleton_url_classification",
    )
    op.drop_index(
        "ix_geo_skeleton_url_classification_project_domain",
        table_name="geo_skeleton_url_classification",
    )
    op.drop_index(
        "ix_geo_skeleton_url_classification_run_domain_type",
        table_name="geo_skeleton_url_classification",
    )
    op.drop_table("geo_skeleton_url_classification")

    op.drop_index(
        "ix_geo_skeleton_analysis_run_project_created",
        table_name="geo_skeleton_analysis_run",
    )
    op.drop_index(
        "ix_geo_skeleton_analysis_run_project_status",
        table_name="geo_skeleton_analysis_run",
    )
    op.drop_table("geo_skeleton_analysis_run")

    op.drop_index("ix_geo_generate_article_tenant_project", table_name="geo_generate_article")
    op.drop_index("ix_geo_generate_article_analysis", table_name="geo_generate_article")
    op.drop_index(
        "ix_geo_generate_article_project_status_created",
        table_name="geo_generate_article",
    )
    op.drop_index("ix_geo_generate_article_project_created", table_name="geo_generate_article")
    op.drop_table("geo_generate_article")

    op.drop_index("ix_geo_optimization_issue_tenant_project", table_name="geo_optimization_issue")
    op.drop_index(
        "ix_geo_optimization_issue_project_prompt_history",
        table_name="geo_optimization_issue",
    )
    op.drop_index(
        "ix_geo_optimization_issue_project_analysis",
        table_name="geo_optimization_issue",
    )
    op.drop_index("ix_geo_optimization_issue_analysis", table_name="geo_optimization_issue")
    op.drop_table("geo_optimization_issue")

    op.drop_index(
        "ix_geo_optimization_analysis_tenant_project",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_status_created",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_project_period",
        table_name="geo_optimization_analysis",
    )
    op.drop_index(
        "ix_geo_optimization_analysis_project_status_period",
        table_name="geo_optimization_analysis",
    )
    op.drop_table("geo_optimization_analysis")
