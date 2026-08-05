"""品牌知识 API：整份 Markdown 读取与整体保存。

- GET：首次访问幂等初始化固定模板，返回整份 md。
- PUT：接收整份 md，解析回各知识项后逐项保存。
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.knowledge import KnowledgeMarkdownUpdate
from app.geo_generate.services import knowledge as knowledge_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/brand-kb/knowledge-items",
    summary="查询品牌知识（整份 Markdown）",
)
def get_knowledge_items(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    md = knowledge_service.get_knowledge_markdown(db, project_id=project_id)
    db.commit()
    return success(md)


@router.put(
    "/projects/{project_id}/brand-kb/knowledge-items",
    summary="整体保存品牌知识（整份 Markdown）",
)
def put_knowledge_items(
    project_id: int = Path(..., ge=1),
    payload: KnowledgeMarkdownUpdate = Body(...),
    db: Session = Depends(get_db),
) -> dict:
    result = knowledge_service.save_knowledge_markdown(
        db, project_id=project_id, content=payload.content
    )
    db.commit()
    return success(result)
