"""竞品信息 API。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_generate.api.deps import (
    get_generate_llm_factory,
    get_knowledge_base_client,
    get_oss_deleter,
)
from app.geo_generate.schemas.competitors import (
    CompetitorAliasGenerateRequest,
    CompetitorCreate,
    CompetitorDeleted,
    CompetitorDetail,
    CompetitorItem,
    CompetitorUpdate,
)
from app.geo_generate.services import competitors as competitor_service
from app.geo_generate.services.async_boundary import run_async_from_sync

router = APIRouter()


def _mutation_to_detail(db: Session, result) -> dict:
    # 写响应与列表/详情一致：回填该品牌最新任务状态（无任务时为 None）
    status_by_brand = competitor_service.latest_task_statuses(
        db, project_id=result.brand.project_id, brand_ids=[result.brand.id]
    )
    item = CompetitorDetail(
        brand_id=result.brand.id,
        competitor_kb_id=result.competitor.id,
        brand_name=result.brand.brand_name,
        aliases=competitor_service.parse_aliases(result.competitor.aliases),
        description=result.competitor.description,
        url=result.competitor.url,
        content_hash=result.competitor.content_hash,
        vector_task_status=status_by_brand.get(result.brand.id),
        created_at=result.competitor.created_at,
        updated_at=result.competitor.updated_at,
    )
    return item.model_dump(mode="json")


@router.get(
    "/projects/{project_id}/competitors",
    summary="竞品分页列表",
)
def list_competitors(
    project_id: int = Path(..., ge=1),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = competitor_service.list_competitors(
        db,
        project_id=project_id,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    items = [CompetitorItem.model_validate(row).model_dump(mode="json") for row in rows]
    return paginate(items, total=total, page=page, page_size=page_size)


@router.post(
    "/projects/{project_id}/competitors",
    summary="创建或重新启用竞品信息",
)
def create_competitor(
    project_id: int = Path(..., ge=1),
    payload: CompetitorCreate = Body(...),
    db: Session = Depends(get_db),
    kb_client=Depends(get_knowledge_base_client),
) -> dict:
    result = competitor_service.create_or_reactivate_competitor(
        db, project_id=project_id, payload=payload, kb_client=kb_client
    )
    return success(_mutation_to_detail(db, result))


@router.post(
    "/projects/{project_id}/competitors/sync",
    summary="同步关注竞品",
)
def sync_watched_competitors(
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    result = competitor_service.sync_watched_competitors(db, project_id=project_id)
    return success(result.model_dump(mode="json"))


@router.post(
    "/projects/{project_id}/competitors/generate-aliases",
    summary="智能生成竞品别名",
)
def generate_competitor_aliases(
    project_id: int = Path(..., ge=1),
    payload: CompetitorAliasGenerateRequest = Body(...),
    db: Session = Depends(get_db),
    llm_factory=Depends(get_generate_llm_factory),
) -> dict:
    result = run_async_from_sync(
        lambda: competitor_service.generate_competitor_aliases(
            db, project_id=project_id, payload=payload, llm_factory=llm_factory
        )
    )
    return success(result.model_dump(mode="json"))


@router.get(
    "/projects/{project_id}/competitors/{competitor_brand_id}",
    summary="竞品详情",
)
def get_competitor(
    project_id: int = Path(..., ge=1),
    competitor_brand_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    detail = competitor_service.get_competitor(
        db, project_id=project_id, brand_id=competitor_brand_id
    )
    return success(detail.model_dump(mode="json"))


@router.put(
    "/projects/{project_id}/competitors/{competitor_brand_id}",
    summary="编辑竞品",
)
def update_competitor(
    project_id: int = Path(..., ge=1),
    competitor_brand_id: int = Path(..., ge=1),
    payload: CompetitorUpdate = Body(...),
    db: Session = Depends(get_db),
    kb_client=Depends(get_knowledge_base_client),
) -> dict:
    result = competitor_service.update_competitor(
        db,
        project_id=project_id,
        brand_id=competitor_brand_id,
        payload=payload,
        kb_client=kb_client,
    )
    return success(_mutation_to_detail(db, result))


@router.delete(
    "/projects/{project_id}/competitors/{competitor_brand_id}",
    summary="删除竞品知识信息",
)
def delete_competitor(
    project_id: int = Path(..., ge=1),
    competitor_brand_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
    oss_deleter=Depends(get_oss_deleter),
    kb_client=Depends(get_knowledge_base_client),
) -> dict:
    result = competitor_service.delete_competitor_kb(
        db,
        project_id=project_id,
        brand_id=competitor_brand_id,
        oss_deleter=oss_deleter,
        kb_client=kb_client,
    )
    return success(
        CompetitorDeleted(
            brand_id=result.brand.id,
            competitor_kb_id=result.competitor.id,
            deleted=True,
        ).model_dump(mode="json")
    )
