"""竞品领域模型：CompetitorKb。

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

# 竞品信息：一条竞品品牌对应一条记录，字段直落，不使用 JSON 快照。
class CompetitorKb(BaseModel):
    __tablename__ = "geo_competitor_kb"
    __table_args__ = (
        UniqueConstraint("brand_id", name="uq_geo_competitor_kb_brand"),
        CheckConstraint(
            "length(content_hash) = 64", name="ck_geo_competitor_kb_content_hash_len"
        ),
        Index("ix_geo_competitor_kb_project", "project_id"),
        Index("ix_geo_competitor_kb_content_hash", "content_hash"),
        Index("ix_geo_competitor_kb_url", "project_id", "url"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    aliases: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    vector_content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    vector_raw_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
