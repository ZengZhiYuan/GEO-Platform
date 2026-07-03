"""Prompt 词库服务。"""

from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import PromptLibrary
from app.geo_monitoring.repositories import prompt_library as prompt_library_repo
from app.geo_monitoring.schemas import PromptLibraryCreate, PromptLibraryUpdate


def _commit_unique(db: Session, *, code: int, message: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException(message=message, code=code) from exc


def render_template_value(value: str | None, *, brand_name: str) -> str | None:
    if value is None:
        return None
    rendered = value.replace("{brand_name}", brand_name.strip())
    return rendered.strip()


def list_prompt_library(
    db: Session,
    *,
    page: int,
    page_size: int,
    industry: str | None = None,
    enabled: bool | None = None,
    keyword: str | None = None,
) -> tuple[list[PromptLibrary], int]:
    return prompt_library_repo.list_entries(
        db,
        page=page,
        page_size=page_size,
        industry=industry,
        enabled=enabled,
        keyword=keyword,
    )


def get_prompt_library_entry(db: Session, entry_id: int) -> PromptLibrary:
    entry = prompt_library_repo.get_by_id(db, entry_id)
    if entry is None:
        raise BusinessException(message="Prompt 词库条目不存在", code=40400)
    return entry


def get_library_entry_by_code(db: Session, prompt_code: str) -> PromptLibrary | None:
    return prompt_library_repo.get_by_code(db, prompt_code)


def create_prompt_library_entry(
    db: Session, payload: PromptLibraryCreate
) -> PromptLibrary:
    if prompt_library_repo.find_by_code(db, payload.prompt_code) is not None:
        raise BusinessException(message="Prompt 词库模板编码不能重复", code=40057)
    entry = PromptLibrary(**payload.model_dump())
    prompt_library_repo.add(db, entry)
    _commit_unique(db, code=40057, message="Prompt 词库模板编码不能重复")
    db.refresh(entry)
    return entry


def update_prompt_library_entry(
    db: Session, entry_id: int, payload: PromptLibraryUpdate
) -> PromptLibrary:
    entry = get_prompt_library_entry(db, entry_id)
    data = payload.model_dump(exclude_unset=True)
    if "prompt_code" in data and data["prompt_code"] != entry.prompt_code:
        if (
            prompt_library_repo.find_by_code(
                db, data["prompt_code"], exclude_id=entry.id
            )
            is not None
        ):
            raise BusinessException(message="Prompt 词库模板编码不能重复", code=40057)
    for field, value in data.items():
        setattr(entry, field, value)
    _commit_unique(db, code=40057, message="Prompt 词库模板编码不能重复")
    db.refresh(entry)
    return entry


def delete_prompt_library_entry(db: Session, entry_id: int) -> PromptLibrary:
    entry = get_prompt_library_entry(db, entry_id)
    entry.is_deleted = True
    entry.deleted_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(entry)
    return entry
