"""AI 应用监测领域模型。"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel, TimestamptzBaseModel


JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")


# 监测项目：品牌监测的配置主体，含行业与报告展示信息。
class MonitorProject(BaseModel):
    __tablename__ = "geo_monitor_project"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'disabled', 'archived')",
            name="ck_geo_monitor_project_status",
        ),
        Index("ix_geo_monitor_project_status", "status"),
        Index("ix_geo_monitor_project_tenant", "tenant_id"),
    )

    project_name: Mapped[str] = mapped_column(String(100), nullable=False)
    industry: Mapped[str] = mapped_column(
        String(100), default="文旅演艺", server_default="文旅演艺", nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    timezone: Mapped[str] = mapped_column(
        String(64), default="Asia/Shanghai", server_default="Asia/Shanghai", nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), default="active", server_default="active", nullable=False
    )
    official_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    report_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    report_subtitle: Mapped[str | None] = mapped_column(String(500), nullable=True)
    default_platform_codes: Mapped[list[str]] = mapped_column(
        JSON_VALUE, default=list, server_default=text("'[]'"), nullable=False
    )
    deep_thinking_enabled_by_platform: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    search_enabled_by_platform: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    provider_screenshot: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
    monitoring_paused: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )


# 品牌：目标品牌、竞品或候选品牌，归属监测项目。
class Brand(BaseModel):
    __tablename__ = "geo_brand"
    __table_args__ = (
        UniqueConstraint("project_id", "brand_name", name="uq_geo_brand_project_name"),
        CheckConstraint(
            "brand_type IN ('target', 'competitor', 'candidate', 'kb_competitor')",
            name="ck_geo_brand_type",
        ),
        CheckConstraint(
            "status IN ('active', 'disabled')", name="ck_geo_brand_status"
        ),
        Index("ix_geo_brand_project_type", "project_id", "brand_type"),
        Index(
            "uq_geo_brand_one_target_per_project",
            "project_id",
            unique=True,
            postgresql_where=text("brand_type = 'target' AND is_deleted = false"),
            sqlite_where=text("brand_type = 'target' AND is_deleted = 0"),
        ),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    brand_name: Mapped[str] = mapped_column(String(255), nullable=False)
    brand_type: Mapped[str] = mapped_column(
        String(20), default="competitor", server_default="competitor", nullable=False
    )
    official_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), default="active", server_default="active", nullable=False
    )
    logo_oss_id: Mapped[str | None] = mapped_column(String(128), nullable=True)


# 品牌别名：支持多种匹配模式的品牌识别变体。
class BrandAlias(BaseModel):
    __tablename__ = "geo_brand_alias"
    __table_args__ = (
        UniqueConstraint("brand_id", "alias_name", name="uq_geo_brand_alias"),
        CheckConstraint(
            "match_mode IN ('exact', 'contains', 'context')",
            name="ck_geo_brand_alias_match_mode",
        ),
        Index("ix_geo_brand_alias_name", "alias_name"),
    )

    brand_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_brand.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    alias_name: Mapped[str] = mapped_column(String(255), nullable=False)
    match_mode: Mapped[str] = mapped_column(
        String(20), default="contains", server_default="contains", nullable=False
    )
    is_ambiguous: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    context_keywords: Mapped[list[str]] = mapped_column(
        JSON_VALUE, default=list, nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )


# Prompt 集：版本化的问题集合，每个项目最多一个 active 版本。
class PromptSet(BaseModel):
    __tablename__ = "geo_prompt_set"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "version_no", name="uq_geo_prompt_set_version"
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'archived')",
            name="ck_geo_prompt_set_status",
        ),
        Index("ix_geo_prompt_set_project_status", "project_id", "status"),
        Index(
            "uq_geo_prompt_set_one_active_per_project",
            "project_id",
            unique=True,
            postgresql_where=text("status = 'active' AND is_deleted = false"),
            sqlite_where=text("status = 'active' AND is_deleted = 0"),
        ),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    set_name: Mapped[str] = mapped_column(String(100), nullable=False)
    version_no: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default="draft", nullable=False
    )
    prompt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # monitor-setup 保存幂等化：该版本冻结的五维结构配置指纹（平台/目标品牌/竞品/
    # 核心词）。NULL 表示未记录（存量版本），判定时按"已变化"处理，保持旧行为。
    schema_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# 核心词：项目级监测主题词，用于 AI 问题推荐与分组。
class CoreKeyword(BaseModel):
    __tablename__ = "geo_core_keyword"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "keyword", name="uq_geo_core_keyword_project_keyword"
        ),
        Index("ix_geo_core_keyword_project_sort", "project_id", "sort_order"),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    keyword: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )


# Prompt：单条监测问题，归属特定 Prompt 集版本。
class Prompt(BaseModel):
    __tablename__ = "geo_prompt"
    __table_args__ = (
        UniqueConstraint("prompt_set_id", "prompt_code", name="uq_geo_prompt_code"),
        Index(
            "ix_geo_prompt_prompt_set_enabled",
            "prompt_set_id",
            "enabled",
            "sort_order",
        ),
    )

    prompt_set_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_prompt_set.id", ondelete="CASCADE"),
        nullable=False,
    )
    prompt_code: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_type: Mapped[str] = mapped_column(
        String(50), default="generic", server_default="generic", nullable=False
    )
    scene_tag: Mapped[str | None] = mapped_column(String(100), nullable=True)
    contains_brand: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    core_keyword_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_core_keyword.id", ondelete="SET NULL"),
        nullable=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


# Prompt 词库：全局可复用的 AI 问题模板，供项目设置时选取。
class PromptLibrary(BaseModel):
    __tablename__ = "geo_prompt_library"
    __table_args__ = (
        UniqueConstraint("prompt_code", name="uq_geo_prompt_library_code"),
        Index("ix_geo_prompt_library_industry_enabled", "industry", "enabled"),
    )

    prompt_code: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_type: Mapped[str] = mapped_column(
        String(50), default="generic", server_default="generic", nullable=False
    )
    industry: Mapped[str | None] = mapped_column(String(100), nullable=True)
    scene_tag: Mapped[str | None] = mapped_column(String(100), nullable=True)
    default_core_keyword: Mapped[str | None] = mapped_column(String(100), nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )


# AI 平台：外部大模型采集端点与并发/超时配置。
class AIPlatform(BaseModel):
    __tablename__ = "geo_ai_platform"
    __table_args__ = (
        CheckConstraint(
            "max_concurrency > 0", name="ck_geo_ai_platform_max_concurrency"
        ),
        CheckConstraint("timeout_seconds > 0", name="ck_geo_ai_platform_timeout"),
    )

    platform_code: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    platform_name: Mapped[str] = mapped_column(String(100), nullable=False)
    adapter_type: Mapped[str] = mapped_column(
        String(50),
        default="openai_compatible",
        server_default="openai_compatible",
        nullable=False,
    )
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    search_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    citation_supported: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    max_concurrency: Mapped[int] = mapped_column(
        Integer, default=2, server_default="2", nullable=False
    )
    timeout_seconds: Mapped[int] = mapped_column(
        Integer, default=120, server_default="120", nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    extra_config: Mapped[dict] = mapped_column(JSON_VALUE, default=dict, nullable=False)


# 监测运行：一次完整的采集-分析-报告执行实例及其各阶段状态。
class MonitorRun(BaseModel):
    __tablename__ = "geo_monitor_run"
    __table_args__ = (
        CheckConstraint(
            "trigger_type IN ('manual', 'schedule', 'retry')",
            name="ck_geo_monitor_run_trigger_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'collecting', 'analyzing', 'reporting', "
            "'completed', 'partial_success', 'failed', 'cancelled')",
            name="ck_geo_monitor_run_status",
        ),
        CheckConstraint(
            "collection_status IN ('pending', 'running', 'completed', "
            "'partial_success', 'failed', 'cancelled')",
            name="ck_geo_monitor_run_collection_status",
        ),
        CheckConstraint(
            "analysis_status IN ('pending', 'running', 'completed', "
            "'partial_success', 'failed', 'skipped')",
            name="ck_geo_monitor_run_analysis_status",
        ),
        CheckConstraint(
            "report_status IN ('pending', 'running', 'completed', 'failed', 'skipped')",
            name="ck_geo_monitor_run_report_status",
        ),
        CheckConstraint(
            "collection_source IN ('official', 'aidso', 'molizhishu')",
            name="ck_geo_monitor_run_collection_source",
        ),
        CheckConstraint(
            "fact_integrity_status IS NULL OR fact_integrity_status IN "
            "('pending', 'running', 'passed', 'failed')",
            name="ck_geo_monitor_run_fact_integrity_status",
        ),
        Index("ix_geo_monitor_run_project_created", "project_id", "created_at"),
        Index("ix_geo_monitor_run_status", "status", "created_at"),
        Index("ix_geo_monitor_run_status_completed", "status", "completed_at"),
        Index("ix_geo_monitor_run_tenant", "tenant_id"),
        Index(
            "ix_geo_monitor_run_period_selection",
            "project_id",
            "completed_at",
            "id",
            postgresql_ops={"completed_at": "DESC", "id": "DESC"},
            postgresql_where=text(
                "is_deleted = false AND completed_at IS NOT NULL "
                "AND analysis_status IN ('completed', 'partial_success')"
            ),
            sqlite_where=text(
                "is_deleted = 0 AND completed_at IS NOT NULL "
                "AND analysis_status IN ('completed', 'partial_success')"
            ),
        ),
    )

    run_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("geo_monitor_project.id"), nullable=False
    )
    prompt_set_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("geo_prompt_set.id"), nullable=False
    )
    prompt_set_version: Mapped[str] = mapped_column(String(50), nullable=False)
    trigger_type: Mapped[str] = mapped_column(
        String(20), default="manual", server_default="manual", nullable=False
    )
    triggered_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), default="pending", server_default="pending", nullable=False
    )
    collection_status: Mapped[str] = mapped_column(
        String(30), default="pending", server_default="pending", nullable=False
    )
    analysis_status: Mapped[str] = mapped_column(
        String(30), default="skipped", server_default="skipped", nullable=False
    )
    report_status: Mapped[str] = mapped_column(
        String(30), default="skipped", server_default="skipped", nullable=False
    )
    collection_source: Mapped[str] = mapped_column(
        String(20),
        default="official",
        server_default="official",
        nullable=False,
    )
    aidso_thinking_enabled_by_platform: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    provider_mode_by_platform: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    provider_screenshot: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    provider_callback_url: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    region_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    platform_codes: Mapped[list[str]] = mapped_column(
        JSON_VALUE, default=list, nullable=False
    )
    expected_query_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    success_query_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    failed_query_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    valid_answer_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    data_completeness_rate: Mapped[Decimal] = mapped_column(
        Numeric(8, 4), default=Decimal("0"), server_default="0", nullable=False
    )
    result_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_tasks: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    succeeded_tasks: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    failed_tasks: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    cancelled_tasks: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Expand：新事实 schema 版本与完整性门禁（旧 Run 可空）
    brand_scope_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    fact_schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    normalization_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metric_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fact_integrity_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    fact_integrity_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    fact_integrity_report_json: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )


# Provider 批任务：模力指数 run 级合并提交与状态追踪。
class ProviderBatch(BaseModel):
    __tablename__ = "geo_provider_batch"
    __table_args__ = (
        UniqueConstraint("run_id", "batch_no", name="uq_geo_provider_batch_run_no"),
        CheckConstraint(
            "status IN ('pending', 'submitted', 'processing', 'completed', "
            "'partial_completed', 'failed', 'cancelled')",
            name="ck_geo_provider_batch_status",
        ),
        CheckConstraint("total_items >= 0", name="ck_geo_provider_batch_total_items"),
        CheckConstraint(
            "completed_items >= 0", name="ck_geo_provider_batch_completed_items"
        ),
        CheckConstraint("failed_items >= 0", name="ck_geo_provider_batch_failed_items"),
        Index("ix_geo_provider_batch_run_status", "run_id", "status"),
        Index(
            "ix_geo_provider_batch_provider_task",
            "provider_name",
            "provider_task_id",
        ),
    )

    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    batch_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", server_default="pending", nullable=False
    )
    total_items: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    completed_items: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    failed_items: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    raw_submit_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    raw_status_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    raw_result_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

# 回答：AI 平台对单条查询任务返回的原始文本与元数据。
class DomainSourceType(BaseModel):
    __tablename__ = "geo_domain_source_type"
    __table_args__ = (
        UniqueConstraint("domain", name="uq_geo_domain_source_type_domain"),
        CheckConstraint(
            "source_type IN ('ota_travel', 'government_official', "
            "'enterprise_official', 'news_media', 'content_social', "
            "'local_life', 'encyclopedia_qa', 'other')",
            name="ck_geo_domain_source_type_source_type",
        ),
        CheckConstraint(
            "classification_source IN ('rule', 'llm', 'manual', 'provider')",
            name="ck_geo_domain_source_type_classification_source",
        ),
        Index("ix_geo_domain_source_type_source_type", "source_type"),
    )

    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(String(50), nullable=False)
    classification_source: Mapped[str] = mapped_column(String(20), nullable=False)
    classifier_version: Mapped[str] = mapped_column(String(50), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    classified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# 监测计划：按 cron 表达式定时触发项目监测运行。
class MonitorSchedule(BaseModel):
    __tablename__ = "geo_monitor_schedule"
    __table_args__ = (
        # 仅对有效行唯一：频次替换软删除旧行后允许同名新行插入，旧行保留执行日志
        Index(
            "uq_geo_monitor_schedule_project_name",
            "project_id",
            "name",
            unique=True,
            postgresql_where=text("is_deleted = false"),
            sqlite_where=text("is_deleted = 0"),
        ),
        CheckConstraint(
            "misfire_policy IN ('fire_once', 'ignore')",
            name="ck_geo_monitor_schedule_misfire_policy",
        ),
        Index("ix_geo_monitor_schedule_project_enabled", "project_id", "enabled"),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    cron_expr: Mapped[str] = mapped_column(String(100), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64), default="Asia/Shanghai", server_default="Asia/Shanghai", nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    misfire_policy: Mapped[str] = mapped_column(
        String(20), default="fire_once", server_default="fire_once", nullable=False
    )


# 调度执行日志：记录每次调度触发的开始/成功/跳过/失败状态，用于排查与幂等。
class MonitorScheduleExecutionLog(BaseModel):
    __tablename__ = "geo_monitor_schedule_execution_log"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_geo_schedule_execution_log_idempotency_key",
        ),
        CheckConstraint(
            "status IN ('started', 'success', 'skipped', 'failed')",
            name="ck_geo_schedule_execution_log_status",
        ),
        Index(
            "ix_geo_schedule_execution_log_project_planned",
            "project_id",
            "planned_fire_time",
        ),
        Index(
            "ix_geo_schedule_execution_log_schedule_planned",
            "schedule_id",
            "planned_fire_time",
        ),
        Index("ix_geo_schedule_execution_log_status", "status", "created_at"),
    )

    schedule_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_schedule.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    planned_fire_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    actual_fire_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default="started",
        server_default="started",
        nullable=False,
    )
    skip_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="SET NULL"),
        nullable=True,
    )
    blocking_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[dict] = mapped_column(
        JSON_VALUE,
        default=dict,
        server_default=text("'{}'"),
        nullable=False,
    )


# 创建向导草稿：保存未完成的向导步骤数据，支持离开后恢复。
class ProjectDraft(BaseModel):
    __tablename__ = "geo_project_draft"
    __table_args__ = (
        CheckConstraint(
            "current_step >= 1 AND current_step <= 3",
            name="ck_geo_project_draft_current_step",
        ),
        Index("ix_geo_project_draft_key_updated", "draft_key", "updated_at"),
    )

    draft_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    current_step: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    project_data: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    monitor_setup_data: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )


# 作品引用追踪：项目内已发布作品及其可审计 URL 别名。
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
    title: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    url_match_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    url_match_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    source_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_type: Mapped[str] = mapped_column(
        String(50), default="other", server_default="other", nullable=False
    )
    source_classifier_version: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    published_at_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    link_status: Mapped[str] = mapped_column(
        String(20), default="checking", server_default="checking", nullable=False
    )
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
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
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# 作品引用事件：work_id + observation_id 唯一引用事件（投影读模型）。
class WorkCitationEvent(TimestamptzBaseModel):
    __tablename__ = "geo_work_citation_event"
    __table_args__ = (
        UniqueConstraint(
            "work_id",
            "observation_id",
            name="uq_geo_work_citation_event_work_observation",
        ),
        CheckConstraint(
            "matched_citation_count > 0",
            name="ck_geo_work_citation_event_matched_count",
        ),
        CheckConstraint(
            "projection_version > 0",
            name="ck_geo_work_citation_event_projection_version",
        ),
        CheckConstraint(
            "source_fact_schema_version > 0",
            name="ck_geo_work_citation_event_source_fact_version",
        ),
        Index("ix_geo_work_citation_event_project_run", "project_id", "run_id"),
        Index(
            "ix_geo_work_citation_event_project_date_platform_work",
            "project_id",
            "stat_date",
            "platform_code",
            "work_id",
        ),
        Index(
            "ix_geo_work_citation_event_work_date_platform_business",
            "work_id",
            "stat_date",
            "platform_code",
            "business_at",
        ),
        Index(
            "ix_geo_work_citation_event_work_prompt_date",
            "work_id",
            "prompt_id",
            "stat_date",
        ),
        Index("ix_geo_work_citation_event_observation", "observation_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    work_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    observation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    business_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    stat_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    source_collected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    matched_citation_count: Mapped[int] = mapped_column(Integer, nullable=False)
    projection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_fact_schema_version: Mapped[int] = mapped_column(Integer, nullable=False)


# 作品引用日汇总：work_id + stat_date + platform_code 稀疏日桶（投影读模型）。
class WorkCitationDaily(TimestamptzBaseModel):
    __tablename__ = "geo_work_citation_daily"
    __table_args__ = (
        UniqueConstraint(
            "work_id",
            "stat_date",
            "platform_code",
            name="uq_geo_work_citation_daily_work_date_platform",
        ),
        CheckConstraint(
            "citation_count > 0", name="ck_geo_work_citation_daily_citation_count"
        ),
        CheckConstraint(
            "matched_citation_count >= citation_count",
            name="ck_geo_work_citation_daily_matched_ge_citation",
        ),
        CheckConstraint(
            "daily_citing_prompt_count > 0",
            name="ck_geo_work_citation_daily_prompt_count",
        ),
        CheckConstraint(
            "first_cited_at <= last_cited_at",
            name="ck_geo_work_citation_daily_first_le_last",
        ),
        Index(
            "ix_geo_work_citation_daily_project_date_platform_work",
            "project_id",
            "stat_date",
            "platform_code",
            "work_id",
        ),
        Index(
            "ix_geo_work_citation_daily_work_date_platform",
            "work_id",
            "stat_date",
            "platform_code",
        ),
        Index(
            "ix_geo_work_citation_daily_project_platform_date",
            "project_id",
            "platform_code",
            "stat_date",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    work_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stat_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    citation_count: Mapped[int] = mapped_column(Integer, nullable=False)
    matched_citation_count: Mapped[int] = mapped_column(Integer, nullable=False)
    daily_citing_prompt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    first_cited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_cited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    projection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# 作品引用投影运行状态：Run 级发布水位、租约与重试（投影控制面）。
class WorkCitationProjectionState(TimestamptzBaseModel):
    __tablename__ = "geo_work_citation_projection_state"
    __table_args__ = (
        UniqueConstraint(
            "run_id", name="uq_geo_work_citation_projection_state_run"
        ),
        CheckConstraint(
            "status IN ('pending', 'dispatched', 'running', 'completed', "
            "'stale', 'failed')",
            name="ck_geo_work_citation_projection_state_status",
        ),
        CheckConstraint(
            "projection_version > 0",
            name="ck_geo_work_citation_projection_state_version",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_geo_work_citation_projection_state_attempt_count",
        ),
        CheckConstraint(
            "projected_event_count >= 0",
            name="ck_geo_work_citation_projection_state_projected_events",
        ),
        Index(
            "ix_geo_work_citation_projection_state_scan",
            "status",
            "lease_until",
            "id",
        ),
        Index(
            "ix_geo_work_citation_projection_state_project",
            "project_id",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    projection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_fact_schema_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    source_integrity_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    project_timezone_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    dispatch_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    projected_event_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# 作品引用投影作品级状态：一行一件作品当前最新一代投影/清理请求（并发控制面）。
class WorkCitationWorkProjectionState(TimestamptzBaseModel):
    __tablename__ = "geo_work_citation_work_projection_state"
    __table_args__ = (
        UniqueConstraint(
            "work_id", name="uq_geo_work_citation_work_projection_state_work"
        ),
        CheckConstraint(
            "status IN ('pending', 'dispatched', 'running', 'completed', "
            "'stale', 'failed')",
            name="ck_geo_work_citation_work_projection_state_status",
        ),
        CheckConstraint(
            "requested_generation >= 1",
            name="ck_geo_work_citation_work_projection_state_requested_generation",
        ),
        CheckConstraint(
            "completed_generation >= 0",
            name="ck_geo_work_citation_work_projection_state_completed_generation",
        ),
        CheckConstraint(
            "completed_generation <= requested_generation",
            name="ck_geo_work_citation_work_projection_state_completed_le_req",
        ),
        CheckConstraint(
            "operation IN ('rebuild', 'purge')",
            name="ck_geo_work_citation_work_projection_state_operation",
        ),
        CheckConstraint(
            "operation = 'purge' OR window_start_at < requested_at",
            name="ck_geo_work_citation_work_projection_state_window",
        ),
        CheckConstraint(
            "priority IN (1, 2, 3)",
            name="ck_geo_work_citation_work_projection_state_priority",
        ),
        Index(
            "ix_geo_work_citation_work_projection_state_scan",
            "status",
            "priority",
            "next_retry_at",
            "requested_at",
        ),
        Index(
            "ix_geo_work_citation_work_projection_state_lease",
            "lease_until",
            postgresql_where=text("status IN ('dispatched', 'running')"),
            sqlite_where=text("status IN ('dispatched', 'running')"),
        ),
        Index(
            "ix_geo_work_citation_work_projection_state_project_status",
            "project_id",
            "status",
            "requested_at",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    work_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_tracked_work.id"),
        nullable=False,
    )
    operation: Mapped[str] = mapped_column(String(20), nullable=False)
    request_reason: Mapped[str] = mapped_column(String(32), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    requested_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_generation: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    window_start_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    projection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    dispatch_not_before: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dispatch_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    projected_event_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    coverage_start_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_generation_snapshot: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)


# 作品引用投影项目级控制状态：一项目一行，承载输入校验代际、P0 屏障与维护断点。
class WorkCitationProjectProjectionState(TimestamptzBaseModel):
    __tablename__ = "geo_work_citation_project_projection_state"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            name="uq_geo_work_citation_project_projection_state_project",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_generation: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    run_barrier_active: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    run_barrier_run_state_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    run_barrier_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    run_barrier_lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_maintenance_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    maintenance_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    maintenance_lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    run_cursor_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    run_cursor_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    work_cursor_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reconcile_watermark_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class GeoReportGenerationProjection(TimestamptzBaseModel):
    """GEO 生成域 → 监测域报告只读投影。

    生成域（优化分析 / 文章生成）在结果成功落库后，以独立短事务调用监测域
    ``upsert_generation_report_projection`` 写入脱敏快照；二期竞争周期报告只读
    本表与监测事实，禁止监测域反向导入生成域 ORM / 服务 / API。

    ``snapshot_json`` 仅保存报告所需、已脱敏字段（分析时间窗、问题/优先级/平台/
    优化理由、文章标题/状态/目标来源/文章类型/关联问题）；不保存完整提示词、
    LLM trace、知识库正文或密钥。
    """

    __tablename__ = "geo_report_generation_projection"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "source_type",
            "source_id",
            name="uq_geo_report_generation_projection_source",
        ),
        CheckConstraint(
            "source_type IN ('optimization_analysis', 'article')",
            name="ck_geo_report_generation_projection_source_type",
        ),
        Index(
            "ix_geo_report_generation_projection_project_type",
            "project_id",
            "source_type",
        ),
        Index("ix_geo_report_generation_projection_tenant", "tenant_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # optimization_analysis / article
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 生成域源记录 ID（OptimizationAnalysis.id / GenerateArticle.id）
    source_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 源记录状态快照（succeeded / completed / failed …），供报告判断可用性
    source_status: Mapped[str] = mapped_column(String(32), nullable=False)
    # 源记录完成时间（投影有效时间点）
    effective_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    snapshot_json: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )


class GeoReportOperationalAction(BaseModel):
    """运营行动项台账：可复盘的优化行动（人工维护，独立于监测事实）。

    ``expected_metrics`` 必须带 ``kind='target'``（人工运营目标）；实际结果只能
    来自同范围重算或 ``actual_metric_snapshot``，二者在报告中间隔展示。
    ``optimization_issue_id`` / ``article_id`` / ``tracked_work_id`` 只保存外部
    ID，不建立跨域数据库外键；关联可见性由服务层校验。
    """

    __tablename__ = "geo_report_operational_action"
    __table_args__ = (
        CheckConstraint(
            "priority IN ('P0', 'P1', 'P2')",
            name="ck_geo_report_action_priority",
        ),
        CheckConstraint(
            "action_type IN ('source', 'content', 'publication', 'other')",
            name="ck_geo_report_action_type",
        ),
        CheckConstraint(
            "status IN ('draft', 'planned', 'in_progress', 'completed', 'cancelled')",
            name="ck_geo_report_action_status",
        ),
        Index("ix_geo_report_action_project_period", "project_id", "period_start", "period_end"),
        Index("ix_geo_report_action_tenant", "tenant_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    priority: Mapped[str] = mapped_column(String(8), nullable=False)
    action_type: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    linked_source_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    optimization_issue_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    article_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tracked_work_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_prompt_ids: Mapped[list | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )
    target_platform_codes: Mapped[list | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )
    expected_metrics: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )
    owner: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default="draft", nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    actual_metric_snapshot: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )


class GeoReportTemplateSubscription(BaseModel):
    """二期模板订阅：项目级自动生成配置（默认全量，订阅用于停用与范围配置）。

    唯一键 (project_id, template_code, report_type)；二期仅允许
    ``competitive_periodic_v2 + weekly/monthly/quarterly``（服务与检查约束双重校验）。
    ``prompt_ids`` 可空：为空表示该报告类型使用项目全部活跃 Prompt（默认全量）；
    非空时二期报告仅统计勾选的问题。停用（enabled=false）项目不生成，
    不删除历史 PDF；一期全项目周期任务不受本表影响。
    """

    __tablename__ = "geo_report_template_subscription"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "template_code",
            "report_type",
            name="uq_geo_report_template_subscription",
        ),
        CheckConstraint(
            "template_code = 'competitive_periodic_v2'",
            name="ck_geo_report_subscription_template",
        ),
        CheckConstraint(
            "report_type IN ('weekly', 'monthly', 'quarterly')",
            name="ck_geo_report_subscription_type",
        ),
        Index(
            "ix_geo_report_subscription_enabled",
            "template_code",
            "report_type",
            "enabled",
        ),
        Index("ix_geo_report_subscription_tenant", "tenant_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    template_code: Mapped[str] = mapped_column(String(64), nullable=False)
    report_type: Mapped[str] = mapped_column(String(20), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    # 勾选的 Prompt ID 列表；空/None 表示默认全量（所有活跃 Prompt）
    prompt_ids: Mapped[list | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )
    location_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_subtitle: Mapped[str | None] = mapped_column(String(255), nullable=True)
