"""素材领域模型：BrandMaterial。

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

# 目标品牌素材：保存素材基本信息及当前解析全文，解析和删除联动的
# 生命周期状态统一记录在 status。
class BrandMaterial(BaseModel):
    __tablename__ = "geo_brand_material"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','parsing','ready','used','parse_failed',"
            "'deleting','deleted','deletion_failed')",
            name="ck_geo_brand_material_status",
        ),
        CheckConstraint("file_size_bytes >= 0", name="ck_geo_brand_material_file_size"),
        CheckConstraint(
            "(source_url IS NOT NULL) OR (oss_id IS NOT NULL)",
            name="ck_geo_brand_material_source",
        ),
        CheckConstraint(
            "content_hash IS NULL OR length(content_hash) = 64",
            name="ck_geo_brand_material_content_hash_len",
        ),
        Index("ix_geo_brand_material_scope_status", "project_id", "brand_id", "status"),
        Index("ix_geo_brand_material_brand_updated", "brand_id", "updated_at"),
        Index("ix_geo_brand_material_content_hash", "content_hash"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    material_type: Mapped[str] = mapped_column(String(32), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    oss_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    parsed_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", server_default="pending", nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    vector_raw_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
