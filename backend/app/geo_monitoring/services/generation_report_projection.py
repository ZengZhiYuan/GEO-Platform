"""GEO 生成域 → 监测域报告只读投影的写入与读取服务。

依赖边界：本模块只读监测域实体（``GeoReportGenerationProjection``），
生成域通过本服务写入脱敏快照；``geo_monitoring`` 不得反向导入 ``geo_generate``。

写入约束：
- 幂等：以 (project_id, source_type, source_id) 唯一键 upsert；
- 短事务：由生成域发布器在生成业务成功落库后独立提交；
- 快照字段：仅报告所需、已脱敏字段，见模型注释。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import GeoReportGenerationProjection

# 投影来源类型（与模型 CheckConstraint 一致）
PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS = "optimization_analysis"
PROJECTION_SOURCE_ARTICLE = "article"


def upsert_generation_report_projection(
    db: Session,
    *,
    project_id: int,
    source_type: str,
    source_id: int,
    source_status: str,
    effective_at: datetime | None,
    snapshot: dict[str, Any] | None,
) -> GeoReportGenerationProjection:
    """幂等写入投影：已存在则更新快照与状态，否则新建。"""
    existing = db.execute(
        select(GeoReportGenerationProjection).where(
            GeoReportGenerationProjection.project_id == project_id,
            GeoReportGenerationProjection.source_type == source_type,
            GeoReportGenerationProjection.source_id == source_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        row = GeoReportGenerationProjection(
            project_id=project_id,
            source_type=source_type,
            source_id=source_id,
            source_status=source_status,
            effective_at=effective_at,
            snapshot_json=snapshot,
        )
        db.add(row)
        db.flush()
        return row
    existing.source_status = source_status
    existing.effective_at = effective_at
    existing.snapshot_json = snapshot
    db.flush()
    return existing


def list_generation_report_projections(
    db: Session,
    project_id: int,
    *,
    source_types: tuple[str, ...] | None = None,
) -> list[GeoReportGenerationProjection]:
    """按项目读取投影（供二期报告 context 使用，只读）。"""
    conditions = [
        GeoReportGenerationProjection.project_id == project_id,
        GeoReportGenerationProjection.is_deleted.is_(False),
    ]
    if source_types:
        conditions.append(
            GeoReportGenerationProjection.source_type.in_(source_types)
        )
    rows = list(
        db.execute(
            select(GeoReportGenerationProjection)
            .where(*conditions)
            .order_by(GeoReportGenerationProjection.effective_at.desc())
        )
        .scalars()
        .all()
    )
    return rows
