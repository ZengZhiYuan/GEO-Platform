"""AI 对话记录问题聚合 API。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import ResponseModel, success
from app.geo_monitoring.schemas import (
    ConversationAnswersOut,
    ConversationQuestionsOut,
    EvaluationTagClusterMethod,
    EvaluationTagsOut,
)
from app.geo_monitoring.services import conversations as conversations_service
from app.geo_monitoring.services import evaluation_tags as evaluation_tags_service
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope, scope_payload
from app.geo_monitoring.services.analytics_cache import cache_aside_get_or_build
from app.geo_monitoring.services.exports import csv_file_response, xlsx_file_response
from app.geo_monitoring.services.observation_readers import resolve_reader_scope
from app.geo_monitoring.services.observation_scope import ObservationScope
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.prompt_taxonomy_filter import (
    normalize_id_list,
    taxonomy_cache_params,
)

router = APIRouter()


def _scope_query_kwargs(
    scope,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
) -> dict:
    """ObservationScope / AnalysisScope → list_conversation_* kwargs."""
    if isinstance(scope, ObservationScope):
        period_run_ids = (
            tuple(scope.eligible.run_ids)
            if len(scope.eligible.run_ids) != 1
            else None
        )
        return {
            "run_id": scope.eligible.anchor_run_id,
            "run_ids": period_run_ids,
            "start_at": start_at,
            "end_at": end_at,
            "selection_fingerprint": scope.data_fingerprint,
        }

    use_answer_time_filter = scope.mode == "single_run" and (
        scope.answer_start_at is not None or scope.answer_end_at is not None
    )
    period_run_ids = None if scope.mode == "single_run" else tuple(scope.run_ids)
    return {
        "run_id": scope.anchor_run_id,
        "run_ids": period_run_ids,
        "start_at": start_at if use_answer_time_filter else None,
        "end_at": end_at if use_answer_time_filter else None,
        "selection_fingerprint": scope.selection_fingerprint,
    }


@router.get(
    "/projects/{project_id}/conversation-questions",
    summary="AI 对话记录主表（回答粒度）",
    response_model=ResponseModel[ConversationQuestionsOut],
)
def list_conversation_questions(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(
        None,
        ge=1,
        description="指定运行 ID；不传且无时间范围时返回项目全部历史回答",
    ),
    platform_codes: list[str] | None = Query(None),
    platformCodes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    keyword: str | None = Query(None, max_length=200),
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    resolved_platforms = (
        platform_codes if platform_codes is not None else platformCodes
    )
    prompt_ids = normalize_id_list(prompt_ids)
    # 无 run_id、无时间：全历史（compatible cohort，不强制 latest_snapshot）
    if run_id is None and start_at is None and end_at is None:
        data = conversations_service._build_conversation_questions_from_scope(
            db,
            project_id,
            None,
            platform_codes=resolved_platforms,
            keyword=keyword,
            prompt_ids=prompt_ids,
            page=page,
            page_size=page_size,
        )
        return success(data)

    project, scope, _data_scope = resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=resolved_platforms,
        latest_snapshot=False,
    )
    params: dict = {
        "page": page,
        "page_size": page_size,
        "shape": "answer_row_v1",
    }
    if keyword or resolved_platforms or prompt_ids is not None:
        params = {
            **params,
            "keyword": keyword or "",
            "platform_codes": sorted(resolved_platforms or []),
            **taxonomy_cache_params(prompt_ids=prompt_ids),
        }
    data = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="conversation_questions",
        params=params,
        builder=lambda: conversations_service._build_conversation_questions_from_scope(
            db,
            project_id,
            scope,
            platform_codes=resolved_platforms,
            keyword=keyword,
            prompt_ids=prompt_ids,
            page=page,
            page_size=page_size,
            request_start_at=start_at,
            request_end_at=end_at,
        ),
        request_start_at=start_at,
        request_end_at=end_at,
    )
    return success(data)


@router.get(
    "/projects/{project_id}/conversation-questions/{prompt_id}/answers",
    summary="获取指定问题下各平台回答详情",
    response_model=ResponseModel[ConversationAnswersOut],
)
def list_conversation_question_answers(
    project_id: int = Path(..., ge=1),
    prompt_id: int = Path(..., ge=1),
    run_id: int | None = Query(
        None,
        ge=1,
        description="指定运行 ID；不传且无时间范围时返回该问题全部历史回答",
    ),
    platform_codes: list[str] | None = Query(None),
    platformCodes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    resolved_platforms = (
        platform_codes if platform_codes is not None else platformCodes
    )
    if run_id is None and start_at is None and end_at is None:
        data = conversations_service.list_conversation_question_answers(
            db,
            project_id,
            prompt_id,
            run_id=None,
            run_ids=None,
            platform_codes=resolved_platforms,
            start_at=None,
            end_at=None,
            page=page,
            page_size=page_size,
        )
        return success(data)

    _project, scope, data_scope = resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=[prompt_id],
        platform_codes=resolved_platforms,
        latest_snapshot=False,
    )
    scope_kwargs = _scope_query_kwargs(scope, start_at=start_at, end_at=end_at)
    data = conversations_service.list_conversation_question_answers(
        db,
        project_id,
        prompt_id,
        run_id=scope_kwargs["run_id"],
        run_ids=scope_kwargs["run_ids"],
        platform_codes=resolved_platforms,
        start_at=scope_kwargs["start_at"],
        end_at=scope_kwargs["end_at"],
        page=page,
        page_size=page_size,
    )
    data["data_scope"] = data_scope
    if scope.eligible.anchor_run_id is not None:
        data["run_id"] = scope.eligible.anchor_run_id
    return success(data)


@router.get(
    "/projects/{project_id}/conversation-questions/{prompt_id}/evaluation-tags",
    summary="高频评价标签聚类",
    response_model=ResponseModel[EvaluationTagsOut],
)
def list_evaluation_tags(
    project_id: int = Path(..., ge=1),
    prompt_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1),
    platform_codes: list[str] | None = Query(None),
    platformCodes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    limit: int = Query(10, ge=1, le=50),
    cluster_method: str = Query(
        EvaluationTagClusterMethod.AUTO.value,
        description="rule=仅规则；llm=优先 LLM；auto=先规则命中，否则样本足够时 LLM",
    ),
    db: Session = Depends(get_db),
) -> dict:
    # evaluation-tags 仍走 AnalysisScope（短语聚类未在 Task 16 切换）。
    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
    )
    scope_kwargs = _scope_query_kwargs(scope, start_at=start_at, end_at=end_at)
    data = evaluation_tags_service.cluster_evaluation_tags(
        db,
        project_id,
        prompt_id,
        run_id=scope_kwargs["run_id"],
        run_ids=scope_kwargs["run_ids"],
        platform_codes=platform_codes if platform_codes is not None else platformCodes,
        start_at=scope_kwargs["start_at"],
        end_at=scope_kwargs["end_at"],
        selection_fingerprint=scope_kwargs["selection_fingerprint"],
        limit=limit,
        cluster_method=cluster_method,
    )
    data["data_scope"] = scope_payload(scope)
    if scope.anchor_run_id is not None:
        data["run_id"] = scope.anchor_run_id
    return success(data)


@router.get(
    "/projects/{project_id}/conversation-questions/export",
    summary="导出 AI 对话记录主表 CSV / Excel",
)
def export_conversation_questions(
    project_id: int = Path(..., ge=1),
    run_id: int | None = Query(None, ge=1),
    platform_codes: list[str] | None = Query(None),
    platformCodes: list[str] | None = Query(None),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    keyword: str | None = Query(None, max_length=200),
    prompt_ids: list[int] | None = Query(
        None, description="监测问题 Prompt ID，可重复 query"
    ),
    format: Literal["csv", "xlsx"] = Query(
        "csv",
        description="导出格式：csv（默认）或 xlsx（带表头样式）",
    ),
    db: Session = Depends(get_db),
):
    resolved_platforms = (
        platform_codes if platform_codes is not None else platformCodes
    )
    prompt_ids = normalize_id_list(prompt_ids)
    if run_id is None and start_at is None and end_at is None:
        headers, rows = conversations_service.export_conversation_questions_rows(
            db,
            project_id,
            run_id=None,
            run_ids=None,
            platform_codes=resolved_platforms,
            start_at=None,
            end_at=None,
            keyword=keyword,
            prompt_ids=prompt_ids,
        )
    else:
        _project, scope, _data_scope = resolve_reader_scope(
            db,
            project_id=project_id,
            run_id=run_id,
            start_at=start_at,
            end_at=end_at,
            prompt_ids=prompt_ids,
            platform_codes=resolved_platforms,
            latest_snapshot=False,
        )
        scope_kwargs = _scope_query_kwargs(scope, start_at=start_at, end_at=end_at)
        headers, rows = conversations_service.export_conversation_questions_rows(
            db,
            project_id,
            run_id=scope_kwargs["run_id"],
            run_ids=scope_kwargs["run_ids"],
            platform_codes=resolved_platforms,
            start_at=scope_kwargs["start_at"],
            end_at=scope_kwargs["end_at"],
            keyword=keyword,
            prompt_ids=prompt_ids,
        )
    if format == "xlsx":
        return xlsx_file_response(
            filename=f"conversation-questions-{project_id}.xlsx",
            headers=headers,
            rows=rows,
            sheet_title="AI对话记录",
        )
    return csv_file_response(
        filename=f"conversation-questions-{project_id}.csv",
        headers=headers,
        rows=rows,
    )
