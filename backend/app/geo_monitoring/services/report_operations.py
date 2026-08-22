"""二期报告运营台账服务：行动项 / 内容发布计划 / 返稿台账 CRUD。

租户与资源可见性：
- 所有读写先 ``ensure_project_tenant_access``；
- ``tracked_work_id``（监测域作品）与 ``optimization_issue_id`` / ``article_id``
  （经监测域投影表可见的生成域 ID）在写入时校验项目内可见；
- 软删除（``is_deleted``），已交付 PDF 不被台账编辑回写。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import (
    GeoReportGenerationProjection,
    GeoReportOperationalAction,
    GeoReportTemplateSubscription,
    TrackedWork,
)
from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
)
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_tenant_fields,
)


def _ensure_work_visible(db: Session, project_id: int, tracked_work_id: int | None) -> None:
    if tracked_work_id is None:
        return
    exists = db.execute(
        select(func.count())
        .select_from(TrackedWork)
        .where(
            TrackedWork.id == tracked_work_id,
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
        )
    ).scalar()
    if not exists:
        raise BusinessException(message="关联作品不存在或不可见", code=40430, status_code=404)


def _ensure_generation_source_visible(
    db: Session, project_id: int, source_type: str, source_id: int | None
) -> None:
    """经监测域投影校验生成域关联。

    - ``article``：``source_id`` 直接对应投影主键（GenerateArticle.id）；
    - ``optimization_analysis``：``source_id`` 为优化问题主键（OptimizationIssue.id），
      需在项目内任一分析投影快照的 ``issues[].issue_id`` 中匹配。
    """
    if source_id is None:
        return
    if source_type == PROJECTION_SOURCE_ARTICLE:
        exists = db.execute(
            select(func.count())
            .select_from(GeoReportGenerationProjection)
            .where(
                GeoReportGenerationProjection.project_id == project_id,
                GeoReportGenerationProjection.source_type == source_type,
                GeoReportGenerationProjection.source_id == source_id,
                GeoReportGenerationProjection.is_deleted.is_(False),
            )
        ).scalar()
        if not exists:
            raise BusinessException(
                message="关联资源不存在或不可见", code=40430, status_code=404
            )
        return
    # optimization_issue_id：遍历项目内分析投影快照的 issues[].issue_id
    rows = list(
        db.execute(
            select(GeoReportGenerationProjection).where(
                GeoReportGenerationProjection.project_id == project_id,
                GeoReportGenerationProjection.source_type
                == PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
                GeoReportGenerationProjection.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        for issue in (row.snapshot_json or {}).get("issues") or []:
            if int(issue.get("issue_id") or -1) == int(source_id):
                return
    raise BusinessException(message="关联资源不存在或不可见", code=40430, status_code=404)


# ---------- 运营行动项 ----------


def create_operational_action(
    db: Session, project_id: int, payload: Any
) -> GeoReportOperationalAction:
    ensure_project_tenant_access(db, project_id)
    _ensure_work_visible(db, project_id, payload.tracked_work_id)
    _ensure_generation_source_visible(
        db, project_id, PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
        payload.optimization_issue_id,
    )
    _ensure_generation_source_visible(db, project_id, PROJECTION_SOURCE_ARTICLE, payload.article_id)
    row = GeoReportOperationalAction(
        project_id=project_id,
        priority=payload.priority,
        action_type=payload.action_type,
        title=payload.title,
        description=payload.description,
        period_start=payload.period_start,
        period_end=payload.period_end,
        linked_source_domain=payload.linked_source_domain,
        optimization_issue_id=payload.optimization_issue_id,
        article_id=payload.article_id,
        tracked_work_id=payload.tracked_work_id,
        target_prompt_ids=payload.target_prompt_ids,
        target_platform_codes=payload.target_platform_codes,
        expected_metrics=payload.expected_metrics,
        owner=payload.owner,
        status=payload.status,
        completed_at=payload.completed_at,
        result_summary=payload.result_summary,
        actual_metric_snapshot=payload.actual_metric_snapshot,
    )
    stamp_tenant_fields(row)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _get_action(db: Session, project_id: int, action_id: int) -> GeoReportOperationalAction:
    row = db.get(GeoReportOperationalAction, action_id)
    if row is None or row.is_deleted or row.project_id != project_id:
        raise BusinessException(message="行动项不存在", code=40430, status_code=404)
    return row


def patch_operational_action(
    db: Session, project_id: int, action_id: int, payload: Any
) -> GeoReportOperationalAction:
    ensure_project_tenant_access(db, project_id)
    row = _get_action(db, project_id, action_id)
    if payload.tracked_work_id is not None:
        _ensure_work_visible(db, project_id, payload.tracked_work_id)
    if payload.optimization_issue_id is not None:
        _ensure_generation_source_visible(
            db, project_id, PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
            payload.optimization_issue_id,
        )
    if payload.article_id is not None:
        _ensure_generation_source_visible(
            db, project_id, PROJECTION_SOURCE_ARTICLE, payload.article_id
        )
    for field in (
        "priority", "action_type", "title", "description", "period_start", "period_end",
        "linked_source_domain", "optimization_issue_id", "article_id", "tracked_work_id",
        "target_prompt_ids", "target_platform_codes", "expected_metrics", "owner",
        "status", "completed_at", "result_summary", "actual_metric_snapshot",
    ):
        value = getattr(payload, field, None)
        if value is not None:
            setattr(row, field, value)
    db.commit()
    db.refresh(row)
    return row


def delete_operational_action(db: Session, project_id: int, action_id: int) -> None:
    ensure_project_tenant_access(db, project_id)
    row = _get_action(db, project_id, action_id)
    row.is_deleted = True
    db.commit()


def list_operational_actions(
    db: Session,
    project_id: int,
    *,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
) -> tuple[list[GeoReportOperationalAction], int]:
    ensure_project_tenant_access(db, project_id)
    conditions = [
        GeoReportOperationalAction.project_id == project_id,
        GeoReportOperationalAction.is_deleted.is_(False),
    ]
    if status:
        conditions.append(GeoReportOperationalAction.status == status)
    total = (
        db.execute(
            select(func.count())
            .select_from(GeoReportOperationalAction)
            .where(*conditions)
        ).scalar()
        or 0
    )
    items = list(
        db.execute(
            select(GeoReportOperationalAction)
            .where(*conditions)
            .order_by(GeoReportOperationalAction.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# ---------- 二期模板订阅 ----------


def get_template_subscription(
    db: Session,
    project_id: int,
    *,
    template_code: str,
    report_type: str,
) -> GeoReportTemplateSubscription | None:
    return db.execute(
        select(GeoReportTemplateSubscription).where(
            GeoReportTemplateSubscription.project_id == project_id,
            GeoReportTemplateSubscription.template_code == template_code,
            GeoReportTemplateSubscription.report_type == report_type,
            GeoReportTemplateSubscription.is_deleted.is_(False),
        )
    ).scalars().first()


def upsert_template_subscription(
    db: Session,
    project_id: int,
    *,
    template_code: str,
    report_type: str,
    enabled: bool,
    prompt_ids: list[int] | None = None,
    location_label: str | None = None,
    display_title: str | None = None,
    display_subtitle: str | None = None,
) -> GeoReportTemplateSubscription:
    """写入订阅：项目租户校验 + 模板组合校验（二期仅周/月/季）。

    停用订阅不删除历史 PDF；已交付报告不受订阅编辑回写。
    """
    from app.geo_monitoring.reports.template_registry import (
        COMPETITIVE_PERIODIC_V2,
        validate_template_for_report,
    )

    ensure_project_tenant_access(db, project_id)
    if template_code != COMPETITIVE_PERIODIC_V2:
        raise BusinessException(
            message=f"仅支持订阅模板 {COMPETITIVE_PERIODIC_V2}", code=40060
        )
    validate_template_for_report(template_code, report_type, "pdf")
    existing = get_template_subscription(
        db, project_id, template_code=template_code, report_type=report_type
    )
    if existing is None:
        row = GeoReportTemplateSubscription(
            project_id=project_id,
            template_code=template_code,
            report_type=report_type,
            enabled=enabled,
            prompt_ids=prompt_ids,
            location_label=location_label,
            display_title=display_title,
            display_subtitle=display_subtitle,
        )
        stamp_tenant_fields(row)
        db.add(row)
    else:
        row = existing
        row.enabled = enabled
        row.prompt_ids = prompt_ids
        row.location_label = location_label
        row.display_title = display_title
        row.display_subtitle = display_subtitle
    db.commit()
    db.refresh(row)
    return row

