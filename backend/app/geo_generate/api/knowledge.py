"""品牌知识 API：整份 Markdown 读取与整体保存、AI 归纳受理。

- GET：首次访问幂等初始化固定模板，返回整份 md。
- PUT：接收整份 md，解析回各知识项后逐项保存。
- POST ai-summaries：勾选 ready 素材创建 pending 归纳任务（本期不执行 AI）。
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.knowledge import KnowledgeMarkdownUpdate
from app.geo_generate.schemas.tasks import AiSummaryAccepted, AiSummaryCreate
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


@router.post(
    "/projects/{project_id}/brand-kb/ai-summaries",
    summary="使用勾选素材创建 AI 归纳任务",
)
def create_ai_summary(
    project_id: int = Path(..., ge=1),
    payload: AiSummaryCreate = Body(...),
    db: Session = Depends(get_db),
) -> dict:
    task = knowledge_service.create_ai_summary_task(
        db, project_id=project_id, material_ids=payload.material_ids
    )
    db.commit()
    db.refresh(task)
    return success(
        AiSummaryAccepted(
            task_id=task.id,
            status=task.status,
            source_material_ids=list(task.source_material_ids),
            accepted=True,
        ).model_dump(mode="json")
    )
