"""品牌知识 API：整份 Markdown 读取与整体保存、AI 归纳同步执行。

- GET：首次访问幂等初始化固定模板，返回整份 md（一级 # 标题）。
- PUT：接收整份 md，解析回各知识项后逐项保存。
- POST ai-summaries：勾选 ready 素材，同步认领并执行到终态 success/failed。
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.api.deps import get_generate_llm_factory
from app.geo_generate.schemas.knowledge import KnowledgeMarkdownUpdate
from app.geo_generate.schemas.tasks import AiSummaryAccepted, AiSummaryCreate
from app.geo_generate.services import knowledge as knowledge_service
from app.geo_generate.services.async_boundary import run_async_from_sync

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
    summary="使用勾选素材同步执行 AI 归纳",
)
def create_ai_summary(
    project_id: int = Path(..., ge=1),
    payload: AiSummaryCreate = Body(...),
    db: Session = Depends(get_db),
    llm_factory=Depends(get_generate_llm_factory),
) -> dict:
    task = run_async_from_sync(
        lambda: knowledge_service.execute_ai_summary(
            db,
            project_id=project_id,
            material_ids=payload.material_ids,
            llm_factory=llm_factory,
        )
    )
    db.refresh(task)
    return success(
        AiSummaryAccepted(
            task_id=task.id,
            status=task.status,
            source_material_ids=list(task.source_material_ids),
            accepted=True,
        ).model_dump(mode="json")
    )
