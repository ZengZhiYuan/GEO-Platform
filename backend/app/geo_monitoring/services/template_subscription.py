"""二期模板订阅服务：competitive_periodic_v2 周/月/季报订阅读写。

项目租户可见性统一经 ``ensure_project_tenant_access`` 校验；
停用订阅不删除历史 PDF，已交付报告不受订阅编辑回写。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import GeoReportTemplateSubscription
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_tenant_fields,
)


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
