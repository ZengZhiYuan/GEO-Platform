"""Metric covering / partial indexes for Gate C competitor + sentiment.

Revision ID: geo_monitoring_0030_covering
Revises: geo_monitoring_0030
Create Date: 2026-08-02

非破坏：
- 仅补充设计 §14.3 / §14.6 中 Task 12c EXPLAIN 证明的 3 个 partial 索引
- 不 drop/rename 旧表或旧列，不新增外键
- 禁止使用已保留的 Contract 删除 revision 命名
- 无数据 backfill
- revision id 必须 ≤32 字符（alembic_version.version_num）
- create_index 使用 if_not_exists：索引已存在但版本仍停在 0030 时可幂等推进
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0030_covering"
down_revision = "geo_monitoring_0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_geo_observation_brand_obs_mentioned_ranked",
        "geo_observation_brand",
        ["observation_id", "run_brand_scope_id", "rank_no"],
        unique=False,
        if_not_exists=True,
        postgresql_where=sa.text(
            "is_mentioned = true AND rank_no IS NOT NULL"
        ),
        sqlite_where=sa.text("is_mentioned = 1 AND rank_no IS NOT NULL"),
    )
    op.create_index(
        "ix_geo_analysis_state_obs_brand_status",
        "geo_observation_analysis_state",
        ["observation_id", "status"],
        unique=False,
        if_not_exists=True,
        postgresql_where=sa.text(
            "analyzer_code = 'brand' AND observation_brand_id IS NULL"
        ),
        sqlite_where=sa.text(
            "analyzer_code = 'brand' AND observation_brand_id IS NULL"
        ),
    )
    op.create_index(
        "ix_geo_analysis_state_obs_sentiment_status",
        "geo_observation_analysis_state",
        ["observation_id", "observation_brand_id", "status"],
        unique=False,
        if_not_exists=True,
        postgresql_where=sa.text("analyzer_code = 'sentiment'"),
        sqlite_where=sa.text("analyzer_code = 'sentiment'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_geo_analysis_state_obs_sentiment_status",
        table_name="geo_observation_analysis_state",
    )
    op.drop_index(
        "ix_geo_analysis_state_obs_brand_status",
        table_name="geo_observation_analysis_state",
    )
    op.drop_index(
        "ix_geo_observation_brand_obs_mentioned_ranked",
        table_name="geo_observation_brand",
    )
