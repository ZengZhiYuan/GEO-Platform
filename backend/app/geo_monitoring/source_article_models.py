"""评价词来源溯源关联模型（第一期）。

当前只承载评价词证据与回答引用之间的确定性关联；不保存 URL 数组、正文或
来源文章身份，URL 继续复用 ``geo_observation_citation`` 事实。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timezone import now_store
from app.geo_monitoring.observation_models import (
    FACT_ID_COL_RANGE,
    FACT_ID_RANGE_CHECK,
    JSON_VALUE,
)
from app.models.segment_id import SegmentIdBaseModel


class BrandSentimentPhraseCitation(SegmentIdBaseModel):
    """一条评价词证据与一条回答引用的当前有效关联。"""

    __tablename__ = "geo_brand_sentiment_phrase_citation"
    __table_args__ = (
        CheckConstraint(
            FACT_ID_RANGE_CHECK,
            name="ck_geo_brand_sentiment_phrase_citation_id_range",
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="phrase_id"),
            name="ck_geo_brand_sentiment_phrase_citation_phrase_id_range",
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="citation_id"),
            name="ck_geo_brand_sentiment_phrase_citation_citation_id_range",
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="observation_id"),
            name="ck_geo_brand_sentiment_phrase_citation_observation_id_range",
        ),
        CheckConstraint(
            "match_method IN ('evidence_marker')",
            name="ck_geo_brand_sentiment_phrase_citation_match_method",
        ),
        CheckConstraint(
            "marker_kind IN ('citation', 'reference')",
            name="ck_geo_brand_sentiment_phrase_citation_marker_kind",
        ),
        CheckConstraint(
            "marker_no > 0",
            name="ck_geo_brand_sentiment_phrase_citation_marker_no",
        ),
        CheckConstraint(
            "generation >= 1",
            name="ck_geo_brand_sentiment_phrase_citation_generation",
        ),
        UniqueConstraint(
            "phrase_id",
            "citation_id",
            name="uq_geo_brand_sentiment_phrase_citation_pair",
        ),
        Index(
            "ix_geo_brand_sentiment_phrase_citation_citation",
            "citation_id",
        ),
        Index(
            "ix_geo_brand_sentiment_phrase_citation_project_observation",
            "project_id",
            "observation_id",
        ),
        Index(
            "ix_geo_brand_sentiment_phrase_citation_phrase",
            "phrase_id",
        ),
    )

    tenant_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    phrase_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    citation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    observation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    match_method: Mapped[str] = mapped_column(String(32), nullable=False)
    marker_no: Mapped[int] = mapped_column(Integer, nullable=False)
    marker_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    answer_text_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    marker_occurrences_json: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False
    )
    resolver_version: Mapped[str] = mapped_column(String(64), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_store, nullable=False
    )
