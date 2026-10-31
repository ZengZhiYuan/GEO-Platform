"""geo_monitoring: 评价词引用溯源关联表与解析元数据。

Revision ID: geo_monitoring_0065
Revises: geo_generate_0014
Create Date: 2026-10-31

第一期“评价词引用溯源”只新增确定性关联事实，不抓取文章、不调用 LLM：

1. ``geo_observation_citation`` 增加可空 ``provider_index`` 与
   ``citation_no_source``（``provider_index`` / ``adapter_index`` /
   ``generated``）；旧行为 NULL 表示编号来源未知，迁移不回填、不把历史编号
   提升为可信编号。
2. ``geo_brand_sentiment_phrase`` 增加可空 ``citation_resolution_json``；
   NULL 表示尚未处理，内容只保存状态、输入指纹、问题编号及原因，不保存 URL。
3. 新建 ``geo_brand_sentiment_phrase_citation``：仅保存当前有效关联，
   ``(phrase_id, citation_id)`` 唯一；不建物理外键，索引按评价词、引用与
   项目/回答反查。

应用回滚不默认 downgrade 数据库：关联表与解析元数据均可丢弃后重建，但
迁移本身按项目约定拒绝自动降级，须先备份并按发布流程人工处理。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "geo_monitoring_0065"
down_revision = "geo_generate_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")
_FACT_ID_RANGE = "id BETWEEN 100000000000 AND 999999999999"


def _fact_col_range(column: str) -> str:
    return f"{column} BETWEEN 100000000000 AND 999999999999"


def upgrade() -> None:
    op.add_column(
        "geo_observation_citation",
        sa.Column("provider_index", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_observation_citation",
        sa.Column("citation_no_source", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "geo_brand_sentiment_phrase",
        sa.Column("citation_resolution_json", JSON_VALUE, nullable=True),
    )
    op.create_table(
        "geo_brand_sentiment_phrase_citation",
        sa.Column(
            "id",
            sa.BigInteger(),
            primary_key=True,
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("phrase_id", sa.BigInteger(), nullable=False),
        sa.Column("citation_id", sa.BigInteger(), nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("match_method", sa.String(length=32), nullable=False),
        sa.Column("marker_no", sa.Integer(), nullable=False),
        sa.Column("marker_kind", sa.String(length=16), nullable=False),
        sa.Column("evidence_hash", sa.String(length=64), nullable=False),
        sa.Column("answer_text_hash", sa.String(length=64), nullable=False),
        sa.Column("marker_occurrences_json", JSON_VALUE, nullable=False),
        sa.Column("resolver_version", sa.String(length=64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.CheckConstraint(
            _FACT_ID_RANGE,
            name="ck_geo_brand_sentiment_phrase_citation_id_range",
        ),
        sa.CheckConstraint(
            _fact_col_range("phrase_id"),
            name="ck_geo_brand_sentiment_phrase_citation_phrase_id_range",
        ),
        sa.CheckConstraint(
            _fact_col_range("citation_id"),
            name="ck_geo_brand_sentiment_phrase_citation_citation_id_range",
        ),
        sa.CheckConstraint(
            _fact_col_range("observation_id"),
            name="ck_geo_brand_sentiment_phrase_citation_observation_id_range",
        ),
        sa.CheckConstraint(
            "match_method IN ('evidence_marker')",
            name="ck_geo_brand_sentiment_phrase_citation_match_method",
        ),
        sa.CheckConstraint(
            "marker_kind IN ('citation', 'reference')",
            name="ck_geo_brand_sentiment_phrase_citation_marker_kind",
        ),
        sa.CheckConstraint(
            "marker_no > 0",
            name="ck_geo_brand_sentiment_phrase_citation_marker_no",
        ),
        sa.CheckConstraint(
            "generation >= 1",
            name="ck_geo_brand_sentiment_phrase_citation_generation",
        ),
        sa.UniqueConstraint(
            "phrase_id",
            "citation_id",
            name="uq_geo_brand_sentiment_phrase_citation_pair",
        ),
    )
    op.create_index(
        "ix_geo_brand_sentiment_phrase_citation_citation",
        "geo_brand_sentiment_phrase_citation",
        ["citation_id"],
    )
    op.create_index(
        "ix_geo_brand_sentiment_phrase_citation_project_observation",
        "geo_brand_sentiment_phrase_citation",
        ["project_id", "observation_id"],
    )
    op.create_index(
        "ix_geo_brand_sentiment_phrase_citation_phrase",
        "geo_brand_sentiment_phrase_citation",
        ["phrase_id"],
    )


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0065 has rebuildable sentiment source facts; "
        "restore the pre-release database backup instead of downgrading"
    )
