"""知识领域模型：BrandKbItem / BrandKbRevision。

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

# 目标品牌知识项：固定知识模板的叶子节点，保存当前生效版本指针。
class BrandKbItem(BaseModel):
    __tablename__ = "geo_brand_kb_item"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "brand_id", "kb_key", name="uq_geo_brand_kb_item_scope_key"
        ),
        CheckConstraint("status IN ('active','empty')", name="ck_geo_brand_kb_item_status"),
        CheckConstraint(
            "update_mode IN ('auto','manual_locked')",
            name="ck_geo_brand_kb_item_update_mode",
        ),
        Index("ix_geo_brand_kb_item_scope_mode", "project_id", "brand_id", "update_mode"),
        Index("ix_geo_brand_kb_item_current_revision", "current_revision_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kb_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="empty", server_default="empty", nullable=False
    )
    update_mode: Mapped[str] = mapped_column(
        String(20), default="auto", server_default="auto", nullable=False
    )
    current_revision_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


# 知识版本：一次 AI 生成结果或人工编辑结果；ready 后正文不可原地修改。
class BrandKbRevision(BaseModel):
    __tablename__ = "geo_brand_kb_revision"
    __table_args__ = (
        CheckConstraint(
            "origin_type IN ('ai','manual')", name="ck_geo_brand_kb_revision_origin_type"
        ),
        CheckConstraint(
            "status IN ('building','ready','failed')",
            name="ck_geo_brand_kb_revision_status",
        ),
        CheckConstraint(
            "content_hash IS NULL OR length(content_hash) = 64",
            name="ck_geo_brand_kb_revision_content_hash_len",
        ),
        Index("ix_geo_brand_kb_revision_item_created", "kb_item_id", "created_at"),
        Index("ix_geo_brand_kb_revision_task", "task_id"),
        Index(
            "uq_geo_brand_kb_revision_task_item_ready",
            "task_id",
            "kb_item_id",
            unique=True,
            postgresql_where=text("status = 'ready' AND is_deleted = false"),
            sqlite_where=text("status = 'ready' AND is_deleted = 0"),
        ),
    )

    kb_item_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    origin_type: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), default="building", server_default="building", nullable=False
    )
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
