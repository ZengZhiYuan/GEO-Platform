"""生成文章工作台查询与编辑：待优化问题与文章编排。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import GenerateArticle, OptimizationAnalysis, OptimizationIssue
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import images as image_repo
from app.geo_generate.repositories import optimization_analyses as analysis_repo
from app.geo_generate.repositories import optimization_issues as issue_repo
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleConfigCandidatesResult,
    ArticleCreateRequest,
    ArticleCreateResult,
    ArticleDetail,
    OptimizationPlatform,
)
from app.geo_generate.services.optimization_analysis import (
    ensure_initial_optimization_analysis,
)
from app.geo_generate.services.publication_candidates import (
    build_publication_config_candidates,
)
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_updated_by,
)


def _derive_optimization_platforms(
    platform_results: list[Any] | None,
) -> list[OptimizationPlatform]:
    """从 platform_results 派生待优化平台（仅 needs_optimization is True）。"""
    platforms: list[OptimizationPlatform] = []
    for item in platform_results or []:
        if not isinstance(item, dict):
            continue
        if item.get("needs_optimization") is not True:
            continue
        code = item.get("platform_code")
        name = item.get("platform_name")
        if not isinstance(code, str) or not isinstance(name, str):
            continue
        platforms.append(OptimizationPlatform(platform_code=code, platform_name=name))
    return platforms


def _normalize_keyword(keyword: str | None) -> str | None:
    if keyword is None:
        return None
    stripped = keyword.strip()
    return stripped or None


def get_workbench_issues(
    db: Session,
    *,
    project_id: int,
    dispatch: Callable[[int], None] | None = None,
) -> tuple[OptimizationAnalysis | None, list[OptimizationIssue], str]:
    """返回最新成功批次问题列表，以及 ``analysis_run_status``。

    无成功批次且零分析记录时异步 ensure 一次（见 ensure_initial_optimization_analysis）。
    """
    ensure_project_tenant_access(db, project_id)
    analysis = analysis_repo.get_latest_succeeded(db, project_id=project_id)
    if analysis is not None:
        issues = issue_repo.list_by_analysis(
            db, project_id=project_id, analysis_id=analysis.id
        )
        return analysis, issues, "succeeded"
    status = ensure_initial_optimization_analysis(
        db, project_id=project_id, dispatch=dispatch
    )
    return None, [], status


def list_articles(
    db: Session,
    *,
    project_id: int,
    status: str | None,
    keyword: str | None,
    page: int,
    page_size: int,
) -> tuple[list[GenerateArticle], int]:
    ensure_project_tenant_access(db, project_id)
    return article_repo.list_articles(
        db,
        project_id=project_id,
        status=status,
        keyword=_normalize_keyword(keyword),
        page=page,
        page_size=page_size,
    )


def extract_image_ids(image_snapshot: object) -> list[int]:
    """从文章 image 快照保序抽出正整数业务 ID；``id`` 优先，兼容 ``image_id``。"""
    if not isinstance(image_snapshot, list):
        return []
    ids: list[int] = []
    seen: set[int] = set()
    for item in image_snapshot:
        if not isinstance(item, dict):
            continue
        raw = item.get("id", item.get("image_id"))
        parsed: int | None = None
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            parsed = raw
        elif isinstance(raw, str):
            stripped = raw.strip()
            if stripped.isdigit():
                parsed = int(stripped)
        if parsed is None or parsed <= 0 or parsed in seen:
            continue
        seen.add(parsed)
        ids.append(parsed)
    return ids


def resolve_article_oss_ids(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    image_snapshot: object,
) -> list[str]:
    """按快照业务 ID 实时查未软删目标品牌图片，返回保序 oss_id 列表。"""
    image_ids = extract_image_ids(image_snapshot)
    if not image_ids:
        return []
    rows = image_repo.list_active_by_ids(
        db,
        project_id=project_id,
        brand_id=brand_id,
        image_ids=image_ids,
    )
    oss_by_id = {row.id: row.oss_id for row in rows}
    return [oss_by_id[image_id] for image_id in image_ids if image_id in oss_by_id]


def build_article_detail(db: Session, row: GenerateArticle) -> ArticleDetail:
    """组装详情出站对象（含实时投影的 oss_ids）。"""
    return ArticleDetail(
        id=row.id,
        title=row.title,
        content_markdown=row.content_markdown,
        status=row.status,
        updated_at=row.updated_at,
        oss_ids=resolve_article_oss_ids(
            db,
            project_id=row.project_id,
            brand_id=row.target_brand_id,
            image_snapshot=row.image,
        ),
    )


def get_article_detail(
    db: Session,
    *,
    project_id: int,
    article_id: int,
) -> GenerateArticle:
    ensure_project_tenant_access(db, project_id)
    row = article_repo.get_by_id(db, article_id, project_id=project_id)
    if row is None:
        raise BusinessException(message="文章不存在", code=40400)
    return row


def update_article_content(
    db: Session,
    *,
    project_id: int,
    article_id: int,
    title: str,
    content_markdown: str,
) -> GenerateArticle:
    ensure_project_tenant_access(db, project_id)
    row = article_repo.get_by_id(db, article_id, project_id=project_id)
    if row is None:
        raise BusinessException(message="文章不存在", code=40400)
    if row.status != "completed":
        raise BusinessException(
            message="文章当前状态不可编辑保存",
            code=40944,
            status_code=409,
        )
    stamp_updated_by(row)
    article_repo.update_article_fields(
        db,
        row,
        title=title,
        content_markdown=content_markdown,
    )
    db.commit()
    db.refresh(row)
    return row


def delete_article(
    db: Session,
    *,
    project_id: int,
    article_id: int,
) -> GenerateArticle:
    ensure_project_tenant_access(db, project_id)
    row = article_repo.get_by_id(db, article_id, project_id=project_id)
    if row is None:
        raise BusinessException(message="文章不存在", code=40400)
    # delete_article_todo 已决议：仅数据库软删，不联动 OSS
    stamp_updated_by(row)
    article_repo.soft_delete_article(db, row)
    db.commit()
    return row


def get_publication_config_candidates(
    db: Session,
    *,
    project_id: int,
    payload: ArticleConfigCandidatesRequest,
) -> ArticleConfigCandidatesResult:
    ensure_project_tenant_access(db, project_id)
    return build_publication_config_candidates(
        db, project_id=project_id, payload=payload
    )


def create_generated_articles(
    db: Session,
    *,
    project_id: int,
    payload: ArticleCreateRequest,
) -> ArticleCreateResult:
    ensure_project_tenant_access(db, project_id)
    # validate_publication_config_todo / dispatch_article_generation_todo：写库前受控失败，零文章
    raise BusinessException(
        message="文章生成创建能力未接入",
        code=50343,
        status_code=503,
    )
