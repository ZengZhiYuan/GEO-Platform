"""骨架分析领域模型：Run / UrlClassification / ArticleGuide / Task。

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

# 信源文章骨架分析：一次 Top 信源聚合 + URL 分类 + 骨架产出作业。
class SkeletonAnalysisRun(BaseModel):
    __tablename__ = "geo_skeleton_analysis_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','succeeded','partial_success','failed')",
            name="ck_geo_skeleton_analysis_run_status",
        ),
        CheckConstraint(
            "source_count >= 0 AND url_total >= 0 AND url_classified >= 0"
            " AND url_classification_failed >= 0"
            " AND url_classified + url_classification_failed <= url_total"
            " AND combo_total >= 0 AND combo_succeeded >= 0"
            " AND combo_skipped >= 0 AND combo_failed >= 0"
            " AND combo_succeeded + combo_skipped + combo_failed <= combo_total",
            name="ck_geo_skeleton_analysis_run_counters",
        ),
        Index("ix_geo_skeleton_analysis_run_project_status", "project_id", "status"),
        Index("ix_geo_skeleton_analysis_run_project_created", "project_id", "created_at"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    window_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    top_n: Mapped[int] = mapped_column(Integer, nullable=False)
    params: Mapped[dict | None] = mapped_column(JSON_VALUE)
    source_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    url_total: Mapped[int] = mapped_column(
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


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
            "fetch_status IN ('not_attempted','succeeded','skipped')",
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


# 骨架产出：按 run × 信源 × 文章类型唯一的指南与抓取台账。
class SkeletonArticleGuide(BaseModel):
    __tablename__ = "geo_skeleton_article_guide"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "normalized_domain",
            "article_type_code",
            name="uq_geo_skeleton_article_guide_run_domain_type",
        ),
        CheckConstraint(
            "status IN ('succeeded','skipped')",
            name="ck_geo_skeleton_article_guide_status",
        ),
        Index(
            "ix_geo_skeleton_article_guide_project_domain_type",
            "project_id",
            "normalized_domain",
            "article_type_code",
        ),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    site_name: Mapped[str | None] = mapped_column(String(255))
    article_type_code: Mapped[str] = mapped_column(String(64), nullable=False)
    article_type_name: Mapped[str] = mapped_column(String(64), nullable=False)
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
    fetch_attempted: Mapped[int | None] = mapped_column(Integer)
    fetch_succeeded: Mapped[int | None] = mapped_column(Integer)
    fetch_skipped: Mapped[int | None] = mapped_column(Integer)
    fetch_method_counts: Mapped[dict | None] = mapped_column(JSON_VALUE)
    guide_markdown: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )


# 骨架分析子任务：按信源分类或按「信源 × 文章类型」组合执行。
class SkeletonTask(BaseModel):
    __tablename__ = "geo_skeleton_task"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('classification','combo')",
            name="ck_geo_skeleton_task_kind",
        ),
        CheckConstraint(
            "(kind = 'classification' AND article_type_code IS NULL)"
            " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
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
            "run_id", "normalized_domain", "article_type_code",
            unique=True,
            postgresql_where=text("kind = 'combo' AND is_deleted = false"),
            sqlite_where=text("kind = 'combo' AND is_deleted = 0"),
        ),
        Index("ix_geo_skeleton_task_run_kind_status", "run_id", "kind", "status", "id"),
        Index("ix_geo_skeleton_task_dispatch_due", "status", "next_dispatch_at", "id"),
        Index("ix_geo_skeleton_task_lease_due", "status", "lease_expires_at", "id"),
        Index("ix_geo_skeleton_task_tenant_project", "tenant_id", "project_id"),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    normalized_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    article_type_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    site_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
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
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_dispatch_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_summary: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
