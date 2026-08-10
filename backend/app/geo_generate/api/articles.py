"""生成文章工作台文章查询与编辑 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.schemas.articles import (
    ArticleContentUpdate,
    ArticleDeleted,
    ArticleListItem,
    ArticleStatus,
)
from app.geo_generate.services import articles as article_service

router = APIRouter()


@router.get(
    "/projects/{project_id}/articles",
    summary="文章分页列表",
)
def list_articles(
    project_id: int = Path(..., ge=1),
    keyword: str | None = Query(None),
    status: ArticleStatus | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = article_service.list_articles(
        db,
        project_id=project_id,
        status=status.value if status else None,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    items = [
        ArticleListItem.model_validate(row).model_dump(mode="json") for row in rows
    ]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.get(
    "/projects/{project_id}/articles/{article_id}",
    summary="文章详情",
)
def get_article(
    project_id: int = Path(..., ge=1),
    article_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = article_service.get_article_detail(
        db,
        project_id=project_id,
        article_id=article_id,
    )
    return success(
        article_service.build_article_detail(db, row).model_dump(mode="json")
    )


@router.put(
    "/projects/{project_id}/articles/{article_id}",
    summary="保存文章内容",
)
def update_article(
    body: ArticleContentUpdate,
    project_id: int = Path(..., ge=1),
    article_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = article_service.update_article_content(
        db,
        project_id=project_id,
        article_id=article_id,
        title=body.title,
        content_markdown=body.content_markdown,
    )
    return success(
        article_service.build_article_detail(db, row).model_dump(mode="json")
    )


@router.delete(
    "/projects/{project_id}/articles/{article_id}",
    summary="删除文章（软删，任意状态）",
)
def delete_article(
    project_id: int = Path(..., ge=1),
    article_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    row = article_service.delete_article(
        db, project_id=project_id, article_id=article_id
    )
    return success(ArticleDeleted(article_id=row.id, deleted=True).model_dump(mode="json"))
