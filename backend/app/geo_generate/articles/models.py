"""文章工作台领域模型：GenerateArticle。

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

# 生成文章：一次文章生成作业及其配置快照与产出正文。
class GenerateArticle(BaseModel):
    __tablename__ = "geo_generate_article"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','generating','completed','failed')",
            name="ck_geo_generate_article_status",
        ),
        Index(
            "ix_geo_generate_article_project_created",
            "project_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_geo_generate_article_project_status_created",
            "project_id",
            "status",
            "created_at",
            "id",
        ),
        Index("ix_geo_generate_article_analysis", "optimization_analysis_id", "id"),
        Index("ix_geo_generate_article_tenant_project", "tenant_id", "project_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    optimization_analysis_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    optimization_issue_ids: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    optimization_snapshot: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    publication_source: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    adapted_platform: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    article_type: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    image: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    generation_completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
