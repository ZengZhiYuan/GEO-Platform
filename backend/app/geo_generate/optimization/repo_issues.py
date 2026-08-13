"""优化问题快照仓储。"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_generate.optimization.models import OptimizationIssue


def _not_deleted():
    return OptimizationIssue.is_deleted.is_(False)


def get_by_id(
    db: Session,
    issue_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> OptimizationIssue | None:
    stmt = select(OptimizationIssue).where(
        OptimizationIssue.id == issue_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(OptimizationIssue.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(OptimizationIssue.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_by_ids(
    db: Session,
    *,
    project_id: int,
    issue_ids: list[int],
    tenant_id: int | None = None,
) -> list[OptimizationIssue]:
    if not issue_ids:
        return []
    stmt = select(OptimizationIssue).where(
        OptimizationIssue.project_id == project_id,
        OptimizationIssue.id.in_(issue_ids),
        _not_deleted(),
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationIssue.tenant_id == tenant_id)
    return list(db.execute(stmt).scalars().all())


def list_by_analysis(
    db: Session,
    *,
    project_id: int,
    analysis_id: int,
    tenant_id: int | None = None,
) -> list[OptimizationIssue]:
    stmt = (
        select(OptimizationIssue)
        .where(
            OptimizationIssue.project_id == project_id,
            OptimizationIssue.analysis_id == analysis_id,
            _not_deleted(),
        )
        .order_by(OptimizationIssue.id.asc())
    )
    if tenant_id is not None:
        stmt = stmt.where(OptimizationIssue.tenant_id == tenant_id)
    return list(db.execute(stmt).scalars().all())


def create_issue(db: Session, **fields) -> OptimizationIssue:
    row = OptimizationIssue(**fields)
    db.add(row)
    db.flush()
    return row


def create_issues(db: Session, rows: list[dict]) -> list[OptimizationIssue]:
    created = [OptimizationIssue(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created


def delete_issue_by_analysis_prompt(
    db: Session, *, analysis_id: int, prompt_id: int
) -> bool:
    """硬删除指定批次下某 prompt 的 issue（用于 D9 竞态错模补偿）。"""
    stmt = select(OptimizationIssue).where(
        OptimizationIssue.analysis_id == analysis_id,
        OptimizationIssue.prompt_id == prompt_id,
        _not_deleted(),
    )
    row = db.execute(stmt).scalar_one_or_none()
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True
