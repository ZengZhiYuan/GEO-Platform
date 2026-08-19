"""多维度骨架分析查询响应。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

class SkeletonAnalysisDimension(StrEnum):
    SOURCE_TYPE = "source_type"
    CROSS_SOURCE_TYPE = "cross_source_type"
    SOURCE_CHAMPION = "source_champion"
    GLOBAL_CHAMPION = "global_champion"


class SkeletonResultStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    FAILED = "failed"
    SKIPPED = "skipped"
    SUCCEEDED = "succeeded"


class SkeletonRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"


class SkeletonResultSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: int
    analysis_dimension: SkeletonAnalysisDimension | None
    status: SkeletonResultStatus
    normalized_domain: str | None
    article_type_code: str | None
    article_type_name: str | None
    sample_count: int
    citation_count: int
    original_champion: str | None = None
    selected_article: str | None = None
    fallback_used: bool = False
    has_guide_json: bool = False
    has_guide_markdown: bool = False


class SkeletonRunSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    project_id: int
    status: SkeletonRunStatus
    window_start: datetime
    window_end: datetime
    source_count: int
    url_total: int
    url_classified: int
    url_classification_failed: int
    combo_total: int
    combo_succeeded: int
    combo_skipped: int
    combo_failed: int
    dimension_counts: dict[str, int]


class SkeletonResultDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: int
    run_id: int
    analysis_dimension: SkeletonAnalysisDimension | None
    status: SkeletonResultStatus
    normalized_domain: str | None
    site_name: str | None
    article_type_code: str | None
    article_type_name: str | None
    input_snapshot: dict[str, Any]
    error_summary: dict[str, Any] | None
    selection_summary: dict[str, Any] | None
    fetch_total: int | None
    fetch_succeeded: int | None
    fetch_method_counts: dict[str, int] | None
    candidates: list[dict[str, Any]]
    started_at: datetime | None
    completed_at: datetime | None
    llm_input_url_ids: list[int] | None
    guide_json: dict[str, Any] | None
    guide_markdown: str | None
    model_name: str | None
    prompt_version: int | None
