"""geo_generate: SkeletonArticleGuide 增加 guide_json 与 llm_input_url_ids。

Revision ID: geo_generate_0007
Revises: geo_monitoring_0042
Create Date: 2026-08-13

骨架组合程序提取与结构化合成持久化两列可空 JSON 字段：
- guide_json: 结构化骨架与填充建议（schema_version=1）
- llm_input_url_ids: 最终参与 JSON / Markdown 两阶段 LLM 输入的 URL 主键 id 集合

历史行（已有 guide_markdown 但无 guide_json）保持 NULL，不回填。
仅 add_column，无默认值、索引或约束变更；downgrade 直接 drop_column。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_generate_0007"
down_revision = "geo_monitoring_0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 与 geo_generate/models.py 的 JSON_VALUE（JSONB / SQLite JSON 变体）保持一致
JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("guide_json", JSON_VALUE, nullable=True),
    )
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("llm_input_url_ids", JSON_VALUE, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("geo_skeleton_article_guide", "llm_input_url_ids")
    op.drop_column("geo_skeleton_article_guide", "guide_json")
