"""生成文章仓储。"""

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.articles.models import GenerateArticle


def _not_deleted():
    return GenerateArticle.is_deleted.is_(False)


def get_by_id(
    db: Session,
    article_id: int,
    *,
    project_id: int | None = None,
    tenant_id: int | None = None,
) -> GenerateArticle | None:
    stmt = select(GenerateArticle).where(
        GenerateArticle.id == article_id,
        _not_deleted(),
    )
    if project_id is not None:
        stmt = stmt.where(GenerateArticle.project_id == project_id)
    if tenant_id is not None:
        stmt = stmt.where(GenerateArticle.tenant_id == tenant_id)
    return db.execute(stmt).scalar_one_or_none()


def list_articles(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[GenerateArticle], int]:
    filters = [GenerateArticle.project_id == project_id, _not_deleted()]
    if tenant_id is not None:
        filters.append(GenerateArticle.tenant_id == tenant_id)
    if status is not None:
        filters.append(GenerateArticle.status == status)
    if keyword:
        filters.append(GenerateArticle.title.ilike(f"%{keyword}%"))

    total = db.execute(
        select(func.count()).select_from(GenerateArticle).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(GenerateArticle)
            .where(*filters)
            .order_by(GenerateArticle.updated_at.desc(), GenerateArticle.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def list_by_analysis(
    db: Session,
    *,
    project_id: int,
    optimization_analysis_id: int,
    tenant_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[GenerateArticle], int]:
    filters = [
        GenerateArticle.project_id == project_id,
        GenerateArticle.optimization_analysis_id == optimization_analysis_id,
        _not_deleted(),
    ]
    if tenant_id is not None:
        filters.append(GenerateArticle.tenant_id == tenant_id)
    total = db.execute(
        select(func.count()).select_from(GenerateArticle).where(*filters)
    ).scalar_one()
    rows = list(
        db.execute(
            select(GenerateArticle)
            .where(*filters)
            .order_by(GenerateArticle.updated_at.desc(), GenerateArticle.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return rows, int(total)


def create_article(db: Session, **fields) -> GenerateArticle:
    row = GenerateArticle(**fields)
    db.add(row)
    db.flush()
    return row


def create_articles(db: Session, rows: list[dict]) -> list[GenerateArticle]:
    created = [GenerateArticle(**fields) for fields in rows]
    db.add_all(created)
    db.flush()
    return created


def update_article_fields(
    db: Session, article: GenerateArticle, **fields
) -> GenerateArticle:
    for key, value in fields.items():
        setattr(article, key, value)
    db.add(article)
    db.flush()
    return article


def soft_delete_article(db: Session, article: GenerateArticle) -> GenerateArticle:
    article.is_deleted = True
    article.deleted_at = now_store()
    db.add(article)
    db.flush()
    return article


def claim_pending_article(
    db: Session,
    article_id: int,
    *,
    started_at: datetime,
) -> GenerateArticle | None:
    """条件认领 pending → generating；影响 0 行返回 None。"""
    result = db.execute(
        update(GenerateArticle)
        .where(
            GenerateArticle.id == article_id,
            GenerateArticle.status == "pending",
            _not_deleted(),
        )
        .values(
            status="generating",
            error_summary=None,
            generation_started_at=started_at,
            generation_completed_at=None,
        )
    )
    if int(result.rowcount or 0) == 0:
        return None
    db.flush()
    return get_by_id(db, article_id)


def fail_pending_article(
    db: Session,
    article_id: int,
    *,
    error_summary: dict,
    completed_at: datetime,
) -> bool:
    """投递失败条件收尾：仅 pending → failed；影响 0 行返回 False。"""
    result = db.execute(
        update(GenerateArticle)
        .where(
            GenerateArticle.id == article_id,
            GenerateArticle.status == "pending",
            _not_deleted(),
        )
        .values(
            status="failed",
            error_summary=error_summary,
            generation_completed_at=completed_at,
        )
    )
    if int(result.rowcount or 0) == 0:
        return False
    db.flush()
    return True


def complete_generating_article(
    db: Session,
    article_id: int,
    *,
    title: str,
    content_markdown: str,
    completed_at: datetime,
) -> bool:
    """条件完成：仅 generating → completed；影响 0 行返回 False。"""
    result = db.execute(
        update(GenerateArticle)
        .where(
            GenerateArticle.id == article_id,
            GenerateArticle.status == "generating",
            _not_deleted(),
        )
        .values(
            status="completed",
            title=title,
            content_markdown=content_markdown,
            error_summary=None,
            generation_completed_at=completed_at,
        )
    )
    if int(result.rowcount or 0) == 0:
        return False
    db.flush()
    return True


def fail_generating_article(
    db: Session,
    article_id: int,
    *,
    error_summary: dict,
    completed_at: datetime,
) -> bool:
    """条件失败：仅 generating → failed；影响 0 行返回 False。"""
    result = db.execute(
        update(GenerateArticle)
        .where(
            GenerateArticle.id == article_id,
            GenerateArticle.status == "generating",
            _not_deleted(),
        )
        .values(
            status="failed",
            error_summary=error_summary,
            generation_completed_at=completed_at,
        )
    )
    if int(result.rowcount or 0) == 0:
        return False
    db.flush()
    return True
