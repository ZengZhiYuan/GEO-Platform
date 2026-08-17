"""文章生成实时上下文：物化全部有效品牌文本知识与当前可用骨架。

Worker 认领后短会话调用；不得 commit、不得触网、不得把知识/骨架写回文章 JSON。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import competitor_kb as competitor_kb_repo
from app.geo_generate.repositories import links as link_repo
from app.geo_generate.repositories import materials as material_repo
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.knowledge import get_current_knowledge_markdown_readonly
from app.geo_monitoring.repositories import brands as brand_repo

# 对外稳定导出：骨架精确匹配（无旧 run 回退）
get_current_succeeded_guide = skeleton_repo.get_current_succeeded_guide


class ArticleGenerationContextError(Exception):
    """上下文物化失败；public_message 可直接写入文章受控 error_message。"""

    def __init__(self, public_message: str) -> None:
        self.public_message = public_message
        super().__init__(public_message)


@dataclass(frozen=True, slots=True)
class ArticleGenerationContext:
    article_id: int
    project_id: int
    optimization_snapshot: dict[str, Any]
    publication_source: dict[str, Any]
    adapted_platform: tuple[dict[str, Any], ...]
    article_type: dict[str, Any]
    brand_profile: dict[str, Any]
    knowledge_markdown: str
    materials: tuple[dict[str, Any], ...]
    links: tuple[dict[str, Any], ...]
    competitors: tuple[dict[str, Any], ...]
    guide: dict[str, Any]


def _require_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ArticleGenerationContextError("当前文章快照结构损坏")
    return value


def _require_str_key(mapping: dict[str, Any], key: str) -> str:
    raw = mapping.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ArticleGenerationContextError("当前文章快照结构损坏")
    return raw


def _copy_optimization_snapshot(raw: Any) -> dict[str, Any]:
    snapshot = deepcopy(_require_mapping(raw, label="optimization_snapshot"))
    issues = snapshot.get("issues")
    if isinstance(issues, list):
        cleaned: list[Any] = []
        for issue in issues:
            if isinstance(issue, dict):
                item = dict(issue)
                item.pop("reason_prompt", None)
                cleaned.append(item)
            else:
                cleaned.append(issue)
        snapshot["issues"] = cleaned
    return snapshot


def _copy_platform_list(raw: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list):
        raise ArticleGenerationContextError("当前文章快照结构损坏")
    platforms: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ArticleGenerationContextError("当前文章快照结构损坏")
        platforms.append(dict(item))
    return tuple(platforms)


def load_live_article_generation_context(
    db: Session, *, article_id: int
) -> ArticleGenerationContext:
    article = article_repo.get_by_id(db, article_id)
    if article is None or article.status != "generating":
        raise ArticleGenerationContextError("文章不存在或状态不可用")

    publication_source = dict(
        _require_mapping(article.publication_source, label="publication_source")
    )
    article_type = dict(_require_mapping(article.article_type, label="article_type"))
    source_id = _require_str_key(publication_source, "source_id")
    article_type_code = _require_str_key(article_type, "article_type_code")
    optimization_snapshot = _copy_optimization_snapshot(article.optimization_snapshot)
    adapted_platform = _copy_platform_list(article.adapted_platform)

    target_brand_id = brand_repo.find_target_brand_id(db, article.project_id)
    brand = (
        brand_repo.get_by_id(db, target_brand_id)
        if target_brand_id is not None
        else None
    )
    if (
        brand is None
        or brand.status != "active"
        or brand.id != article.target_brand_id
    ):
        raise ArticleGenerationContextError("目标品牌不存在或不可用")

    guide_pair = get_current_succeeded_guide(
        db,
        project_id=article.project_id,
        source_id=source_id,
        article_type_code=article_type_code,
    )
    if guide_pair is None:
        raise ArticleGenerationContextError("当前发布配置缺少可用文章骨架")
    run, record = guide_pair
    guide = record.guide
    task = record.task

    alias_map = brand_repo.list_enabled_alias_names_by_brand_ids(
        db, brand_ids=[brand.id]
    )
    brand_aliases = list(alias_map.get(brand.id, []))

    knowledge_markdown = get_current_knowledge_markdown_readonly(
        db, project_id=article.project_id, brand_id=brand.id
    )

    materials: list[dict[str, Any]] = []
    for row in material_repo.list_generation_materials(
        db, project_id=article.project_id, brand_id=brand.id
    ):
        content = (row.parsed_content or "").strip()
        if not content:
            continue
        materials.append(
            {
                "id": row.id,
                "name": row.name,
                "material_type": row.material_type,
                "source_url": row.source_url,
                "parsed_content": content,
            }
        )

    links = tuple(
        {"name": row.name, "url": row.url}
        for row in link_repo.list_generation_links(
            db, project_id=article.project_id, brand_id=brand.id
        )
    )

    competitor_rows = competitor_kb_repo.list_generation_competitors(
        db, project_id=article.project_id
    )
    competitor_brand_ids = [brand_row.id for brand_row, _ in competitor_rows]
    competitor_alias_map = brand_repo.list_enabled_alias_names_by_brand_ids(
        db, brand_ids=competitor_brand_ids
    )
    competitors: list[dict[str, Any]] = []
    for brand_row, kb in competitor_rows:
        competitors.append(
            {
                "brand_id": brand_row.id,
                "brand_name": brand_row.brand_name,
                "aliases": list(competitor_alias_map.get(brand_row.id, [])),
                "kb_aliases": kb.aliases if kb is not None else None,
                "description": kb.description if kb is not None else None,
                "url": kb.url if kb is not None else None,
                "vector_content": kb.vector_content if kb is not None else "",
            }
        )

    return ArticleGenerationContext(
        article_id=article.id,
        project_id=article.project_id,
        optimization_snapshot=optimization_snapshot,
        publication_source=publication_source,
        adapted_platform=adapted_platform,
        article_type=article_type,
        brand_profile={
            "brand_name": brand.brand_name,
            "aliases": brand_aliases,
            "official_domain": brand.official_domain,
            "description": brand.description,
        },
        knowledge_markdown=knowledge_markdown,
        materials=tuple(materials),
        links=links,
        competitors=tuple(competitors),
        guide={
            "run_id": run.id,
            "normalized_domain": task.normalized_domain,
            "site_name": task.site_name,
            "article_type_code": task.article_type_code,
            "article_type_name": task.article_type_name,
            "guide_markdown": guide.guide_markdown,
            "guide_json": guide.guide_json,
        },
    )
