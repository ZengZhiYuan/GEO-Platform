"""二期模板订阅 API：competitive_periodic_v2 周/月/季报订阅管理。

统一响应 envelope；项目租户不可见保持隐藏语义；
停用订阅不删除历史 PDF，已交付报告不受订阅编辑回写。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_monitoring.services.template_subscription import (
    get_template_subscription,
    upsert_template_subscription,
)
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access

router = APIRouter()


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
    row = get_template_subscription(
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
    row = upsert_template_subscription(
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
