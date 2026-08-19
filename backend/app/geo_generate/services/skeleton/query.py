"""多维度骨架分析查询服务，统一项目/租户归属和有效结果状态。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonArticleGuide, SkeletonTask
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access

ANALYSIS_DIMENSIONS = (
    "source_type",
    "cross_source_type",
    "source_champion",
    "global_champion",
)
_RESULT_STATUSES = ("pending", "running", "failed", "skipped", "succeeded")


def _run(db: Session, project_id: int, run_id: int) -> SkeletonAnalysisRun:
    ensure_project_tenant_access(db, project_id)
    run = db.execute(
        select(SkeletonAnalysisRun).where(
            SkeletonAnalysisRun.id == run_id,
            SkeletonAnalysisRun.project_id == project_id,
            SkeletonAnalysisRun.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if run is None:
        raise BusinessException(message="骨架分析运行不存在", code=40400)
    return run


def _effective_status(task: SkeletonTask, guide: SkeletonArticleGuide | None) -> str:
    if task.status in {"pending", "running", "failed"}:
        return str(task.status)
    if guide is None:
        return "failed"
    return "succeeded" if guide.status == "succeeded" else "skipped"


def _effective_status_expression():
    return case(
        (
            SkeletonTask.status.in_(("pending", "running", "failed")),
            SkeletonTask.status,
        ),
        (
            (SkeletonArticleGuide.id.is_(None))
            | (SkeletonArticleGuide.is_deleted.is_(True)),
            "failed",
        ),
        (SkeletonArticleGuide.status == "succeeded", "succeeded"),
        else_="skipped",
    )


def _result_error_summary(
    task: SkeletonTask, guide: SkeletonArticleGuide | None
) -> dict[str, Any] | None:
    if task.status == "succeeded" and guide is None:
        return {"message": "guide_missing", "stage": "integrity"}
    return task.error_summary


def list_runs(db: Session, *, project_id: int, status: str | None, page: int, page_size: int):
    ensure_project_tenant_access(db, project_id)
    stmt = select(SkeletonAnalysisRun).where(
        SkeletonAnalysisRun.project_id == project_id,
        SkeletonAnalysisRun.is_deleted.is_(False),
    )
    if status:
        stmt = stmt.where(SkeletonAnalysisRun.status == status)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    runs = list(
        db.execute(
            stmt.order_by(SkeletonAnalysisRun.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).scalars()
    )
    counts_by_run = _dimension_counts_by_run(db, [int(run.id) for run in runs])
    items = [
        _run_summary(run, dimension_counts=counts_by_run.get(int(run.id), {}))
        for run in runs
    ]
    return items, total


def _dimension_counts_by_run(
    db: Session, run_ids: list[int]
) -> dict[int, dict[str, int]]:
    if not run_ids:
        return {}
    rows = db.execute(
        select(
            SkeletonTask.run_id,
            SkeletonTask.analysis_dimension,
            func.count(),
        )
        .where(
            SkeletonTask.run_id.in_(run_ids),
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
        )
        .group_by(SkeletonTask.run_id, SkeletonTask.analysis_dimension)
    ).all()
    result: dict[int, dict[str, int]] = {
        run_id: {dimension: 0 for dimension in ANALYSIS_DIMENSIONS}
        for run_id in run_ids
    }
    for run_id, dimension, count in rows:
        if dimension:
            result[int(run_id)][str(dimension)] = int(count)
    return result


def _run_summary(
    run: SkeletonAnalysisRun, *, dimension_counts: dict[str, int]
) -> dict[str, Any]:
    return {
        "id": int(run.id),
        "project_id": int(run.project_id),
        "status": str(run.status),
        "window_start": run.window_start,
        "window_end": run.window_end,
        "source_count": int(run.source_count),
        "url_total": int(run.url_total),
        "url_classified": int(run.url_classified),
        "url_classification_failed": int(run.url_classification_failed),
        "combo_total": int(run.combo_total),
        "combo_succeeded": int(run.combo_succeeded),
        "combo_skipped": int(run.combo_skipped),
        "combo_failed": int(run.combo_failed),
        "dimension_counts": dict(dimension_counts),
    }


def get_run_detail(db: Session, *, project_id: int, run_id: int) -> dict[str, Any]:
    run = _run(db, project_id, run_id)
    counts = _dimension_counts_by_run(db, [int(run.id)]).get(int(run.id), {})
    payload = _run_summary(run, dimension_counts=counts)
    rows = db.execute(
        select(SkeletonTask, SkeletonArticleGuide)
        .outerjoin(
            SkeletonArticleGuide,
            (SkeletonArticleGuide.skeleton_task_id == SkeletonTask.id)
            & SkeletonArticleGuide.is_deleted.is_(False),
        )
        .where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
        )
    ).all()
    aggregates: dict[str, dict[str, int]] = {
        dimension: {status: 0 for status in _RESULT_STATUSES}
        for dimension in ANALYSIS_DIMENSIONS
    }
    for task, guide in rows:
        key = str(task.analysis_dimension)
        item = aggregates.setdefault(
            key, {status: 0 for status in _RESULT_STATUSES}
        )
        item[_effective_status(task, guide)] += 1
    payload["dimension_status"] = aggregates
    payload["params"] = dict(run.params or {})
    payload["error_summary"] = run.error_summary
    return payload


def list_results(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    analysis_dimension: str | None,
    status: str | None,
    normalized_domain: str | None,
    article_type_code: str | None,
    page: int,
    page_size: int,
):
    run = _run(db, project_id, run_id)
    stmt = (
        select(SkeletonTask, SkeletonArticleGuide)
        .outerjoin(
            SkeletonArticleGuide,
            (SkeletonArticleGuide.skeleton_task_id == SkeletonTask.id)
            & SkeletonArticleGuide.is_deleted.is_(False),
        )
        .where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
        )
    )
    if analysis_dimension:
        stmt = stmt.where(SkeletonTask.analysis_dimension == analysis_dimension)
    if normalized_domain is not None:
        stmt = stmt.where(SkeletonTask.normalized_domain == normalized_domain)
    if article_type_code is not None:
        stmt = stmt.where(SkeletonTask.article_type_code == article_type_code)
    if status:
        stmt = stmt.where(_effective_status_expression() == status)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    rows = list(
        db.execute(
            stmt.order_by(SkeletonTask.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return [_result_summary(task, guide) for task, guide in rows], total


def _result_summary(task: SkeletonTask, guide: SkeletonArticleGuide | None) -> dict[str, Any]:
    selection = dict(guide.selection_summary or {}) if guide else dict((task.input_snapshot or {}).get("selection") or {})
    return {
        "task_id": int(task.id),
        "analysis_dimension": task.analysis_dimension,
        "status": _effective_status(task, guide),
        "normalized_domain": task.normalized_domain,
        "article_type_code": task.article_type_code,
        "article_type_name": task.article_type_name,
        "sample_count": int(guide.url_count or 0) if guide else len((task.input_snapshot or {}).get("urls") or []),
        "citation_count": int(guide.citation_count or 0) if guide else sum(int(item.get("citation_count") or 0) for item in (task.input_snapshot or {}).get("urls") or []),
        "original_champion": selection.get("original_champion"),
        "selected_article": selection.get("selected_article"),
        "fallback_used": selection.get("selection_reason") == "near_top_fallback",
        "has_guide_json": bool(guide and guide.guide_json),
        "has_guide_markdown": bool(guide and guide.guide_markdown),
    }


def _candidate_audit(task: SkeletonTask, guide: SkeletonArticleGuide | None) -> list[dict[str, Any]]:
    snapshot = dict(task.input_snapshot or {})
    candidates = list(snapshot.get("candidates") or snapshot.get("urls") or [])
    selection = dict(snapshot.get("selection") or {})
    if guide and guide.selection_summary:
        selection.update(dict(guide.selection_summary))
    attempts = {
        str(item.get("url")): dict(item)
        for item in selection.get("attempts") or []
        if item.get("url")
    }
    eligible = {
        str(item.get("normalized_url") or item.get("url"))
        for item in snapshot.get("urls") or []
    }
    rejection_reasons = dict(selection.get("rejection_reasons") or {})
    result: list[dict[str, Any]] = []
    for raw in candidates:
        item = dict(raw)
        url = str(item.get("url") or "")
        normalized_url = str(item.get("normalized_url") or url)
        attempt = attempts.get(url)
        item["eligible_for_fetch"] = normalized_url in eligible
        item["selection_reason"] = rejection_reasons.get(
            normalized_url,
            "selected" if normalized_url in eligible else "not_selected",
        )
        if attempt is None:
            item.update(
                fetch_status="not_attempted", fetch_method=None, fetch_error=None
            )
        else:
            item.update(
                fetch_status="succeeded" if attempt.get("ok") else "skipped",
                fetch_method=attempt.get("method"),
                fetch_error=attempt.get("error"),
            )
        result.append(item)
    return result


def get_result_detail(db: Session, *, project_id: int, run_id: int, task_id: int) -> dict[str, Any]:
    run = _run(db, project_id, run_id)
    row = db.execute(
        select(SkeletonTask, SkeletonArticleGuide)
        .outerjoin(
            SkeletonArticleGuide,
            (SkeletonArticleGuide.skeleton_task_id == SkeletonTask.id)
            & SkeletonArticleGuide.is_deleted.is_(False),
        )
        .where(
            SkeletonTask.id == task_id,
            SkeletonTask.run_id == run.id,
            SkeletonTask.kind == "combo",
            SkeletonTask.is_deleted.is_(False),
        )
    ).first()
    if row is None:
        raise BusinessException(message="骨架分析结果不存在", code=40400)
    task, guide = row
    return {
        "task_id": int(task.id),
        "run_id": int(run.id),
        "analysis_dimension": task.analysis_dimension,
        "status": _effective_status(task, guide),
        "normalized_domain": task.normalized_domain,
        "site_name": task.site_name,
        "article_type_code": task.article_type_code,
        "article_type_name": task.article_type_name,
        "input_snapshot": dict(task.input_snapshot or {}),
        "error_summary": _result_error_summary(task, guide),
        "selection_summary": guide.selection_summary if guide else (task.input_snapshot or {}).get("selection"),
        "fetch_total": guide.fetch_total if guide else None,
        "fetch_succeeded": guide.fetch_succeeded if guide else None,
        "fetch_method_counts": guide.fetch_method_counts if guide else None,
        "candidates": _candidate_audit(task, guide),
        "started_at": task.started_at,
        "completed_at": task.completed_at,
        "llm_input_url_ids": guide.llm_input_url_ids if guide else None,
        "guide_json": guide.guide_json if guide else None,
        "guide_markdown": guide.guide_markdown if guide else None,
        "model_name": guide.model_name if guide else None,
        "prompt_version": guide.prompt_version if guide else None,
    }


__all__ = ["get_result_detail", "get_run_detail", "list_results", "list_runs"]
