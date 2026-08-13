"""优化分析领域模型：OptimizationAnalysis / OptimizationIssue。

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
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    monitor_run_ids: Mapped[list] = mapped_column(
        JSON_VALUE, nullable=False, default=list, server_default=text("'[]'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    reason_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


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
    analyzed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
