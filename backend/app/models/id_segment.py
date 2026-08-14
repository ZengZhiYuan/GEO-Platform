"""geo_id_segment 号段分配表 ORM（无外键）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import _now_store_default


class IdSegmentAllocation(Base):
    """运行时号段游标；复合主键 (biz_tag, namespace)，无 FOREIGN KEY。"""

    __tablename__ = "geo_id_segment"
    __table_args__ = (
        PrimaryKeyConstraint("biz_tag", "namespace", name="pk_geo_id_segment"),
        CheckConstraint(
            "namespace BETWEEN 10 AND 99",
            name="ck_geo_id_segment_namespace",
        ),
        CheckConstraint(
            "segment_size = 10000",
            name="ck_geo_id_segment_segment_size",
        ),
        CheckConstraint(
            "version >= 0",
            name="ck_geo_id_segment_version",
        ),
        CheckConstraint(
            "next_value BETWEEN range_start AND (range_end + 1)",
            name="ck_geo_id_segment_next_value",
        ),
        CheckConstraint(
            "range_end = range_start + 9999999999",
            name="ck_geo_id_segment_range_span",
        ),
        CheckConstraint(
            "range_start = CAST(namespace AS BIGINT) * 10000000000",
            name="ck_geo_id_segment_range_start_namespace",
        ),
    )

    biz_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    namespace: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    range_start: Mapped[int] = mapped_column(BigInteger, nullable=False)
    range_end: Mapped[int] = mapped_column(BigInteger, nullable=False)
    next_value: Mapped[int] = mapped_column(BigInteger, nullable=False)
    segment_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=10000)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_now_store_default,
        onupdate=_now_store_default,
        nullable=False,
    )
