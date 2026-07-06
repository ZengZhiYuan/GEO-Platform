"""Prompt 词库 API。"""

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_monitoring.schemas import (
    PromptLibraryCreate,
    PromptLibraryOut,
    PromptLibraryUpdate,
)
from app.geo_monitoring.services import prompt_library as prompt_library_service

router = APIRouter()


@router.get("/prompt-library", summary="分页查询 Prompt 词库")
def list_prompt_library(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    industry: str | None = Query(None),
    enabled: bool | None = Query(None),
    keyword: str | None = Query(None, max_length=200),
    db: Session = Depends(get_db),
) -> dict:
    items, total = prompt_library_service.list_prompt_library(
        db,
        page=page,
        page_size=page_size,
        industry=industry,
        enabled=enabled,
        keyword=keyword,
    )
    data = [
        PromptLibraryOut.model_validate(item).model_dump(mode="json") for item in items
    ]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.get("/prompt-library/{entry_id}", summary="获取 Prompt 词库条目")
def get_prompt_library_entry(
    entry_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    entry = prompt_library_service.get_prompt_library_entry(db, entry_id)
    return success(PromptLibraryOut.model_validate(entry).model_dump(mode="json"))


@router.post("/prompt-library", summary="创建 Prompt 词库条目")
def create_prompt_library_entry(
    payload: PromptLibraryCreate,
    db: Session = Depends(get_db),
) -> dict:
    entry = prompt_library_service.create_prompt_library_entry(db, payload)
    return success(PromptLibraryOut.model_validate(entry).model_dump(mode="json"))


@router.put("/prompt-library/{entry_id}", summary="更新 Prompt 词库条目")
def update_prompt_library_entry(
    payload: PromptLibraryUpdate,
    entry_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    entry = prompt_library_service.update_prompt_library_entry(db, entry_id, payload)
    return success(PromptLibraryOut.model_validate(entry).model_dump(mode="json"))


@router.delete("/prompt-library/{entry_id}", summary="删除 Prompt 词库条目")
def delete_prompt_library_entry(
    entry_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    entry = prompt_library_service.delete_prompt_library_entry(db, entry_id)
    return success({"id": entry.id})
