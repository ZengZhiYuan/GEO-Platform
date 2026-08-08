"""生成文章工作台创作闭环：发布配置候选与批量生成骨架 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import success
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleCreateRequest,
)
from app.geo_generate.services import articles as article_service

router = APIRouter()


@router.post(
    "/projects/{project_id}/article-config-candidates",
    summary="获取发布配置候选（骨架，未接入返回 50342）",
)
def get_article_config_candidates(
    body: ArticleConfigCandidatesRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = article_service.get_publication_config_candidates(
        db, project_id=project_id, payload=body
    )
    return success(result.model_dump(mode="json"))


@router.post(
    "/projects/{project_id}/generate-articles",
    summary="批量生成文章（骨架，未接入返回 50343）",
)
def create_generated_articles(
    body: ArticleCreateRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = article_service.create_generated_articles(
        db, project_id=project_id, payload=body
    )
    return success(result.model_dump(mode="json"))
