"""geo_generate: brand KB tables + geo_brand.logo_oss_id.

Revision ID: geo_generate_0001
Revises: geo_monitoring_0030_covering
Create Date: 2026-08-05

只增不删：
- 为现有 geo_brand 增加 logo_oss_id
- 创建品牌知识库八张业务表（素材、统一处理任务、知识项、知识版本、
  竞品信息、图片分组、图片、链接）
- 全部关联 ID 均为普通 BIGINT 字段，不创建数据库外键或级联规则，
  引用完整性由应用/仓储层负责（对齐设计说明书第 6 章、第 9.2 节）
- 建表与索引顺序对齐设计说明书第 11 章：先建齐八张表（仅列与主键），
  再统一创建全部普通索引、唯一索引、部分唯一索引与 CHECK
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0001"
down_revision = "geo_monitoring_0030_covering"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def _base_columns() -> list[sa.Column]:
    return [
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
    ]


def upgrade() -> None:
    # 1. geo_brand 新增字段
    op.add_column(
        "geo_brand",
        sa.Column("logo_oss_id", sa.String(length=128), nullable=True),
    )

    # 2-9. 建齐八张业务表：仅列与主键，索引/唯一约束/CHECK 统一在建表之后创建
    op.create_table(
        "geo_brand_material",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("material_type", sa.String(length=32), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("oss_id", sa.String(length=128), nullable=True),
        sa.Column("parsed_content", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("parsed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_brand_kb_task",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_id", sa.BigInteger(), nullable=False),
        sa.Column("task_type", sa.String(length=20), nullable=False),
        sa.Column("trigger_type", sa.String(length=32), nullable=False),
        sa.Column("trigger_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "source_material_ids",
            JSON_VALUE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "retry_count",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_brand_kb_item",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_id", sa.BigInteger(), nullable=False),
        sa.Column("kb_key", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="empty",
            nullable=False,
        ),
        sa.Column(
            "update_mode",
            sa.String(length=20),
            server_default="auto",
            nullable=False,
        ),
        sa.Column("current_revision_id", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_brand_kb_revision",
        *_base_columns(),
        sa.Column("kb_item_id", sa.BigInteger(), nullable=False),
        sa.Column("task_id", sa.BigInteger(), nullable=False),
        sa.Column("origin_type", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="building",
            nullable=False,
        ),
        sa.Column("model_name", sa.String(length=255), nullable=True),
        sa.Column("prompt_version", sa.String(length=128), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_competitor_kb",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_id", sa.BigInteger(), nullable=False),
        sa.Column("aliases", sa.Text(), nullable=True),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("vector_content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_kb_image_group",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_kb_image",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_id", sa.BigInteger(), nullable=False),
        sa.Column("group_id", sa.BigInteger(), nullable=True),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("oss_id", sa.String(length=128), nullable=False),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "geo_kb_link",
        *_base_columns(),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("brand_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    # 10. 全部八张表建齐后，统一创建普通索引、唯一索引、部分唯一索引、CHECK

    # geo_brand_material
    op.create_check_constraint(
        "ck_geo_brand_material_status",
        "geo_brand_material",
        "status IN ('pending','parsing','ready','parse_failed',"
        "'deleting','deleted','deletion_failed')",
    )
    op.create_check_constraint(
        "ck_geo_brand_material_file_size",
        "geo_brand_material",
        "file_size_bytes >= 0",
    )
    op.create_check_constraint(
        "ck_geo_brand_material_source",
        "geo_brand_material",
        "(source_url IS NOT NULL) OR (oss_id IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_geo_brand_material_content_hash_len",
        "geo_brand_material",
        "content_hash IS NULL OR length(content_hash) = 64",
    )
    op.create_index(
        "ix_geo_brand_material_scope_status",
        "geo_brand_material",
        ["project_id", "brand_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_material_brand_updated",
        "geo_brand_material",
        ["brand_id", "updated_at"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_material_content_hash",
        "geo_brand_material",
        ["content_hash"],
        unique=False,
    )

    # geo_brand_kb_task
    op.create_check_constraint(
        "ck_geo_brand_kb_task_task_type",
        "geo_brand_kb_task",
        "task_type IN ('target_kb','competitor_kb')",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_task_trigger_type",
        "geo_brand_kb_task",
        "trigger_type IN ('ai_summarize','material_deleted','manual_edited',"
        "'competitor_created','competitor_updated','competitor_deleted')",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_task_status",
        "geo_brand_kb_task",
        "status IN ('pending','rebuilding','vectorizing','success','failed')",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_task_retry_count",
        "geo_brand_kb_task",
        "retry_count >= 0 AND retry_count <= 3",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_task_input_hash_len",
        "geo_brand_kb_task",
        "length(input_hash) = 64",
    )
    op.create_index(
        "ix_geo_brand_kb_task_scope_status",
        "geo_brand_kb_task",
        ["project_id", "brand_id", "task_type", "status"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_kb_task_trigger",
        "geo_brand_kb_task",
        ["trigger_type", "trigger_id"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_kb_task_created",
        "geo_brand_kb_task",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "uq_geo_brand_kb_task_running",
        "geo_brand_kb_task",
        ["project_id", "brand_id", "task_type"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('rebuilding', 'vectorizing') AND is_deleted = false"
        ),
        sqlite_where=sa.text(
            "status IN ('rebuilding', 'vectorizing') AND is_deleted = 0"
        ),
    )

    # geo_brand_kb_item
    op.create_unique_constraint(
        "uq_geo_brand_kb_item_scope_key",
        "geo_brand_kb_item",
        ["project_id", "brand_id", "kb_key"],
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_item_status",
        "geo_brand_kb_item",
        "status IN ('active','empty')",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_item_update_mode",
        "geo_brand_kb_item",
        "update_mode IN ('auto','manual_locked')",
    )
    op.create_index(
        "ix_geo_brand_kb_item_scope_mode",
        "geo_brand_kb_item",
        ["project_id", "brand_id", "update_mode"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_kb_item_current_revision",
        "geo_brand_kb_item",
        ["current_revision_id"],
        unique=False,
    )

    # geo_brand_kb_revision
    op.create_check_constraint(
        "ck_geo_brand_kb_revision_origin_type",
        "geo_brand_kb_revision",
        "origin_type IN ('ai','manual')",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_revision_status",
        "geo_brand_kb_revision",
        "status IN ('building','ready','failed')",
    )
    op.create_check_constraint(
        "ck_geo_brand_kb_revision_content_hash_len",
        "geo_brand_kb_revision",
        "content_hash IS NULL OR length(content_hash) = 64",
    )
    op.create_index(
        "ix_geo_brand_kb_revision_item_created",
        "geo_brand_kb_revision",
        ["kb_item_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_geo_brand_kb_revision_task",
        "geo_brand_kb_revision",
        ["task_id"],
        unique=False,
    )
    op.create_index(
        "uq_geo_brand_kb_revision_task_item_ready",
        "geo_brand_kb_revision",
        ["task_id", "kb_item_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ready' AND is_deleted = false"),
        sqlite_where=sa.text("status = 'ready' AND is_deleted = 0"),
    )

    # geo_competitor_kb
    op.create_unique_constraint(
        "uq_geo_competitor_kb_brand", "geo_competitor_kb", ["brand_id"]
    )
    op.create_check_constraint(
        "ck_geo_competitor_kb_content_hash_len",
        "geo_competitor_kb",
        "length(content_hash) = 64",
    )
    op.create_index(
        "ix_geo_competitor_kb_project",
        "geo_competitor_kb",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        "ix_geo_competitor_kb_content_hash",
        "geo_competitor_kb",
        ["content_hash"],
        unique=False,
    )
    op.create_index(
        "ix_geo_competitor_kb_url",
        "geo_competitor_kb",
        ["project_id", "url"],
        unique=False,
    )

    # geo_kb_image_group
    op.create_index(
        "uq_geo_kb_image_group_project_name",
        "geo_kb_image_group",
        ["project_id", "name"],
        unique=True,
        postgresql_where=sa.text("is_deleted = false"),
        sqlite_where=sa.text("is_deleted = 0"),
    )
    op.create_index(
        "ix_geo_kb_image_group_project_sort",
        "geo_kb_image_group",
        ["project_id", "sort_order", "id"],
        unique=False,
    )

    # geo_kb_image
    op.create_index(
        "ix_geo_kb_image_brand_sort",
        "geo_kb_image",
        ["brand_id", "sort_order", "id"],
        unique=False,
    )
    op.create_index(
        "ix_geo_kb_image_project_group",
        "geo_kb_image",
        ["project_id", "group_id"],
        unique=False,
    )
    op.create_index(
        "ix_geo_kb_image_group",
        "geo_kb_image",
        ["group_id"],
        unique=False,
    )

    # geo_kb_link
    op.create_index(
        "ix_geo_kb_link_brand_updated",
        "geo_kb_link",
        ["brand_id", "updated_at"],
        unique=False,
    )
    op.create_index(
        "ix_geo_kb_link_project",
        "geo_kb_link",
        ["project_id"],
        unique=False,
    )


def downgrade() -> None:
    # 表所属的索引、唯一约束、CHECK 均随 drop_table 级联移除，
    # 因此逆序 drop 八张表即可，无需逐条 drop 索引/约束
    op.drop_table("geo_kb_link")
    op.drop_table("geo_kb_image")
    op.drop_table("geo_kb_image_group")
    op.drop_table("geo_competitor_kb")
    op.drop_table("geo_brand_kb_revision")
    op.drop_table("geo_brand_kb_item")
    op.drop_table("geo_brand_kb_task")
    op.drop_table("geo_brand_material")

    op.drop_column("geo_brand", "logo_oss_id")
