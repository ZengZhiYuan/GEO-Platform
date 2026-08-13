"""优化分析作业与问题 API 的输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

AnalysisRunStatus = Literal["none", "pending", "running", "succeeded", "failed"]


class OptimizationPlatform(BaseModel):
    platform_code: str
    platform_name: str


class OptimizationIssueItem(BaseModel):
    id: int
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    core_keyword_id: int | None
    core_keyword: str | None
    contains_brand: bool
    priority: str
    optimization_reason: str
    analyzed_at: datetime
    optimization_platforms: list[OptimizationPlatform]


class OptimizationAnalysisMeta(BaseModel):
    id: int
    period_start: datetime
    period_end: datetime
    monitor_run_ids: list[int]
    analyzed_range_count: int


class OptimizationIssuesResponse(BaseModel):
    analysis: OptimizationAnalysisMeta | None
    issues: list[OptimizationIssueItem]
    total: int
    analysis_run_status: AnalysisRunStatus


class OptimizationAnalysisRunResponse(BaseModel):
    """人工重跑 POST 成功响应 data。"""

    id: int
    status: str
    period_start: datetime
    period_end: datetime
