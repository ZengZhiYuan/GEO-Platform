"""geo_monitoring: 模力指数 keywordEvaluations 结构化列与可空情感置信度。

Revision ID: geo_monitoring_0059
Revises: geo_monitoring_0058
Create Date: 2026-09-01

采集来源 ``collection_source=molizhishu`` 的品牌评价词权威来源切换为 Provider
``data.keywordEvaluations``（不再调用评价词 LLM）。Adapter 将字段白名单化后经
``PlatformAnswer`` 在采集期写入 ``geo_observation`` 结构化列，分析阶段只校验和落
目标品牌事实：

1. ``geo_observation`` 增加可空 JSON 列 ``provider_keyword_evaluations_json``：
   ``NULL`` 表示字段缺失或外层类型非法；``[]`` 表示 Provider 明确返回空列表；
   非空数组为 ``keyword`` / ``nature`` / ``context`` 三字段白名单快照；
2. ``geo_brand_sentiment_phrase.confidence`` 放宽为可空：Provider 不返回置信度，
   不制造合成置信度，Provider 行写入 ``NULL``（LLM 行继续保存真实 decimal）。

不扫描历史 ``raw_response_json``，不更新历史行，不自动回填；新采集或人工强制重跑
才应用新逻辑。应用回滚不自动 downgrade 数据库：新 Provider 行允许
``confidence=NULL``，回滚前须备份数据库，必要时人工重跑受影响 Run。

SQLite 使用 batch alter 重建表以放宽 NOT NULL；PostgreSQL 直接 ALTER。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_monitoring_0059"
down_revision = "geo_monitoring_0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.add_column(
        "geo_observation",
        sa.Column("provider_keyword_evaluations_json", JSON_VALUE, nullable=True),
    )
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_brand_sentiment_phrase") as batch_op:
            batch_op.alter_column(
                "confidence",
                existing_type=sa.Numeric(8, 4),
                nullable=True,
            )
    else:
        op.alter_column(
            "geo_brand_sentiment_phrase",
            "confidence",
            existing_type=sa.Numeric(8, 4),
            nullable=True,
        )


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0059 has nullable provider sentiment facts; "
        "restore the pre-release database backup instead of downgrading"
    )
