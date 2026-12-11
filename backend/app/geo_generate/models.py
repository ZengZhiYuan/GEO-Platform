"""GEO 生成领域模型。

包含品牌知识库八张实体表：素材、知识项、知识版本、统一处理任务、
竞品信息、图片分组、图片、链接。字段、枚举、索引以数据库设计说明书
第 6 章为唯一真源：
docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md

同时包含生成文章工作台三张实体表：优化分析任务、优化问题、生成文章。
字段、枚举、索引以工作台数据库设计说明书为唯一真源：
docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md

本模块所有业务关联均由应用层维护：不声明 ForeignKey，不声明
relationship，不依赖数据库级联；引用完整性和归属校验由仓储/服务层负责。
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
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
    parsed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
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
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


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


# 优化分析任务：一次监测窗口内的 GEO 优化分析作业，产出优化问题列表。
class OptimizationAnalysis(BaseModel):
    __tablename__ = "geo_optimization_analysis"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_optimization_analysis_status",
        ),
        CheckConstraint(
            "period_end > period_start",
            name="ck_geo_optimization_analysis_period",
        ),
        Index(
            "ix_geo_optimization_analysis_project_status_period",
            "project_id",
            "status",
            "period_end",
            "completed_at",
            "id",
        ),
        Index(
            "ix_geo_optimization_analysis_project_period",
            "project_id",
            "period_start",
            "period_end",
        ),
        Index("ix_geo_optimization_analysis_status_created", "status", "created_at"),
        Index("ix_geo_optimization_analysis_tenant_project", "tenant_id", "project_id"),
        Index(
            "ix_geo_optimization_analysis_schedule_execution_log",
            "schedule_execution_log_id",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 计划周批次创建关联（核心业务结果监控）；手动分析保持 NULL。
    schedule_execution_log_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None
    )
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    monitor_run_ids: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    reason_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# 优化问题：一次分析下每个 Prompt 至多一条问题记录（analysis_id + prompt_id 唯一）。
class OptimizationIssue(BaseModel):
    __tablename__ = "geo_optimization_issue"
    __table_args__ = (
        UniqueConstraint(
            "analysis_id",
            "prompt_id",
            name="uq_geo_optimization_issue_analysis_prompt",
        ),
        CheckConstraint(
            "priority IN ('high','medium','low')",
            name="ck_geo_optimization_issue_priority",
        ),
        Index("ix_geo_optimization_issue_analysis", "analysis_id", "id"),
        Index(
            "ix_geo_optimization_issue_project_analysis",
            "project_id",
            "analysis_id",
        ),
        Index(
            "ix_geo_optimization_issue_project_prompt_history",
            "project_id",
            "prompt_id",
            "analysis_id",
        ),
        Index("ix_geo_optimization_issue_tenant_project", "tenant_id", "project_id"),
    )

    analysis_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_type: Mapped[str] = mapped_column(String(50), nullable=False)
    prompt_type_label: Mapped[str] = mapped_column(String(100), nullable=False)
    core_keyword_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    core_keyword: Mapped[str | None] = mapped_column(String(100), nullable=True)
    contains_brand: Mapped[bool] = mapped_column(Boolean, nullable=False)
    platform_results: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    reason_prompt: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    optimization_reason: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    analyzed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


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
    generation_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    generation_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# 信源文章骨架分析：一次 Top 信源聚合 + URL 分类 + 骨架产出作业。
class SkeletonAnalysisRun(BaseModel):
    __tablename__ = "geo_skeleton_analysis_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','succeeded','partial_success','failed')",
            name="ck_geo_skeleton_analysis_run_status",
        ),
        CheckConstraint(
            "source_count >= 0 AND url_total >= 0"
            " AND url_fetch_succeeded >= 0 AND url_fetch_failed >= 0"
            " AND url_fetch_succeeded + url_fetch_failed <= url_total"
            " AND url_classified >= 0 AND url_classification_failed >= 0"
            " AND url_classified + url_classification_failed <= url_fetch_succeeded"
            " AND combo_total >= 0 AND combo_succeeded >= 0"
            " AND combo_skipped >= 0 AND combo_failed >= 0"
            " AND combo_succeeded + combo_skipped + combo_failed <= combo_total",
            name="ck_geo_skeleton_analysis_run_counters",
        ),
        Index("ix_geo_skeleton_analysis_run_project_status", "project_id", "status"),
        Index("ix_geo_skeleton_analysis_run_project_created", "project_id", "created_at"),
        Index(
            "ix_geo_skeleton_analysis_run_schedule_execution_log",
            "schedule_execution_log_id",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 计划周批次创建关联（核心业务结果监控）；手动分析保持 NULL。
    schedule_execution_log_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    window_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    top_n: Mapped[int] = mapped_column(Integer, nullable=False)
    params: Mapped[dict | None] = mapped_column(JSON_VALUE)
    source_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    url_total: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    # 抓取计数（含正文缓存命中计入 succeeded）；分类计数仅统计进入分类的 URL
    url_fetch_succeeded: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    url_fetch_failed: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    url_classified: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    url_classification_failed: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    combo_total: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    combo_succeeded: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    combo_skipped: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    combo_failed: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # run 级整体分析理由（Markdown）：由 run_analysis task 一次整体 LLM 生成，
    # 成功后不可自动覆盖；历史 run 保持 NULL 不回填
    analysis_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


# URL 分类明细：每 URL 一行，含抓取台账字段。
class SkeletonUrlClassification(BaseModel):
    __tablename__ = "geo_skeleton_url_classification"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "url_hash",
            name="uq_geo_skeleton_url_classification_run_url_hash",
        ),
        CheckConstraint(
            "fetch_status IN ('not_attempted','succeeded','failed','skipped')",
            name="ck_geo_skeleton_url_classification_fetch_status",
        ),
        CheckConstraint(
            "fetch_status != 'succeeded' OR fetch_method IS NOT NULL",
            name="ck_geo_skeleton_url_classification_fetch_method",
        ),
        Index(
            "ix_geo_skeleton_url_classification_run_domain_type",
            "run_id",
            "normalized_domain",
            "article_type_code",
        ),
        Index(
            "ix_geo_skeleton_url_classification_project_domain",
            "project_id",
            "normalized_domain",
        ),
        Index(
            "ix_geo_skeleton_url_classification_project_url_hash",
            "project_id",
            "url_hash",
        ),
        Index(
            "ix_geo_skeleton_url_classification_reuse",
            "project_id",
            "url_hash",
            "classification_prompt_version",
        ),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    site_name: Mapped[str | None] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    article_type_code: Mapped[str | None] = mapped_column(String(64))
    # NULL = 无子类 / 未判出 / 未分类；非 NULL 时必须属于 article_type_code 的 children
    article_subtype_code: Mapped[str | None] = mapped_column(String(64))
    # 逻辑关联正文缓存行（geo_skeleton_url_content.id，无外键）
    content_id: Mapped[int | None] = mapped_column(BigInteger)
    citation_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    ai_platform_counts: Mapped[dict | None] = mapped_column(JSON_VALUE)
    quoted_texts: Mapped[list | None] = mapped_column(JSON_VALUE)
    model_name: Mapped[str | None] = mapped_column(String(128))
    classification_prompt_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    fetch_status: Mapped[str] = mapped_column(
        String(20),
        default="not_attempted",
        server_default="not_attempted",
        nullable=False,
    )
    fetch_method: Mapped[str | None] = mapped_column(String(20))
    fetch_error: Mapped[str | None] = mapped_column(String(64))


# 正文缓存：同 project 下按 URL 去重的正文全文，分类与合成两端共用。
class SkeletonUrlContent(BaseModel):
    __tablename__ = "geo_skeleton_url_content"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "url_hash",
            name="uq_geo_skeleton_url_content_project_url_hash",
        ),
        # 缓存行永不物理删除；TTL 仅在读取复用时判定，过期由下次重抓 upsert 覆盖
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    fetch_method: Mapped[str] = mapped_column(String(20), nullable=False)
    # 最后写入/续期的 run
    source_run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# 骨架产出：通过 skeleton_task_id 逻辑关联 combo task 的指南与抓取台账。
class SkeletonArticleGuide(BaseModel):
    __tablename__ = "geo_skeleton_article_guide"
    __table_args__ = (
        UniqueConstraint(
            "skeleton_task_id",
            name="uq_geo_skeleton_article_guide_task",
        ),
        CheckConstraint(
            "status IN ('succeeded','skipped')",
            name="ck_geo_skeleton_article_guide_status",
        ),
        Index("ix_geo_skeleton_article_guide_run_status", "run_id", "status"),
        Index(
            "ix_geo_skeleton_article_guide_run_leaf_type",
            "run_id",
            "article_type_code",
            "article_subtype_code",
        ),
    )

    skeleton_task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 冗余自 task.run_id 的不可变批次归属：写入时由仓库按 skeleton_task_id 推导，
    # 批次维度查询不必 join task，且 task 软删后归属不丢
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 冗余自 task 的叶子类型（一级/二级），写入时推导，与 run_id 冗余同模式
    article_type_code: Mapped[str] = mapped_column(String(64), nullable=False)
    article_subtype_code: Mapped[str] = mapped_column(
        String(64), default="", server_default="", nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    skip_reason: Mapped[str | None] = mapped_column(Text)
    url_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    citation_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    ai_platform_counts: Mapped[dict | None] = mapped_column(JSON_VALUE)
    fetch_total: Mapped[int | None] = mapped_column(Integer)
    fetch_succeeded: Mapped[int | None] = mapped_column(Integer)
    fetch_method_counts: Mapped[dict | None] = mapped_column(JSON_VALUE)
    guide_markdown: Mapped[str | None] = mapped_column(Text)
    # 结构化骨架（现行 schema_version=9：title 标题骨架 + sections 大纲文本 + buzzwords 网感词 +
    # maxDestinationCount / perspective / emotion / emoji / wordCountLevel 字数档位）；
    # 历史行为 v7/v6/v5/v4/v3 结构或 NULL，靠 schema_version 区分，不回填
    guide_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    # 最终参与 JSON / Markdown 两阶段 LLM 输入的 URL 主键 id 集合
    llm_input_url_ids: Mapped[list[int] | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    # 组合成功时冻结的实际输入证据（schema_version=1：原始摘录 + 来源 + 引用
    # 元数据）；供 run 级整体分析读取，与可变正文缓存解耦。历史行 NULL 不回填
    analysis_evidence: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )


# 骨架分析子任务：按信源分类或按「信源 × 文章类型」组合执行。
class SkeletonTask(BaseModel):
    __tablename__ = "geo_skeleton_task"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('classification','combo','run_analysis')",
            name="ck_geo_skeleton_task_kind",
        ),
        CheckConstraint(
            "(kind = 'classification' AND article_type_code IS NULL AND"
            " article_subtype_code = '')"
            " OR (kind = 'combo' AND article_type_code IS NOT NULL)"
            " OR (kind = 'run_analysis' AND normalized_domain = '' AND"
            " article_type_code IS NULL AND article_subtype_code = '')",
            name="ck_geo_skeleton_task_article_type_by_kind",
        ),
        CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name="ck_geo_skeleton_task_status",
        ),
        Index(
            "uq_geo_skeleton_task_classification_domain",
            "run_id", "normalized_domain",
            unique=True,
            postgresql_where=text("kind = 'classification' AND is_deleted = false"),
            sqlite_where=text("kind = 'classification' AND is_deleted = 0"),
        ),
        Index(
            "uq_geo_skeleton_task_combo_domain_type",
            "run_id", "normalized_domain", "article_type_code", "article_subtype_code",
            unique=True,
            postgresql_where=text("kind = 'combo' AND is_deleted = false"),
            sqlite_where=text("kind = 'combo' AND is_deleted = 0"),
        ),
        Index(
            "uq_geo_skeleton_task_run_analysis",
            "run_id",
            unique=True,
            postgresql_where=text("kind = 'run_analysis' AND is_deleted = false"),
            sqlite_where=text("kind = 'run_analysis' AND is_deleted = 0"),
        ),
        Index("ix_geo_skeleton_task_run_kind_status", "run_id", "kind", "status", "id"),
        Index("ix_geo_skeleton_task_dispatch_due", "status", "next_dispatch_at", "id"),
        Index("ix_geo_skeleton_task_lease_due", "status", "lease_expires_at", "id"),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    # combo 时存一级 code；'' 为一级粒度组（无子类或二级兜底），空串默认值
    # 规避 NULL 不参与部分唯一索引的陷阱
    article_type_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    article_subtype_code: Mapped[str] = mapped_column(
        String(64), default="", server_default="", nullable=False
    )
    site_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 快照叶子类型名（有二级存二级名）
    article_type_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_snapshot: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default="pending", nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(
        SmallInteger, default=0, server_default="0", nullable=False
    )
    dispatch_attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_dispatch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# 骨架周配置推送中台的追溯记录：一次推送尝试一行（含登录失败）。
# run_id 逻辑关联（无外键，沿用 guide↔task 模式）；request_payload 存实际
# 发出的完整 payload，供与中台对账复现。同 run 幂等查询走 (run_id, status) 索引。
class SkeletonWeekConfigPush(BaseModel):
    __tablename__ = "geo_skeleton_week_config_push"
    __table_args__ = (
        CheckConstraint(
            "status IN ('succeeded','failed')",
            name="ck_geo_skeleton_week_config_push_status",
        ),
        Index("ix_geo_skeleton_week_config_push_run", "run_id", "status"),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 推送给中台的 weekStart（触发当周周一，上海自然周口径）
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    # 推送给中台的本平台监测项目 id（取自 run.project_id）；本项目归属经 run_id 追溯
    project_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # 实际发出的完整请求体（对账事实源）
    request_payload: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    business_code: Mapped[int | None] = mapped_column(Integer)
    # 脱敏后的上游 msg / trace id（存在时）
    response_summary: Mapped[str | None] = mapped_column(Text)
    # 脱敏后的异常摘要（网络错误 / 登录失败等，此时 http_status 为空）
    error_message: Mapped[str | None] = mapped_column(Text)
