"""GEO 生成与分析 API 路由聚合。"""

from fastapi import APIRouter, Depends

from app.core.security import require_api_auth

from app.geo_generate.api.article_generation import router as article_generation_router
from app.geo_generate.api.articles import router as articles_router
from app.geo_generate.api.competitors import router as competitors_router
from app.geo_generate.api.image_groups import router as image_groups_router
from app.geo_generate.api.images import router as images_router
from app.geo_generate.api.kb_tasks import router as kb_tasks_router
from app.geo_generate.api.knowledge import router as knowledge_router
from app.geo_generate.api.links import router as links_router
from app.geo_generate.api.materials import router as materials_router
from app.geo_generate.api.optimization_analysis import (
    router as optimization_analysis_router,
)
from app.geo_generate.api.optimization_issues import router as optimization_issues_router
from app.geo_generate.api.profile import router as profile_router
from app.geo_generate.api.skeleton_analysis import router as skeleton_analysis_router

_SUB_ROUTERS = (
    knowledge_router,
    kb_tasks_router,
    materials_router,
    image_groups_router,
    images_router,
    links_router,
    competitors_router,
    profile_router,
    optimization_issues_router,
    optimization_analysis_router,
    skeleton_analysis_router,
    articles_router,
    article_generation_router,
)


# 组装生成域子路由并挂载到指定前缀，整组依赖鉴权
def build_router(*, prefix: str, tags: list[str]) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=tags)
    for sub_router in _SUB_ROUTERS:
        router.include_router(sub_router, dependencies=[Depends(require_api_auth)])
    return router


router = build_router(prefix="/geo-generate", tags=["GEO 生成与分析"])
