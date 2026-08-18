"""发布配置候选：骨架 guide 投影。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.models import (
    OptimizationAnalysis,
    OptimizationIssue,
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
)
from app.geo_generate.schemas.articles import ArticleConfigCandidatesRequest
from app.geo_generate.services.publication_candidates import (
    build_publication_config_candidates,
    resolve_publication_config_candidates,
)


def _seed_analysis_with_issue(
    db,
    *,
    project_id: int,
    tenant_id: int,
    platforms: list[dict],
    status: str = "succeeded",
    prompt_id: int = 1,
):
    now = now_store()
    analysis = OptimizationAnalysis(
        project_id=project_id,
        tenant_id=tenant_id,
        target_brand_id=1,
        period_start=now - timedelta(days=7),
        period_end=now,
        monitor_run_ids=[],
        status=status,
        completed_at=now if status == "succeeded" else None,
    )
    db.add(analysis)
    db.flush()
    issue = OptimizationIssue(
        analysis_id=analysis.id,
        project_id=project_id,
        tenant_id=tenant_id,
        prompt_id=prompt_id,
        prompt_text="q",
        prompt_type="ask",
        prompt_type_label="询问",
        contains_brand=True,
        platform_results=platforms,
        reason_prompt={},
        optimization_reason="r",
        priority="high",
        analyzed_at=now,
    )
    db.add(issue)
    db.flush()
    return analysis, issue


def _seed_skeleton_run_with_guides(db, *, project_id: int, tenant_id: int, guides: list[dict]):
    now = now_store()
    run = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=tenant_id,
        status="succeeded",
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        completed_at=now,
    )
    db.add(run)
    db.flush()
    db.add_all(
        [
            SkeletonArticleGuide(
                run_id=run.id,
                project_id=project_id,
                tenant_id=tenant_id,
                **guide,
            )
            for guide in guides
        ]
    )
    db.flush()
    return run


def test_build_candidates_filters_by_platform_intersection(db, target_brand):
    analysis, issue = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
    )
    _seed_skeleton_run_with_guides(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        guides=[
            {
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_howto",
                "article_type_name": "攻略类",
                "status": "succeeded",
                "citation_count": 5,
                "ai_platform_counts": {"deepseek": 2, "doubao": 1},
            },
            {
                "normalized_domain": "drop.example",
                "site_name": "Drop",
                "article_type_code": "form_news",
                "article_type_name": "资讯报道类",
                "status": "succeeded",
                "citation_count": 9,
                "ai_platform_counts": {"doubao": 3},
            },
        ],
    )

    result = build_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue.id],
        ),
    )
    assert [s.source_id for s in result.publication_sources] == ["keep.example"]
    src = result.publication_sources[0]
    assert src.source_category_code == "cited_web"
    assert [p.platform_code for p in src.adapted_platforms] == ["deepseek"]
    assert [t.article_type_code for t in src.article_types] == ["form_howto"]


def test_build_candidates_missing_skeleton_run_returns_50346(db, target_brand):
    analysis, issue = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
    )
    with pytest.raises(BusinessException) as exc:
        build_publication_config_candidates(
            db,
            project_id=target_brand.project_id,
            payload=ArticleConfigCandidatesRequest(
                optimization_analysis_id=analysis.id,
                optimization_issue_ids=[issue.id],
            ),
        )
    assert exc.value.code == 50346


def test_build_candidates_analysis_not_succeeded_returns_40946(db, target_brand):
    analysis, issue = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
        status="failed",
    )
    with pytest.raises(BusinessException) as exc:
        build_publication_config_candidates(
            db,
            project_id=target_brand.project_id,
            payload=ArticleConfigCandidatesRequest(
                optimization_analysis_id=analysis.id,
                optimization_issue_ids=[issue.id],
            ),
        )
    assert exc.value.code == 40946


def test_build_candidates_issue_not_in_analysis_returns_40400(db, target_brand):
    analysis_a, _issue_a = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
        prompt_id=1,
    )
    _analysis_b, issue_b = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
        prompt_id=2,
    )
    with pytest.raises(BusinessException) as exc:
        build_publication_config_candidates(
            db,
            project_id=target_brand.project_id,
            payload=ArticleConfigCandidatesRequest(
                optimization_analysis_id=analysis_a.id,
                optimization_issue_ids=[issue_b.id],
            ),
        )
    assert exc.value.code == 40400


def test_build_candidates_empty_intersection_returns_empty_sources(db, target_brand):
    analysis, issue = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
    )
    _seed_skeleton_run_with_guides(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        guides=[
            {
                "normalized_domain": "drop.example",
                "site_name": "Drop",
                "article_type_code": "form_news",
                "article_type_name": "资讯报道类",
                "status": "succeeded",
                "citation_count": 9,
                "ai_platform_counts": {"doubao": 3},
            },
        ],
    )

    result = build_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue.id],
        ),
    )
    assert result.publication_sources == []
    assert result.optimization_analysis_id == analysis.id
    assert result.optimization_issue_ids == [issue.id]


def test_resolve_candidates_returns_issues_in_request_order(db, target_brand):
    analysis, issue_a = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
        prompt_id=1,
    )
    issue_b = OptimizationIssue(
        analysis_id=analysis.id,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        prompt_id=2,
        prompt_text="q2",
        prompt_type="ask",
        prompt_type_label="询问",
        contains_brand=True,
        platform_results=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": True,
            }
        ],
        reason_prompt={},
        optimization_reason="r2",
        priority="high",
        analyzed_at=now_store(),
    )
    db.add(issue_b)
    db.flush()
    _seed_skeleton_run_with_guides(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        guides=[
            {
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_howto",
                "article_type_name": "攻略类",
                "status": "succeeded",
                "citation_count": 5,
                "ai_platform_counts": {"deepseek": 2},
            }
        ],
    )

    resolution = resolve_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue_b.id, issue_a.id],
        ),
    )
    assert [issue.id for issue in resolution.issues] == [issue_b.id, issue_a.id]
    assert resolution.result.optimization_issue_ids == [issue_b.id, issue_a.id]
    assert resolution.analysis.id == analysis.id
    via_build = build_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue_b.id, issue_a.id],
        ),
    )
    assert via_build == resolution.result
