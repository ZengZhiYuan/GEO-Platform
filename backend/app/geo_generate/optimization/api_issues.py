"""待优化问题查询 API。"""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.optimization.schemas import (
    AnalysisRunStatus,
    OptimizationAnalysisMeta,
    OptimizationIssueItem,
    OptimizationIssuesResponse,
)
from app.geo_generate.articles import service as article_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/optimization-issues",
    summary="查询待优化问题（创作向导第一步）",
)
def list_optimization_issues(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    analysis, issues, analysis_run_status = article_service.get_workbench_issues(
        db, project_id=project_id
    )
    analysis_meta = None
    if analysis is not None:
        monitor_run_ids = list(analysis.monitor_run_ids or [])
        analysis_meta = OptimizationAnalysisMeta(
            id=analysis.id,
            period_start=analysis.period_start,
            period_end=analysis.period_end,
            monitor_run_ids=monitor_run_ids,
            analyzed_range_count=len(monitor_run_ids),
        )
    issue_items = [
        OptimizationIssueItem(
            id=issue.id,
            prompt_id=issue.prompt_id,
            prompt_text=issue.prompt_text,
            prompt_type=issue.prompt_type,
            prompt_type_label=issue.prompt_type_label,
            core_keyword_id=issue.core_keyword_id,
            core_keyword=issue.core_keyword,
            contains_brand=issue.contains_brand,
            priority=issue.priority,
            optimization_reason=issue.optimization_reason,
            analyzed_at=issue.analyzed_at,
            optimization_platforms=article_service._derive_optimization_platforms(
                issue.platform_results
            ),
        )
        for issue in issues
    ]
    payload = OptimizationIssuesResponse(
        analysis=analysis_meta,
        issues=issue_items,
        total=len(issue_items),
        analysis_run_status=cast(AnalysisRunStatus, analysis_run_status),
    )
    return success(payload.model_dump(mode="json"))
