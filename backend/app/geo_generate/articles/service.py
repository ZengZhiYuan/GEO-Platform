"""生成文章工作台查询与编辑：待优化问题与文章编排。"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.articles.models import GenerateArticle
from app.geo_generate.assets.models import (
    KbImage,
    KbImageGroup,
)
from app.geo_generate.optimization.models import (
    OptimizationAnalysis,
    OptimizationIssue,
)
from app.geo_generate.articles import repo as article_repo
from app.geo_generate.assets import repo_images as image_repo
from app.geo_generate.optimization import repo_analyses as analysis_repo
from app.geo_generate.optimization import repo_issues as issue_repo
from app.geo_generate.articles.schemas import (
    ArticleConfigCandidatesRequest,
    ArticleConfigCandidatesResult,
    ArticleCreateConfig,
    ArticleCreateRequest,
    ArticleCreateResult,
    ArticleCreatedItem,
    ArticleDetail,
    PublicationSourceCandidate,
)
from app.geo_generate.optimization.schemas import OptimizationPlatform
from app.geo_generate.core.error_summary import build_error_summary
from app.geo_generate.core.generation_broker import ensure_generation_broker_available
from app.geo_generate.optimization.service import ensure_initial_optimization_analysis
from app.geo_generate.articles.publication_candidates import (
    PublicationCandidateResolution,
    build_publication_config_candidates,
    resolve_publication_config_candidates,
)
from app.geo_generate.core.scope import require_target_brand
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_tenant_fields,
    stamp_updated_by,
)

logger = logging.getLogger(__name__)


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


# 占位符仅精确匹配 `![OssImage](oss://<oss_id>)`；其它 Markdown 图片语法不解析
_OSS_PLACEHOLDER_PATTERN = re.compile(r"!\[OssImage\]\(oss://([^()\s]+)\)")


def extract_oss_ids_from_markdown(markdown: str) -> list[str]:
    """从 content_markdown 全量匹配 OSS 图片占位符，返回保序去重 oss_id 列表。"""
    if not markdown:
        return []
    oss_ids: list[str] = []
    seen: set[str] = set()
    for match in _OSS_PLACEHOLDER_PATTERN.findall(markdown):
        if not match or match in seen:
            continue
        seen.add(match)
        oss_ids.append(match)
    return oss_ids


def merge_image_snapshot_with_markdown(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    current_snapshot: object,
    markdown: str,
) -> list[dict[str, Any]]:
    """MD 有效占位符图片 ∪ 既有快照，按 D2/D4/D5/D6/D7 合并。

    无占位符时返回 current_snapshot 原值语义（调用方据此不写回 image 列）。
    """
    oss_ids_md = extract_oss_ids_from_markdown(markdown)
    if not oss_ids_md:
        return current_snapshot  # type: ignore[return-value]

    rows = image_repo.list_active_by_oss_ids(
        db,
        project_id=project_id,
        brand_id=brand_id,
        oss_ids=oss_ids_md,
    )
    # 同一 oss_id 命中多行取第一条（项目内 oss_id 语义唯一）
    row_by_oss_id: dict[str, KbImage] = {}
    for row in rows:
        row_by_oss_id.setdefault(row.oss_id, row)

    # group 名称补齐：聚合所有 group_id 批量查未删分组
    group_ids = {row.group_id for row in rows if row.group_id is not None}
    group_names: dict[int, str] = {}
    if group_ids:
        groups = list(
            db.execute(
                select(KbImageGroup).where(
                    KbImageGroup.id.in_(group_ids),
                    KbImageGroup.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        group_names = {group.id: group.name for group in groups}

    md_snapshot: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for oss_id in oss_ids_md:
        image = row_by_oss_id.get(oss_id)
        if image is None:
            continue  # 越权 / 已软删 / 不存在 → 静默跳过
        seen_ids.add(image.id)
        md_snapshot.append(
            {
                "id": image.id,
                "oss_id": image.oss_id,
                "file_name": image.file_name,
                "group_id": image.group_id,
                "group_name": (
                    group_names.get(image.group_id)
                    if image.group_id is not None
                    else None
                ),
            }
        )

    # 既有快照中未出现在 MD 的项按原相对顺序追加（同图不重复）
    if not isinstance(current_snapshot, list):
        return md_snapshot
    for item in current_snapshot:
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
        if parsed is None or parsed <= 0 or parsed in seen_ids:
            continue
        seen_ids.add(parsed)
        md_snapshot.append(item)
    return md_snapshot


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
    new_image = merge_image_snapshot_with_markdown(
        db,
        project_id=row.project_id,
        brand_id=row.target_brand_id,
        current_snapshot=row.image,
        markdown=content_markdown,
    )
    fields: dict[str, Any] = {
        "title": title,
        "content_markdown": content_markdown,
    }
    if new_image is not row.image:
        # 无占位符时 new_image 即 row.image 原值，不写回 image 列
        fields["image"] = new_image
    article_repo.update_article_fields(db, row, **fields)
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


def _build_optimization_snapshot(
    analysis: OptimizationAnalysis,
    issues: Sequence[OptimizationIssue],
) -> dict[str, Any]:
    return {
        "analysis": {
            "id": analysis.id,
            "project_id": analysis.project_id,
            "target_brand_id": analysis.target_brand_id,
            "period_start": analysis.period_start.isoformat(),
            "period_end": analysis.period_end.isoformat(),
            "monitor_run_ids": list(analysis.monitor_run_ids or []),
        },
        "issues": [
            {
                "id": issue.id,
                "prompt_id": issue.prompt_id,
                "prompt_text": issue.prompt_text,
                "prompt_type": issue.prompt_type,
                "prompt_type_label": issue.prompt_type_label,
                "core_keyword_id": issue.core_keyword_id,
                "core_keyword": issue.core_keyword,
                "contains_brand": issue.contains_brand,
                "platform_results": list(issue.platform_results or []),
                "optimization_reason": issue.optimization_reason,
                "priority": issue.priority,
                "analyzed_at": issue.analyzed_at.isoformat(),
            }
            for issue in issues
        ],
    }


def _source_by_id(
    sources: Sequence[PublicationSourceCandidate],
) -> dict[str, PublicationSourceCandidate]:
    return {source.source_id: source for source in sources}


def _load_image_snapshots(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    articles: Sequence[ArticleCreateConfig],
) -> list[list[dict[str, Any]]]:
    all_ids: list[int] = []
    seen: set[int] = set()
    for config in articles:
        for image_id in config.image_ids:
            if image_id not in seen:
                seen.add(image_id)
                all_ids.append(image_id)

    if not all_ids:
        return [[] for _ in articles]

    rows = image_repo.list_active_by_ids(
        db,
        project_id=project_id,
        brand_id=brand_id,
        image_ids=all_ids,
    )
    by_id: dict[int, KbImage] = {row.id: row for row in rows}
    if len(by_id) != len(all_ids):
        raise BusinessException(message="图片不存在", code=40400)

    group_ids = {row.group_id for row in rows if row.group_id is not None}
    group_names: dict[int, str] = {}
    if group_ids:
        groups = list(
            db.execute(
                select(KbImageGroup).where(
                    KbImageGroup.id.in_(group_ids),
                    KbImageGroup.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        group_names = {group.id: group.name for group in groups}

    snapshots: list[list[dict[str, Any]]] = []
    for config in articles:
        item_snapshots: list[dict[str, Any]] = []
        for image_id in config.image_ids:
            image = by_id[image_id]
            item_snapshots.append(
                {
                    "id": image.id,
                    "oss_id": image.oss_id,
                    "file_name": image.file_name,
                    "group_id": image.group_id,
                    "group_name": (
                        group_names.get(image.group_id)
                        if image.group_id is not None
                        else None
                    ),
                }
            )
        snapshots.append(item_snapshots)
    return snapshots


def _resolve_configs_and_images(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    resolution: PublicationCandidateResolution,
    articles: Sequence[ArticleCreateConfig],
) -> list[dict[str, Any]]:
    sources = _source_by_id(resolution.result.publication_sources)
    image_snapshots = _load_image_snapshots(
        db, project_id=project_id, brand_id=brand_id, articles=articles
    )
    resolved: list[dict[str, Any]] = []
    for config, images in zip(articles, image_snapshots, strict=True):
        source = sources.get(config.publication_source_id)
        if source is None:
            raise BusinessException(
                message="发布配置已失效，请重新选择",
                code=40947,
                status_code=409,
            )
        type_by_code = {
            item.article_type_code: item for item in source.article_types
        }
        article_type = type_by_code.get(config.article_type_code)
        if article_type is None:
            raise BusinessException(
                message="发布配置已失效，请重新选择",
                code=40947,
                status_code=409,
            )
        resolved.append(
            {
                "publication_source": {
                    "source_id": source.source_id,
                    "source_name": source.source_name,
                    "source_category_code": source.source_category_code,
                    "source_category_name": source.source_category_name,
                },
                "adapted_platform": [
                    {
                        "platform_code": platform.platform_code,
                        "platform_name": platform.platform_name,
                    }
                    for platform in source.adapted_platforms
                ],
                "article_type": {
                    "article_type_code": article_type.article_type_code,
                    "article_type_name": article_type.article_type_name,
                },
                "image": images,
            }
        )
    return resolved


def _build_article_rows(
    *,
    project_id: int,
    brand_id: int,
    payload: ArticleCreateRequest,
    resolution: PublicationCandidateResolution,
    resolved_configs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    snapshot = _build_optimization_snapshot(resolution.analysis, resolution.issues)
    rows: list[dict[str, Any]] = []
    for config in resolved_configs:
        rows.append(
            {
                "project_id": project_id,
                "target_brand_id": brand_id,
                "optimization_analysis_id": payload.optimization_analysis_id,
                "optimization_issue_ids": list(payload.optimization_issue_ids),
                "optimization_snapshot": snapshot,
                "publication_source": config["publication_source"],
                "adapted_platform": config["adapted_platform"],
                "article_type": config["article_type"],
                "image": config["image"],
                "status": "pending",
                "title": None,
                "content_markdown": None,
                "error_summary": None,
            }
        )
    return rows


def create_generated_articles(
    db: Session,
    *,
    project_id: int,
    payload: ArticleCreateRequest,
    dispatch: Callable[[int], None] | None = None,
) -> ArticleCreateResult:
    ensure_project_tenant_access(db, project_id)
    ensure_generation_broker_available()
    logger.info(
        "[文章生成] 批量创建受理 project_id=%s count=%s",
        project_id,
        len(payload.articles),
    )
    resolution = resolve_publication_config_candidates(
        db,
        project_id=project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=payload.optimization_analysis_id,
            optimization_issue_ids=list(payload.optimization_issue_ids),
        ),
    )
    latest = analysis_repo.get_latest_succeeded(db, project_id=project_id)
    if latest is None or latest.id != resolution.analysis.id:
        raise BusinessException(
            message="优化分析批次不可用", code=40946, status_code=409
        )
    brand = require_target_brand(db, project_id)
    resolved_configs = _resolve_configs_and_images(
        db,
        project_id=project_id,
        brand_id=brand.id,
        resolution=resolution,
        articles=payload.articles,
    )
    try:
        rows = article_repo.create_articles(
            db,
            rows=_build_article_rows(
                project_id=project_id,
                brand_id=brand.id,
                payload=payload,
                resolution=resolution,
                resolved_configs=resolved_configs,
            ),
        )
        for row in rows:
            stamp_tenant_fields(row)
        db.commit()
    except Exception:
        db.rollback()
        raise

    if dispatch is None:
        from app.worker.actors.article_generation import generate_article

        dispatch = generate_article.send
    for row in rows:
        try:
            dispatch(int(row.id))
            logger.info(
                "[文章生成] 投递成功 article_id=%s 队列=article_generation",
                row.id,
            )
        except Exception as exc:
            logger.error(
                "[文章生成] 投递失败 article_id=%s stage=dispatch exc_type=%s",
                row.id,
                type(exc).__name__,
            )
            article_repo.fail_pending_article(
                db,
                row.id,
                error_summary=build_error_summary(
                    message="文章生成任务投递失败",
                    stage="dispatch",
                    exc=exc,
                ),
                completed_at=now_store(),
            )
            db.commit()

    items: list[ArticleCreatedItem] = []
    for row in rows:
        db.refresh(row)
        items.append(
            ArticleCreatedItem(
                id=row.id,
                status=row.status,
                created_at=row.created_at,
            )
        )
    return ArticleCreateResult(items=items, total=len(items))
