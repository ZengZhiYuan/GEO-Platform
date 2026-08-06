"""AI 应用监测领域模型。"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


def _answer_collected_at_default() -> datetime:
    from app.core.timezone import now_store

    return now_store()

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
            "brand_type IN ('target', 'competitor', 'candidate')",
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
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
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
        DateTime(), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    # Expand：新事实 schema 版本与完整性门禁（旧 Run 可空）
    brand_scope_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    fact_schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    normalization_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metric_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fact_integrity_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    fact_integrity_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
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
        DateTime(), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    raw_submit_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    raw_status_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    raw_result_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    query_tasks: Mapped[list["QueryTask"]] = relationship(
        "QueryTask",
        back_populates="provider_batch",
    )


# 查询任务：单条 Prompt 在单个平台上的采集子任务。
class QueryTask(BaseModel):
    __tablename__ = "geo_query_task"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "prompt_id", "platform_code", name="uq_geo_query_task"
        ),
        CheckConstraint(
            "status IN ('pending', 'queued', 'running', 'success', 'failed', 'cancelled')",
            name="ck_geo_query_task_status",
        ),
        CheckConstraint("retry_count >= 0", name="ck_geo_query_task_retry_count"),
        Index("ix_geo_query_task_run_status", "run_id", "status"),
        Index(
            "ix_geo_query_task_platform_status", "platform_code", "status"
        ),
        Index("ix_geo_query_task_status_queued", "status", "queued_at"),
    )

    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    prompt_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("geo_prompt.id"), nullable=False
    )
    platform_code: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("geo_ai_platform.platform_code"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(128), unique=True, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    key_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, default=3, server_default="3", nullable=False
    )
    request_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    response_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queued_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    last_error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_subtask_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_platform_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_mode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_result_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    provider_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_batch_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_provider_batch.id", ondelete="SET NULL"),
        nullable=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    provider_batch: Mapped["ProviderBatch | None"] = relationship(
        "ProviderBatch",
        back_populates="query_tasks",
    )
    answer: Mapped["Answer | None"] = relationship(
        "Answer",
        back_populates="task",
        uselist=False,
    )


# 回答：AI 平台对单条查询任务返回的原始文本与元数据。
class Answer(BaseModel):
    __tablename__ = "geo_answer"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_geo_answer_task"),
        Index("ix_geo_answer_platform_collected", "platform_code", "collected_at"),
    )

    task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_query_task.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform_code: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("geo_ai_platform.platform_code"),
        nullable=False,
    )
    prompt_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_prompt.id"),
        nullable=False,
    )
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(),
        default=_answer_collected_at_default,
        nullable=False,
    )
    raw_response_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    # 对话原文截图 URL（模力指数 data.pageScreenshot）
    page_screenshot_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # provider 返回的整体情感（positive/negative/neutral）
    provider_sentiment: Mapped[str | None] = mapped_column(String(30), nullable=True)
    task: Mapped[QueryTask] = relationship("QueryTask", back_populates="answer")
    citations: Mapped[list["AnswerCitation"]] = relationship(
        "AnswerCitation",
        back_populates="answer",
        order_by="AnswerCitation.citation_no",
    )
    brand_results: Mapped[list["AnswerBrandResult"]] = relationship(
        "AnswerBrandResult",
        back_populates="answer",
    )
    reasoning: Mapped["AnswerReasoning | None"] = relationship(
        "AnswerReasoning",
        back_populates="answer",
        uselist=False,
        cascade="all, delete-orphan",
    )
    provider_brand_rankings: Mapped[list["AnswerProviderBrandRanking"]] = relationship(
        "AnswerProviderBrandRanking",
        back_populates="answer",
        cascade="all, delete-orphan",
    )


# 回答引用：AI 回答中引用的外部来源链接与摘要。
class AnswerCitation(BaseModel):
    __tablename__ = "geo_answer_citation"
    __table_args__ = (
        UniqueConstraint(
            "answer_id", "citation_no", name="uq_geo_answer_citation_answer_no"
        ),
        Index("ix_geo_answer_citation_domain", "domain"),
    )

    answer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_answer.id", ondelete="CASCADE"),
        nullable=False,
    )
    citation_no: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    quoted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 引用站点名称（site/siteName）
    site_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 引用站点图标 URL（icon，字符串或对象形式归一化后）
    icon_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 是否为正文引用（citationList 标记的来源为 true；referenceList 未匹配项为 false）。
    # 模力指数采集链路以 referenceList 为基底落库，citationList 仅用于打标。
    is_citation: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    answer: Mapped[Answer] = relationship("Answer", back_populates="citations")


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
    classified_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)


# 回答品牌识别结果：单条回答中各品牌的提及与位置信息。
class AnswerBrandResult(BaseModel):
    __tablename__ = "geo_answer_brand_result"
    __table_args__ = (
        UniqueConstraint(
            "answer_id",
            "brand_id",
            name="uq_geo_answer_brand_result_answer_brand",
        ),
        Index(
            "ix_geo_answer_brand_result_brand_mentioned",
            "brand_id",
            "is_mentioned",
        ),
    )

    answer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_answer.id", ondelete="CASCADE"),
        nullable=False,
    )
    brand_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_brand.id", ondelete="CASCADE"),
        nullable=False,
    )
    is_mentioned: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    mention_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    first_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(30), nullable=True)
    context_json: Mapped[dict] = mapped_column(
        JSON_VALUE, default=dict, server_default=text("'{}'"), nullable=False
    )
    answer: Mapped[Answer] = relationship("Answer", back_populates="brand_results")


# 回答推理过程：存储 provider 返回的完整推理内容，独立于 geo_answer 主表。
class AnswerReasoning(BaseModel):
    __tablename__ = "geo_answer_reasoning"
    __table_args__ = (
        UniqueConstraint("answer_id", name="uq_geo_answer_reasoning_answer"),
    )

    answer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_answer.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reasoning_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    reasoning_content: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[Answer] = relationship("Answer", back_populates="reasoning")


# 回答第三方品牌排名：模力指数子任务结果中一个品牌在一次回答里的排名观测。
# 每行来自 allRankings / competitorRankings / mentionPosition 的合并结果，是
# collection_source=molizhishu 运行的对外排名口径（average_rank/TopN 等）。
class AnswerProviderBrandRanking(BaseModel):
    __tablename__ = "geo_answer_provider_brand_ranking"
    __table_args__ = (
        UniqueConstraint(
            "answer_id",
            "normalized_brand_name",
            name="uq_geo_answer_provider_brand_ranking_answer_name",
        ),
        CheckConstraint(
            "mention_position IS NULL OR mention_position > 0",
            name="ck_geo_answer_provider_brand_ranking_mention_position",
        ),
        CheckConstraint(
            "competitor_rank IS NULL OR competitor_rank > 0",
            name="ck_geo_answer_provider_brand_ranking_competitor_rank",
        ),
        CheckConstraint(
            "all_rank IS NULL OR all_rank > 0",
            name="ck_geo_answer_provider_brand_ranking_all_rank",
        ),
        CheckConstraint(
            "effective_rank IS NULL OR effective_rank > 0",
            name="ck_geo_answer_provider_brand_ranking_effective_rank",
        ),
        CheckConstraint(
            "normalization_version > 0",
            name="ck_geo_answer_provider_brand_ranking_normalization_version",
        ),
        CheckConstraint(
            "effective_rank_source IS NULL OR effective_rank_source IN "
            "('all_rankings', 'mention_position', 'competitor_rankings')",
            name="ck_geo_answer_provider_brand_ranking_effective_rank_source",
        ),
        Index(
            "ix_geo_answer_provider_brand_ranking_answer_effective",
            "answer_id",
            "effective_rank",
        ),
        Index(
            "ix_geo_answer_provider_brand_ranking_brand_answer",
            "brand_id",
            "answer_id",
        ),
        Index(
            "ix_geo_answer_provider_brand_ranking_name_answer",
            "normalized_brand_name",
            "answer_id",
        ),
        Index(
            "ix_geo_answer_provider_brand_ranking_answer_target",
            "answer_id",
            "is_target",
        ),
        Index(
            "uq_geo_answer_provider_brand_ranking_one_target",
            "answer_id",
            unique=True,
            postgresql_where=text("is_target = true AND is_deleted = false"),
            sqlite_where=text("is_target = 1 AND is_deleted = 0"),
        ),
    )

    answer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_answer.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    brand_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_brand.id", ondelete="SET NULL"),
        nullable=True,
    )
    provider_brand_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_brand_name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_target: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    in_competitor_rankings: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    in_all_rankings: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    mention_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    competitor_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    all_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effective_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effective_rank_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rank_conflict: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    normalization_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    answer: Mapped[Answer] = relationship(
        "Answer", back_populates="provider_brand_rankings"
    )


# 监测计划：按 cron 表达式定时触发项目监测运行。
class MonitorSchedule(BaseModel):
    __tablename__ = "geo_monitor_schedule"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "name", name="uq_geo_monitor_schedule_project_name"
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
        DateTime(), nullable=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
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
    planned_fire_time: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    actual_fire_time: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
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


# 品牌情绪回答级提取状态：区分 success / failed / skipped。
class BrandSentimentExtraction(BaseModel):
    __tablename__ = "geo_brand_sentiment_extraction"
    __table_args__ = (
        UniqueConstraint(
            "answer_id",
            "brand_id",
            name="uq_geo_brand_sentiment_extraction_answer_brand",
        ),
        CheckConstraint(
            "status IN ('success', 'failed', 'skipped')",
            name="ck_geo_brand_sentiment_extraction_status",
        ),
        Index(
            "ix_geo_brand_sentiment_extraction_run_platform",
            "run_id",
            "platform_code",
            "status",
        ),
        Index(
            "ix_geo_brand_sentiment_extraction_project_run",
            "project_id",
            "run_id",
        ),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    answer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_answer.id", ondelete="CASCADE"),
        nullable=False,
    )
    prompt_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_prompt.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    brand_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_brand.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    matched_alias: Mapped[str | None] = mapped_column(String(255), nullable=True)
    positive_phrase_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    negative_phrase_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


# 品牌情绪评价词明细：按 answer + brand + sentiment + normalized_phrase 去重。
class BrandSentimentPhrase(BaseModel):
    __tablename__ = "geo_brand_sentiment_phrase"
    __table_args__ = (
        UniqueConstraint(
            "answer_id",
            "brand_id",
            "sentiment",
            "normalized_phrase",
            name="uq_geo_brand_sentiment_phrase_answer_brand_sent_norm",
        ),
        CheckConstraint(
            "sentiment IN ('positive', 'negative')",
            name="ck_geo_brand_sentiment_phrase_sentiment",
        ),
        Index(
            "ix_geo_brand_sentiment_phrase_project_norm",
            "project_id",
            "normalized_phrase",
            "sentiment",
        ),
        Index(
            "ix_geo_brand_sentiment_phrase_run_platform",
            "run_id",
            "platform_code",
            "sentiment",
        ),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    answer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_answer.id", ondelete="CASCADE"),
        nullable=False,
    )
    prompt_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_prompt.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    brand_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_brand.id", ondelete="CASCADE"),
        nullable=False,
    )
    sentiment: Mapped[str] = mapped_column(String(20), nullable=False)
    raw_phrase: Mapped[str] = mapped_column(String(100), nullable=False)
    normalized_phrase: Mapped[str] = mapped_column(String(100), nullable=False)
    evidence_text: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    extraction_model_provider: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    extraction_model_name: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
