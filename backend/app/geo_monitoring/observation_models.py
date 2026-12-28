"""Observation 统一事实模型（Expand：无 FK、12 位号段主键）。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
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
from sqlalchemy.schema import Table

from app.models.segment_id import SegmentIdBaseModel

JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")

FACT_ID_RANGE_CHECK = "id BETWEEN 100000000000 AND 999999999999"
FACT_ID_COL_RANGE = (
    "{col} BETWEEN 100000000000 AND 999999999999"
)
FACT_ID_COL_RANGE_NULLABLE = (
    "({col} IS NULL OR {col} BETWEEN 100000000000 AND 999999999999)"
)

# Expand 阶段当前事实 / 归一化 / 指标版本（Run 创建时冻结）
CURRENT_FACT_SCHEMA_VERSION = 1
CURRENT_NORMALIZATION_VERSION = 1
CURRENT_METRIC_VERSION = 1
MIN_FACT_ID = 100_000_000_000
MAX_FACT_ID = 999_999_999_999


class Observation(SegmentIdBaseModel):
    """Run × Prompt × Platform 回答事实。"""

    __tablename__ = "geo_observation"
    __table_args__ = (
        CheckConstraint(FACT_ID_RANGE_CHECK, name="ck_geo_observation_id_range"),
        CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'cancelled')",
            name="ck_geo_observation_status",
        ),
        UniqueConstraint(
            "run_id",
            "prompt_id",
            "platform_code",
            name="uq_geo_observation_run_prompt_platform",
        ),
        Index(
            "ix_geo_observation_project_run_prompt_platform_status",
            "project_id",
            "run_id",
            "prompt_id",
            "platform_code",
            "status",
        ),
        Index(
            "ix_geo_observation_project_prompt_platform_collected",
            "project_id",
            "prompt_id",
            "platform_code",
            "collected_at",
        ),
        Index(
            "ix_geo_observation_run_status_valid_brand",
            "run_id",
            "status",
            "is_valid",
            "contains_brand",
        ),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    is_valid: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    invalid_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    contains_brand: Mapped[bool] = mapped_column(Boolean, nullable=False)
    contains_brand_match_json: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    page_screenshot_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_sentiment: Mapped[str | None] = mapped_column(String(30), nullable=True)
    provider_keyword_evaluations_json: Mapped[list | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    reasoning_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    reasoning_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_keywords: Mapped[list | dict | None] = mapped_column(JSON_VALUE, nullable=True)
    raw_response_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    normalization_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class CollectionAttempt(SegmentIdBaseModel):
    """Observation 采集尝试审计。"""

    __tablename__ = "geo_collection_attempt"
    __table_args__ = (
        CheckConstraint(FACT_ID_RANGE_CHECK, name="ck_geo_collection_attempt_id_range"),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="observation_id"),
            name="ck_geo_collection_attempt_observation_id_range",
        ),
        UniqueConstraint(
            "observation_id",
            "attempt_no",
            name="uq_geo_collection_attempt_observation_no",
        ),
        Index(
            "uq_geo_collection_attempt_provider_task",
            "provider_mode",
            "provider_task_id",
            "provider_subtask_id",
            unique=True,
            postgresql_where=text(
                "provider_task_id IS NOT NULL AND provider_subtask_id IS NOT NULL"
            ),
            sqlite_where=text(
                "provider_task_id IS NOT NULL AND provider_subtask_id IS NOT NULL"
            ),
        ),
        Index(
            "ix_geo_collection_attempt_observation_status_no",
            "observation_id",
            "provider_status",
            "attempt_no",
        ),
        Index(
            "ix_geo_collection_attempt_batch_status",
            "provider_batch_id",
            "provider_status",
        ),
        Index("ix_geo_collection_attempt_observation_id", "observation_id"),
    )

    observation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_batch_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_subtask_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_platform_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    request_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    response_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_result_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BrandIdentity(SegmentIdBaseModel):
    """项目内稳定品牌身份。"""

    __tablename__ = "geo_brand_identity"
    __table_args__ = (
        CheckConstraint(FACT_ID_RANGE_CHECK, name="ck_geo_brand_identity_id_range"),
        CheckConstraint(
            "identity_type IN ('configured', 'provider_only')",
            name="ck_geo_brand_identity_type",
        ),
        UniqueConstraint(
            "project_id",
            "normalization_version",
            "canonical_key",
            name="uq_geo_brand_identity_project_version_key",
        ),
        Index(
            "ix_geo_brand_identity_project_canonical",
            "project_id",
            "canonical_key",
        ),
        Index("ix_geo_brand_identity_configured_brand_id", "configured_brand_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    configured_brand_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    canonical_key: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    identity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    normalization_version: Mapped[int] = mapped_column(Integer, nullable=False)


class BrandIdentityAlias(SegmentIdBaseModel):
    """BrandIdentity 别名（版本化归一化键 + 原始别名幂等）。"""

    __tablename__ = "geo_brand_identity_alias"
    __table_args__ = (
        CheckConstraint(
            FACT_ID_RANGE_CHECK, name="ck_geo_brand_identity_alias_id_range"
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="brand_identity_id"),
            name="ck_geo_brand_identity_alias_identity_id_range",
        ),
        UniqueConstraint(
            "project_id",
            "normalization_version",
            "normalized_alias_key",
            name="uq_geo_brand_identity_alias_project_version_key",
        ),
        UniqueConstraint(
            "brand_identity_id",
            "raw_name",
            "alias_source",
            name="uq_geo_brand_identity_alias_identity_raw_source",
        ),
        Index("ix_geo_brand_identity_alias_identity_id", "brand_identity_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_identity_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    raw_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_alias_key: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_source: Mapped[str] = mapped_column(String(32), nullable=False)
    normalization_version: Mapped[int] = mapped_column(Integer, nullable=False)


class RunBrandScope(SegmentIdBaseModel):
    """Run 冻结品牌范围成员。"""

    __tablename__ = "geo_run_brand_scope"
    __table_args__ = (
        CheckConstraint(FACT_ID_RANGE_CHECK, name="ck_geo_run_brand_scope_id_range"),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="brand_identity_id"),
            name="ck_geo_run_brand_scope_identity_id_range",
        ),
        CheckConstraint(
            "brand_role IN ('target', 'competitor', 'provider_only')",
            name="ck_geo_run_brand_scope_role",
        ),
        UniqueConstraint(
            "run_id",
            "brand_identity_id",
            name="uq_geo_run_brand_scope_run_identity",
        ),
        Index(
            "ix_geo_run_brand_scope_run_identity",
            "run_id",
            "brand_identity_id",
        ),
        # 批量解析品牌专属 Run 集合：品牌 ID + 生效代次 + Run
        Index(
            "ix_geo_run_brand_scope_brand_generation_run",
            "configured_brand_id_snapshot",
            "activation_generation_snapshot",
            "run_id",
        ),
        CheckConstraint(
            "activation_generation_snapshot IS NULL "
            "OR activation_generation_snapshot >= 1",
            name="ck_geo_run_brand_scope_generation",
        ),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    brand_identity_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    configured_brand_id_snapshot: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    brand_key_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    brand_role: Mapped[str] = mapped_column(String(32), nullable=False)
    is_configured: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Run 创建时冻结的竞品生效代次；目标品牌固定写 1，provider-only 为 NULL
    activation_generation_snapshot: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    # Run 级标准名 + 启用别名的完整匹配快照（schema v1）；上线前旧 Run 保持 NULL
    match_aliases_snapshot: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )


class ObservationBrand(SegmentIdBaseModel):
    """Observation × RunBrandScope 品牌事实。"""

    __tablename__ = "geo_observation_brand"
    __table_args__ = (
        CheckConstraint(FACT_ID_RANGE_CHECK, name="ck_geo_observation_brand_id_range"),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="observation_id"),
            name="ck_geo_observation_brand_observation_id_range",
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="run_brand_scope_id"),
            name="ck_geo_observation_brand_scope_id_range",
        ),
        UniqueConstraint(
            "observation_id",
            "run_brand_scope_id",
            name="uq_geo_observation_brand_observation_scope",
        ),
        Index(
            "ix_geo_observation_brand_scope_observation",
            "run_brand_scope_id",
            "observation_id",
        ),
        Index(
            "ix_geo_observation_brand_observation_mentioned_rank",
            "observation_id",
            "is_mentioned",
            "rank_no",
        ),
        Index(
            "ix_geo_observation_brand_scope_mentioned_rank",
            "run_brand_scope_id",
            "is_mentioned",
            "rank_no",
        ),
        Index(
            "ix_geo_observation_brand_obs_mentioned_ranked",
            "observation_id",
            "run_brand_scope_id",
            "rank_no",
            postgresql_where=text("is_mentioned = true AND rank_no IS NOT NULL"),
            sqlite_where=text("is_mentioned = 1 AND rank_no IS NOT NULL"),
        ),
    )

    observation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_brand_scope_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_mentioned: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    mention_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    first_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rank_source_detail: Mapped[str | None] = mapped_column(String(64), nullable=True)
    in_provider_global_ranking: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    sentiment_label: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source_rank_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    analysis_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ObservationCitation(SegmentIdBaseModel):
    """Observation 引用事实。"""

    __tablename__ = "geo_observation_citation"
    __table_args__ = (
        CheckConstraint(
            FACT_ID_RANGE_CHECK, name="ck_geo_observation_citation_id_range"
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="observation_id"),
            name="ck_geo_observation_citation_observation_id_range",
        ),
        UniqueConstraint(
            "observation_id",
            "citation_no",
            name="uq_geo_observation_citation_observation_no",
        ),
        Index(
            "ix_geo_observation_citation_observation_is_citation",
            "observation_id",
            "is_citation",
        ),
        Index(
            "ix_geo_observation_citation_source_domain_observation",
            "source_type",
            "normalized_domain",
            "observation_id",
        ),
        Index(
            "ix_geo_observation_citation_domain_observation",
            "normalized_domain",
            "observation_id",
        ),
        # 总引用口径不限制 is_citation：索引覆盖 true / false 全部来源事实。
        Index(
            "ix_geo_observation_citation_match_hash_observation",
            "url_match_version",
            "url_match_hash",
            "observation_id",
            postgresql_where=text("url_match_hash IS NOT NULL"),
            sqlite_where=text("url_match_hash IS NOT NULL"),
        ),
        Index(
            "ix_geo_observation_citation_legacy_url_observation",
            text("substr(normalized_url, 1, 256)"),
            "observation_id",
            postgresql_where=text(
                "url_match_version IS NULL "
                "AND url_match_hash IS NULL AND normalized_url IS NOT NULL"
            ),
            sqlite_where=text(
                "url_match_version IS NULL "
                "AND url_match_hash IS NULL AND normalized_url IS NOT NULL"
            ),
        ),
        # 标题前缀只帮助索引查找；匹配仍比较完整 title_match_value。
        Index(
            "ix_geo_observation_citation_title_match_observation",
            text("substr(title_match_value, 1, 128)"),
            "observation_id",
            postgresql_where=text("title_match_value IS NOT NULL"),
            sqlite_where=text("title_match_value IS NOT NULL"),
        ),
    )

    observation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    citation_no: Mapped[int] = mapped_column(Integer, nullable=False)
    # 去重前的原始正整数编号：模力指数保留 provider index；旧行为 NULL。
    provider_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 落库 citation_no 的来源：provider_index / adapter_index / generated；
    # 旧行为 NULL，表示编号来源未知，不得提升为可信编号。
    citation_no_source: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 标题整理派生值（小红书标题精确匹配用）；原 title 仍是事实。
    # NULL 表示尚未回填或整理后为空，不能据此判断来源不是小红书。
    title_match_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url_match_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    url_match_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    classifier_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quoted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    site_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    icon_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_citation: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )


class BrandSentimentPhrase(SegmentIdBaseModel):
    """ObservationBrand 级情感评价词（Contract 0031 重命名后的最终表名）。"""

    # 约束/索引名称保留 geo_observation_sentiment_phrase 前缀为设计 §3.2 接受的
    # 美观性偏差（避免跨数据库不可移植的 rename_constraint，语义不变）。
    __tablename__ = "geo_brand_sentiment_phrase"
    __table_args__ = (
        CheckConstraint(
            FACT_ID_RANGE_CHECK, name="ck_geo_observation_sentiment_phrase_id_range"
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="observation_brand_id"),
            name="ck_geo_observation_sentiment_phrase_brand_id_range",
        ),
        CheckConstraint(
            "sentiment IN ('positive', 'negative', 'neutral')",
            name="ck_geo_observation_sentiment_phrase_sentiment",
        ),
        UniqueConstraint(
            "observation_brand_id",
            "sentiment",
            "normalized_phrase",
            name="uq_geo_observation_sentiment_phrase_brand_sent_norm",
        ),
        Index(
            "ix_geo_observation_sentiment_phrase_brand_sentiment",
            "observation_brand_id",
            "sentiment",
        ),
        Index(
            "ix_geo_observation_sentiment_phrase_sentiment_norm",
            "sentiment",
            "normalized_phrase",
        ),
    )

    observation_brand_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sentiment: Mapped[str] = mapped_column(String(20), nullable=False)
    raw_phrase: Mapped[str] = mapped_column(String(100), nullable=False)
    normalized_phrase: Mapped[str] = mapped_column(String(100), nullable=False)
    evidence_text: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    extraction_model_provider: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    extraction_model_name: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    extraction_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 来源解析处理元数据；NULL 表示尚未处理。只保存状态、指纹、问题编号及原因，
    # 不保存 URL 或关联 ID 列表（关联事实只在 phrase_citation 表）。
    citation_resolution_json: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )


class ObservationAnalysisState(SegmentIdBaseModel):
    """分析器状态：Observation 级或 ObservationBrand 级。"""

    __tablename__ = "geo_observation_analysis_state"
    __table_args__ = (
        CheckConstraint(
            FACT_ID_RANGE_CHECK, name="ck_geo_observation_analysis_state_id_range"
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE.format(col="observation_id"),
            name="ck_geo_observation_analysis_state_observation_id_range",
        ),
        CheckConstraint(
            FACT_ID_COL_RANGE_NULLABLE.format(col="observation_brand_id"),
            name="ck_geo_observation_analysis_state_brand_id_range",
        ),
        CheckConstraint(
            "(analyzer_code IN ('brand', 'citation') AND observation_brand_id IS NULL) "
            "OR (analyzer_code = 'sentiment' AND observation_brand_id IS NOT NULL)",
            name="ck_geo_analysis_state_target_kind",
        ),
        CheckConstraint(
            "analyzer_code IN ('brand', 'citation', 'sentiment')",
            name="ck_geo_analysis_state_analyzer_code",
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'skipped')",
            name="ck_geo_analysis_state_status",
        ),
        Index(
            "uq_geo_analysis_state_observation_analyzer",
            "observation_id",
            "analyzer_code",
            unique=True,
            postgresql_where=text("observation_brand_id IS NULL"),
            sqlite_where=text("observation_brand_id IS NULL"),
        ),
        Index(
            "uq_geo_analysis_state_brand_analyzer",
            "observation_id",
            "analyzer_code",
            "observation_brand_id",
            unique=True,
            postgresql_where=text("observation_brand_id IS NOT NULL"),
            sqlite_where=text("observation_brand_id IS NOT NULL"),
        ),
        Index(
            "ix_geo_observation_analysis_state_observation_brand",
            "observation_id",
            "observation_brand_id",
        ),
        Index(
            "ix_geo_analysis_state_obs_brand_status",
            "observation_id",
            "status",
            postgresql_where=text(
                "analyzer_code = 'brand' AND observation_brand_id IS NULL"
            ),
            sqlite_where=text(
                "analyzer_code = 'brand' AND observation_brand_id IS NULL"
            ),
        ),
        Index(
            "ix_geo_analysis_state_obs_sentiment_status",
            "observation_id",
            "observation_brand_id",
            "status",
            postgresql_where=text("analyzer_code = 'sentiment'"),
            sqlite_where=text("analyzer_code = 'sentiment'"),
        ),
    )

    observation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    observation_brand_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    analyzer_code: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    analysis_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PlatformInsight(SegmentIdBaseModel):
    """非确定性平台洞察（不含确定性 KPI 列）。"""

    __tablename__ = "geo_platform_insight"
    __table_args__ = (
        CheckConstraint(FACT_ID_RANGE_CHECK, name="ck_geo_platform_insight_id_range"),
        CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'skipped')",
            name="ck_geo_platform_insight_status",
        ),
        UniqueConstraint(
            "run_id",
            "platform_code",
            "insight_code",
            "analysis_version",
            name="uq_geo_platform_insight_run_platform_code_version",
        ),
        Index(
            "ix_geo_platform_insight_run_platform",
            "run_id",
            "platform_code",
        ),
    )

    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    insight_code: Mapped[str] = mapped_column(String(64), nullable=False)
    analysis_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    content_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    model_provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


NEW_FACT_TABLES: tuple[Table, ...] = (
    Observation.__table__,
    CollectionAttempt.__table__,
    BrandIdentity.__table__,
    BrandIdentityAlias.__table__,
    RunBrandScope.__table__,
    ObservationBrand.__table__,
    ObservationCitation.__table__,
    BrandSentimentPhrase.__table__,
    ObservationAnalysisState.__table__,
    PlatformInsight.__table__,
)
