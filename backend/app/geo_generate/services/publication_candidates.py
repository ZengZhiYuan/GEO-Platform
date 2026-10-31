"""发布配置候选：从骨架 succeeded guides 投影。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import OptimizationAnalysis, OptimizationIssue
from app.geo_generate.repositories import optimization_analyses as analysis_repo
from app.geo_generate.repositories import optimization_issues as issue_repo
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleConfigCandidatesResult,
    PublicationArticleType,
    PublicationPlatformCandidate,
    PublicationSourceCandidate,
)

_SOURCE_CATEGORY_CODE = "cited_web"
_SOURCE_CATEGORY_NAME = "被引网页信源"


@dataclass(frozen=True, slots=True)
class PublicationCandidateResolution:
    analysis: OptimizationAnalysis
    issues: tuple[OptimizationIssue, ...]
    result: ArticleConfigCandidatesResult


def resolve_publication_config_candidates(
    db: Session,
    *,
    project_id: int,
    payload: ArticleConfigCandidatesRequest,
) -> PublicationCandidateResolution:
    analysis = analysis_repo.get_by_id(
        db, payload.optimization_analysis_id, project_id=project_id
    )
    if analysis is None:
        raise BusinessException(message="资源不存在", code=40400)
    if analysis.status != "succeeded":
        raise BusinessException(
            message="优化分析批次不可用",
            code=40946,
            status_code=409,
        )

    issues = issue_repo.list_by_ids(
        db, project_id=project_id, issue_ids=list(payload.optimization_issue_ids)
    )
    if len(issues) != len(set(payload.optimization_issue_ids)):
        raise BusinessException(message="资源不存在", code=40400)
    if any(issue.analysis_id != analysis.id for issue in issues):
        raise BusinessException(message="资源不存在", code=40400)

    by_id = {issue.id: issue for issue in issues}
    ordered_issues = tuple(by_id[issue_id] for issue_id in payload.optimization_issue_ids)

    need_platforms, platform_names = _merge_need_platforms(list(ordered_issues))
    # SPEC §5.3：无待优化平台时防御性返回空候选，不依赖骨架 run
    if not need_platforms:
        result = ArticleConfigCandidatesResult(
            optimization_analysis_id=payload.optimization_analysis_id,
            optimization_issue_ids=list(payload.optimization_issue_ids),
            publication_sources=[],
        )
        return PublicationCandidateResolution(
            analysis=analysis, issues=ordered_issues, result=result
        )

    run = skeleton_repo.get_latest_usable_run(db, project_id=project_id)
    if run is None:
        raise BusinessException(
            message="暂无可用的信源骨架分析结果",
            code=50346,
            status_code=503,
        )

    guides = skeleton_repo.list_succeeded_guides(
        db, project_id=project_id, run_id=run.id
    )
    sources = _project_sources(guides, need_platforms, platform_names)
    result = ArticleConfigCandidatesResult(
        optimization_analysis_id=payload.optimization_analysis_id,
        optimization_issue_ids=list(payload.optimization_issue_ids),
        publication_sources=sources,
    )
    return PublicationCandidateResolution(
        analysis=analysis, issues=ordered_issues, result=result
    )


def build_publication_config_candidates(
    db: Session,
    *,
    project_id: int,
    payload: ArticleConfigCandidatesRequest,
) -> ArticleConfigCandidatesResult:
    return resolve_publication_config_candidates(
        db, project_id=project_id, payload=payload
    ).result


def _merge_need_platforms(issues: list[Any]) -> tuple[set[str], dict[str, str]]:
    codes: set[str] = set()
    names: dict[str, str] = {}
    for issue in issues:
        for item in issue.platform_results or []:
            if not isinstance(item, dict) or item.get("needs_optimization") is not True:
                continue
            code = item.get("platform_code")
            name = item.get("platform_name")
            if not isinstance(code, str):
                continue
            codes.add(code)
            if isinstance(name, str) and name:
                names[code] = name
    return codes, names


def _project_sources(
    guides: list[Any],
    need_platforms: set[str],
    platform_names: dict[str, str],
) -> list[PublicationSourceCandidate]:
    if not need_platforms:
        return []

    grouped: dict[str, list[Any]] = defaultdict(list)
    for record in guides:
        guide = record.guide
        task = record.task
        counts = guide.ai_platform_counts or {}
        if not isinstance(counts, dict):
            continue
        if not (set(counts) & need_platforms):
            continue
        grouped[task.normalized_domain].append(record)

    result: list[tuple[int, str, PublicationSourceCandidate]] = []
    for domain, rows in grouped.items():
        site_name = (
            next((r.task.site_name for r in rows if r.task.site_name), None) or domain
        )
        total_citations = sum(int(r.guide.citation_count or 0) for r in rows)
        adapted_codes = sorted(
            {
                code
                for r in rows
                for code, count in (r.guide.ai_platform_counts or {}).items()
                if code in need_platforms and int(count or 0) > 0
            }
        )
        # 类型：按 citation_count 降序去重；code/name 取叶子（guide 冗余列，
        # 有二级取二级 code 与名，'' 取一级粒度组）
        type_best: dict[tuple[str, str], Any] = {}
        for r in rows:
            leaf_key = (
                r.guide.article_type_code,
                r.guide.article_subtype_code or "",
            )
            prev = type_best.get(leaf_key)
            if prev is None or int(r.guide.citation_count or 0) > int(
                prev.guide.citation_count or 0
            ):
                type_best[leaf_key] = r
        article_types = [
            PublicationArticleType(
                article_type_code=(
                    subtype if subtype else code
                ),
                article_type_name=row.task.article_type_name or (subtype if subtype else code),
            )
            for (code, subtype), row in sorted(
                type_best.items(),
                key=lambda item: (
                    -int(item[1].guide.citation_count or 0),
                    item[0][0],
                    item[0][1],
                ),
            )
        ]
        result.append(
            (
                total_citations,
                domain,
                PublicationSourceCandidate(
                    source_id=domain,
                    source_name=site_name,
                    source_category_code=_SOURCE_CATEGORY_CODE,
                    source_category_name=_SOURCE_CATEGORY_NAME,
                    adapted_platforms=[
                        PublicationPlatformCandidate(
                            platform_code=code,
                            platform_name=platform_names.get(code, code),
                        )
                        for code in adapted_codes
                    ],
                    article_types=article_types,
                ),
            )
        )

    result.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in result]
