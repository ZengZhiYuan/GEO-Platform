"""geo_generate: 骨架周配置推送中台的追溯记录表。

Revision ID: geo_generate_0012
Revises: geo_generate_0011
Create Date: 2026-10-17

新建 ``geo_skeleton_week_config_push``：骨架 run 收尾向中台（文案生成系统）
推送周写作配置的每次尝试落一行（含登录失败），供追溯与中台对账：

- ``run_id`` 逻辑关联骨架 run（无外键，沿用 guide↔task 模式，run 软删不丢归属）；
- ``request_payload`` 存实际发出的完整请求体（对账事实源）；
- ``status`` 仅 ``succeeded`` / ``failed``；同 run 幂等查询走 ``(run_id, status)`` 索引；
- 公共审计字段与模型基类（``app.models.base.BaseModel``）一致。

只建表，无数据回填；downgrade 删表。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# 与 geo_generate/models.py 的 JSON_VALUE（JSONB / SQLite JSON 变体）保持一致
JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

revision = "geo_generate_0012"
down_revision = "geo_generate_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "geo_skeleton_week_config_push",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_deleted", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("request_payload", JSON_VALUE, nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("business_code", sa.Integer(), nullable=True),
        sa.Column("response_summary", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('succeeded','failed')",
            name="ck_geo_skeleton_week_config_push_status",
        ),
    )
    op.create_index(
        "ix_geo_skeleton_week_config_push_run",
        "geo_skeleton_week_config_push",
        ["run_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_skeleton_week_config_push_run", table_name="geo_skeleton_week_config_push"
    )
    op.drop_table("geo_skeleton_week_config_push")
