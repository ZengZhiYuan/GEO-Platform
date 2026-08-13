"""资源领域模型：KbImageGroup / KbImage / KbLink。

本模块所有业务关联均由应用层维护：不声明 ForeignKey，不声明
relationship，不依赖数据库级联；引用完整性和归属校验由仓储/服务层负责。
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel

# 复用监测侧 JSON_VALUE（JSONB / SQLite JSON 变体），避免两份定义漂移
from app.geo_monitoring.models import JSON_VALUE

# 图片分组：项目维度维护，供目标品牌图片库筛选与上传时选择。
class KbImageGroup(BaseModel):
    __tablename__ = "geo_kb_image_group"
    __table_args__ = (
        Index(
            "uq_geo_kb_image_group_project_name",
            "project_id",
            "name",
            unique=True,
            postgresql_where=text("is_deleted = false"),
            sqlite_where=text("is_deleted = 0"),
        ),
        Index("ix_geo_kb_image_group_project_sort", "project_id", "sort_order", "id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )


# 图片：统一保存目标品牌图片库与竞品图片，通过 brand_id 区分归属。
class KbImage(BaseModel):
    __tablename__ = "geo_kb_image"
    __table_args__ = (
        Index("ix_geo_kb_image_brand_sort", "brand_id", "sort_order", "id"),
        Index("ix_geo_kb_image_project_group", "project_id", "group_id"),
        Index("ix_geo_kb_image_group", "group_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    group_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oss_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )


# 链接：品牌知识库「链接」标签页中的外部链接，第一版归属目标品牌。
class KbLink(BaseModel):
    __tablename__ = "geo_kb_link"
    __table_args__ = (
        Index("ix_geo_kb_link_brand_updated", "brand_id", "updated_at"),
        Index("ix_geo_kb_link_project", "project_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
