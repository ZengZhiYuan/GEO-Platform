"""任务领域模型：BrandKbTask。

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

# 统一处理任务：素材向量化、品牌知识重构、人工版本归属与竞品向量化。
class BrandKbTask(BaseModel):
    __tablename__ = "geo_brand_kb_task"
    __table_args__ = (
        CheckConstraint(
            "task_type IN ('material_vectorize','kb_rebuild','kb_manual','competitor_vectorize')",
            name="ck_geo_brand_kb_task_task_type",
        ),
        CheckConstraint(
            "trigger_type IN ('material_parsed','ai_summarize','material_deleted',"
            "'manual_edited','competitor_created','competitor_updated',"
            "'competitor_deleted')",
            name="ck_geo_brand_kb_task_trigger_type",
        ),
        CheckConstraint(
            "status IN ('pending','rebuilding','vectorizing','success','failed')",
            name="ck_geo_brand_kb_task_status",
        ),
        CheckConstraint(
            "retry_count >= 0 AND retry_count <= 3",
            name="ck_geo_brand_kb_task_retry_count",
        ),
        CheckConstraint(
            "length(input_hash) = 64", name="ck_geo_brand_kb_task_input_hash_len"
        ),
        Index(
            "ix_geo_brand_kb_task_scope_status",
            "project_id",
            "brand_id",
            "task_type",
            "status",
        ),
        Index("ix_geo_brand_kb_task_trigger", "trigger_type", "trigger_id"),
        Index("ix_geo_brand_kb_task_created", "created_at"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    task_type: Mapped[str] = mapped_column(String(20), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_material_ids: Mapped[list] = mapped_column(
        JSON_VALUE, default=list, server_default=text("'[]'"), nullable=False
    )
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    retry_count: Mapped[int] = mapped_column(
        SmallInteger, default=0, server_default=text("0"), nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
