"""Prompt 词库仓储。"""

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import PromptLibrary


def get_by_id(db: Session, entry_id: int) -> PromptLibrary | None:
    return db.execute(
        select(PromptLibrary).where(
            PromptLibrary.id == entry_id,
            PromptLibrary.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def find_by_code(
    db: Session, prompt_code: str, *, exclude_id: int | None = None
) -> PromptLibrary | None:
    conditions = [
        PromptLibrary.prompt_code == prompt_code,
        PromptLibrary.is_deleted.is_(False),
    ]
    if exclude_id is not None:
        conditions.append(PromptLibrary.id != exclude_id)
    return db.execute(select(PromptLibrary).where(*conditions)).scalar_one_or_none()


def list_entries(
    db: Session,
    *,
    page: int,
    page_size: int,
    industry: str | None = None,
    enabled: bool | None = None,
    keyword: str | None = None,
) -> tuple[list[PromptLibrary], int]:
    conditions = [PromptLibrary.is_deleted.is_(False)]
    if enabled is not None:
        conditions.append(PromptLibrary.enabled.is_(enabled))
    if industry:
        conditions.append(PromptLibrary.industry == industry.strip())
    if keyword:
        pattern = f"%{keyword.strip()}%"
        conditions.append(
            or_(
                PromptLibrary.prompt_code.ilike(pattern),
                PromptLibrary.prompt_text.ilike(pattern),
                PromptLibrary.scene_tag.ilike(pattern),
                PromptLibrary.default_core_keyword.ilike(pattern),
            )
        )
    total = db.execute(
        select(func.count()).select_from(PromptLibrary).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(PromptLibrary)
            .where(*conditions)
            .order_by(PromptLibrary.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


def get_by_code(db: Session, prompt_code: str) -> PromptLibrary | None:
    return db.execute(
        select(PromptLibrary).where(
            PromptLibrary.prompt_code == prompt_code,
            PromptLibrary.is_deleted.is_(False),
            PromptLibrary.enabled.is_(True),
        )
    ).scalar_one_or_none()


def add(db: Session, entry: PromptLibrary) -> None:
    db.add(entry)
