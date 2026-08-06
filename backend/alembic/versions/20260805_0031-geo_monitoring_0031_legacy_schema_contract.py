"""Legacy schema contract: drop 12 legacy tables, rename sentiment phrase table.

Revision ID: geo_monitoring_0031
Revises: geo_monitoring_0030_covering
Create Date: 2026-08-05

破坏性迁移（设计 §3.1 / §3.2 / §6.3 / §7）：
- 按 L1→L5 顺序物理删除 12 张旧事实/聚合表；存活表不存在指向被删表的外键，
  因此不执行任何级联删除，也不允许使用级联 DROP。
- 同一事务内先 DROP 旧 `geo_brand_sentiment_phrase`，再把
  `geo_observation_sentiment_phrase` 重命名为最终名称 `geo_brand_sentiment_phrase`。
- 不删除/重命名存活表或列，不新增外键，不回填，不动 identity/sequence。
- downgrade 不恢复数据（数据已物理删除），仅抛错要求从备份恢复。
"""

from collections.abc import Sequence

from alembic import op

revision = "geo_monitoring_0031"
down_revision = "geo_monitoring_0030_covering"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # L1：被 geo_answer 指向的子表（FK → geo_answer）
    op.drop_table("geo_answer_citation")
    op.drop_table("geo_answer_brand_result")
    op.drop_table("geo_answer_reasoning")
    op.drop_table("geo_answer_provider_brand_ranking")
    # L2：旧情感表（FK → answer/project/run/prompt/brand）
    op.drop_table("geo_brand_sentiment_extraction")
    op.drop_table("geo_brand_sentiment_phrase")  # 旧表，先删后重命名
    # L3：回答主表
    op.drop_table("geo_answer")
    # L4：旧查询任务表（Answer FK → query_task 已先删；无存活表指向）
    op.drop_table("geo_query_task")
    # L5：旧聚合/快照表
    op.drop_table("geo_metric_snapshot")
    op.drop_table("geo_platform_analysis")
    op.drop_table("geo_source_stat")
    op.drop_table("geo_prompt_competitiveness")
    # 重命名：新情感表到最终名称（设计 §3.2）
    op.rename_table("geo_observation_sentiment_phrase", "geo_brand_sentiment_phrase")


def downgrade() -> None:
    # 不恢复：数据已物理删除，downgrade 只重建空表结构（设计 §7）
    raise NotImplementedError("Contract migration is destructive; restore from backup")
