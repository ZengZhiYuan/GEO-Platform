"""二期报告运营台账 API：行动项 / 内容发布计划 / 返稿台账。

统一响应 envelope 与分页约定；项目租户不可见保持隐藏语义；
删除走软删除，已交付 PDF 不被台账编辑回写。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.core.timezone import format_utc_datetime
from app.geo_monitoring.report_operations_schemas import (
    OperationalActionCreate,
    OperationalActionPatch,
)
from app.geo_monitoring.services import report_operations as ops
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access
from fastapi import Depends

router = APIRouter()


def _action_payload(row) -> dict:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "priority": row.priority,
        "action_type": row.action_type,
        "title": row.title,
        "description": row.description,
        "period_start": format_utc_datetime(row.period_start) if row.period_start else None,
        "period_end": format_utc_datetime(row.period_end) if row.period_end else None,
        "linked_source_domain": row.linked_source_domain,
        "optimization_issue_id": row.optimization_issue_id,
        "article_id": row.article_id,
        "tracked_work_id": row.tracked_work_id,
        "target_prompt_ids": row.target_prompt_ids,
        "target_platform_codes": row.target_platform_codes,
        "expected_metrics": row.expected_metrics,
        "owner": row.owner,
        "status": row.status,
        "completed_at": format_utc_datetime(row.completed_at) if row.completed_at else None,
        "result_summary": row.result_summary,
        "actual_metric_snapshot": row.actual_metric_snapshot,
        "created_at": format_utc_datetime(row.created_at),
        "updated_at": format_utc_datetime(row.updated_at),
    }





class _DeleteResponse(BaseModel):
    id: int
    is_deleted: bool = True


# ---------- 运营行动项 ----------


@router.get("/projects/{project_id}/report-actions", summary="分页查询运营行动项")
def list_actions(
    project_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    items, total = ops.list_operational_actions(
        db, project_id, page=page, page_size=page_size, status=status
    )
    return paginate([_action_payload(i) for i in items], total=total, page=page, page_size=page_size)


@router.post("/projects/{project_id}/report-actions", summary="创建运营行动项")
def create_action(
    payload: OperationalActionCreate,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = ops.create_operational_action(db, project_id, payload)
    return success(_action_payload(row))


@router.patch("/projects/{project_id}/report-actions/{action_id}", summary="更新运营行动项")
def patch_action(
    payload: OperationalActionPatch,
    project_id: int = Path(..., ge=1),
    action_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = ops.patch_operational_action(db, project_id, action_id, payload)
    return success(_action_payload(row))


@router.delete("/projects/{project_id}/report-actions/{action_id}", summary="软删除运营行动项")
def delete_action(
    project_id: int = Path(..., ge=1),
    action_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    ops.delete_operational_action(db, project_id, action_id)
    return success(_DeleteResponse(id=action_id).model_dump())


# ---------- 二期模板订阅 ----------


class TemplateSubscriptionPut(BaseModel):
    enabled: bool = False
    prompt_ids: list[int] | None = None
    location_label: str | None = None
    display_title: str | None = None
    display_subtitle: str | None = None


_TEMPLATE_CODE_PATH = "competitive_periodic_v2"


def _subscription_payload(row, *, project_id: int, report_type: str) -> dict:
    return {
        "project_id": project_id,
        "template_code": _TEMPLATE_CODE_PATH,
        "report_type": report_type,
        "enabled": row.enabled if row is not None else False,
        "prompt_ids": row.prompt_ids if row is not None else None,
        "location_label": row.location_label if row is not None else None,
        "display_title": row.display_title if row is not None else None,
        "display_subtitle": row.display_subtitle if row is not None else None,
    }


@router.get(
    "/projects/{project_id}/report-template-subscriptions/competitive_periodic_v2",
    summary="查询二期模板订阅（weekly/monthly/quarterly）",
)
def get_subscription(
    project_id: int = Path(..., ge=1),
    report_type: str = Query("weekly", pattern="^(weekly|monthly|quarterly)$"),
    db: Session = Depends(get_db),
) -> dict:
    ensure_project_tenant_access(db, project_id)
    row = ops.get_template_subscription(
        db, project_id, template_code=_TEMPLATE_CODE_PATH, report_type=report_type
    )
    return success(
        _subscription_payload(row, project_id=project_id, report_type=report_type)
    )


@router.put(
    "/projects/{project_id}/report-template-subscriptions/competitive_periodic_v2",
    summary="写入二期模板订阅（显式启用/停用）",
)
def put_subscription(
    payload: TemplateSubscriptionPut,
    project_id: int = Path(..., ge=1),
    report_type: str = Query("weekly", pattern="^(weekly|monthly|quarterly)$"),
    db: Session = Depends(get_db),
) -> dict:
    row = ops.upsert_template_subscription(
        db,
        project_id,
        template_code=_TEMPLATE_CODE_PATH,
        report_type=report_type,
        enabled=payload.enabled,
        prompt_ids=payload.prompt_ids,
        location_label=payload.location_label,
        display_title=payload.display_title,
        display_subtitle=payload.display_subtitle,
    )
    return success(
        _subscription_payload(row, project_id=project_id, report_type=report_type)
    )
