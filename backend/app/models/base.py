"""监测领域模型共享的通用字段。"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, false
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def _now_store_default() -> datetime:
    from app.core.timezone import now_store

    return now_store()


class BaseModel(Base):
    """抽象基类，提供公共字段，不对应实际数据表。"""

    __abstract__ = True

    # 自增主键
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    # 创建与更新时间
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now_store_default, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_now_store_default,
        onupdate=_now_store_default,
        nullable=False,
    )
    # 软删除标记与时间
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, server_default=false(), default=False, nullable=False
    )
    # 多租户与操作人审计字段
    tenant_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


def _now_utc_default() -> datetime:
    from app.core.timezone import now_utc

    return now_utc()


class TimestamptzBaseModel(BaseModel):
    """仅供新增投影表使用的抽象基类：审计时间列使用 TIMESTAMPTZ。

    旧模型继续继承 ``BaseModel``（naive 存储时区时间），不得全库迁移既有时间列。
    """

    __abstract__ = True

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now_utc_default, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_now_utc_default,
        onupdate=_now_utc_default,
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
