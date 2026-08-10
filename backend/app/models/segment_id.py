"""仅供新事实模型继承的非自增 12 位 BIGINT 主键基类。"""

from __future__ import annotations

from sqlalchemy import BigInteger
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SegmentIdBaseModel(Base):
    """抽象基类：主键为无默认值、非自增 BIGINT；12 位范围检查由各事实表自行声明。"""

    __abstract__ = True

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=False,
        nullable=False,
    )
