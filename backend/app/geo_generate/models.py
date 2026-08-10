"""GEO 生成领域模型。

包含品牌知识库实体及作品引用追踪的作品、URL 别名实体。品牌知识库
字段、枚举、索引以数据库设计说明书第 6 章为真源：
docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md

本模块业务关联由应用层维护：不声明 relationship，不依赖数据库级联；
引用完整性和归属校验由仓储/服务层负责。
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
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


class TrackedWork(BaseModel):
    """项目内需要追踪引用的已发布作品。"""

    __tablename__ = "geo_tracked_work"
    __table_args__ = (
        CheckConstraint(
            "link_status IN ('checking', 'normal', 'invalid', 'unknown')",
            name="ck_geo_tracked_work_link_status",
        ),
        CheckConstraint(
            "source_type IN ('ota_travel', 'government_official', "
            "'enterprise_official', 'news_media', 'content_social', "
            "'local_life', 'encyclopedia_qa', 'other')",
            name="ck_geo_tracked_work_source_type",
        ),
        CheckConstraint(
            "published_at_source IS NULL OR published_at_source IN "
            "('json_ld', 'open_graph', 'html_meta', 'article_record')",
            name="ck_geo_tracked_work_published_at_source",
        ),
        CheckConstraint(
            "url_match_version > 0", name="ck_geo_tracked_work_match_version"
        ),
        CheckConstraint(
            "consecutive_failures >= 0",
            name="ck_geo_tracked_work_consecutive_failures",
        ),
        Index(
            "uq_geo_tracked_work_active_url_hash",
            "project_id",
            "url_match_version",
            "url_match_hash",
            unique=True,
            postgresql_where=text("is_deleted = false"),
            sqlite_where=text("is_deleted = 0"),
        ),
        Index(
            "ix_geo_tracked_work_project_created",
            "project_id",
            "is_deleted",
            "created_at",
            "id",
        ),
        Index(
            "ix_geo_tracked_work_project_status_created",
            "project_id",
            "link_status",
            "is_deleted",
            "created_at",
        ),
        Index(
            "ix_geo_tracked_work_project_domain",
            "project_id",
            "normalized_domain",
            "is_deleted",
        ),
        Index(
            "ix_geo_tracked_work_recheck",
            text("next_check_at ASC NULLS FIRST"),
            "id",
            postgresql_where=text("is_deleted = false"),
        ).ddl_if(dialect="postgresql"),
        Index(
            "ix_geo_tracked_work_recheck_sqlite",
            "next_check_at",
            "id",
            sqlite_where=text("is_deleted = 0"),
        ).ddl_if(dialect="sqlite"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    url_match_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    url_match_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    source_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_type: Mapped[str] = mapped_column(
        String(50), default="other", server_default="other", nullable=False
    )
    source_classifier_version: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    published_at_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    link_status: Mapped[str] = mapped_column(
        String(20), default="checking", server_default="checking", nullable=False
    )
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    link_check_dispatch_token: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    check_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)


class TrackedWorkUrlAlias(BaseModel):
    """追踪作品的可审计 URL 精确匹配别名。"""

    __tablename__ = "geo_tracked_work_url_alias"
    __table_args__ = (
        CheckConstraint(
            "alias_type IN ('submitted', 'redirect', 'canonical')",
            name="ck_geo_tracked_work_alias_type",
        ),
        CheckConstraint(
            "url_match_version > 0", name="ck_geo_tracked_work_alias_match_version"
        ),
        Index(
            "uq_geo_tracked_work_alias_active_hash",
            "project_id",
            "url_match_version",
            "url_match_hash",
            unique=True,
            postgresql_where=text("is_deleted = false"),
            sqlite_where=text("is_deleted = 0"),
        ),
        Index(
            "ix_geo_tracked_work_alias_work",
            "work_id",
            "is_deleted",
            "alias_type",
            "id",
        ),
        Index(
            "ix_geo_tracked_work_alias_match",
            "project_id",
            "url_match_version",
            "url_match_hash",
            "work_id",
            postgresql_where=text("is_deleted = false"),
            sqlite_where=text("is_deleted = 0"),
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    work_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    alias_type: Mapped[str] = mapped_column(String(20), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    url_match_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    url_match_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    discovered_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
