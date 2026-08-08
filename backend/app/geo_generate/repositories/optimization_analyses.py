"""优化分析批次仓储。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_generate.models import OptimizationAnalysis


def _not_deleted():
    return OptimizationAnalysis.is_deleted.is_(False)


def get_by_id(
    db: Session,
    analysis_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    stmt = select(OptimizationAnalysis).where(
        OptimizationAnalysis.id == analysis_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(OptimizationAnalysis.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def create_analysis(db: Session, **fields) -> OptimizationAnalysis:
    row = OptimizationAnalysis(**fields)
    db.add(row)
    db.flush()
    return row


def update_analysis_fields(
    db: Session, analysis: OptimizationAnalysis, **fields
) -> OptimizationAnalysis:
    for key, value in fields.items():
        setattr(analysis, key, value)
    db.add(analysis)
    db.flush()
    return analysis


def get_latest_succeeded(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
) -> OptimizationAnalysis | None:
    stmt = (
        select(OptimizationAnalysis)
        .where(
            OptimizationAnalysis.project_id == project_id,
            OptimizationAnalysis.status == "succeeded",
            _not_deleted(),
        )
        .order_by(
            OptimizationAnalysis.period_end.desc(),
            OptimizationAnalysis.completed_at.desc(),
            OptimizationAnalysis.id.desc(),
        )
        .limit(1)
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationAnalysis.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_analyses(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[OptimizationAnalysis], int]:
    filters = [
        OptimizationAnalysis.project_id == project_id,
        _not_deleted(),
    ]
    if tenant_id is not None:
        filters.append(OptimizationAnalysis.tenant_id == tenant_id)
    if status is not None:
        filters.append(OptimizationAnalysis.status == status)

    total = db.execute(
        select(func.count()).select_from(OptimizationAnalysis).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(OptimizationAnalysis)
            .where(*filters)
            .order_by(
                OptimizationAnalysis.period_end.desc(),
                OptimizationAnalysis.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)
