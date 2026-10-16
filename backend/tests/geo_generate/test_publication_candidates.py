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
    SkeletonTask,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.schemas.articles import ArticleConfigCandidatesRequest
from app.geo_generate.services.publication_candidates import (
    build_publication_config_candidates,
    resolve_publication_config_candidates,
)
from sqlalchemy import select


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
    for guide in guides:
        combo_tasks = tasks_repo.insert_combo_tasks(
            db,
            [
                _combo_task(
                    run,
                    guide["normalized_domain"],
                    guide["article_type_code"],
                    article_type_name=guide.get("article_type_name"),
                    article_subtype_code=guide.get("article_subtype_code", ""),
                    status="succeeded",
                )
            ],
        )
        db.add(
            SkeletonArticleGuide(
                skeleton_task_id=combo_tasks[0].id,
                run_id=run.id,
                tenant_id=tenant_id,
                article_type_code=guide["article_type_code"],
                article_subtype_code=guide.get("article_subtype_code", ""),
                **{
                    key: value
                    for key, value in guide.items()
                    if key
                    not in {
                        "normalized_domain",
                        "site_name",
                        "article_type_code",
                        "article_subtype_code",
                        "article_type_name",
                    }
                },
            )
        )
    db.flush()
    return run


def _classification_task(run: SkeletonAnalysisRun, domain: str, **overrides) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "input_snapshot": {"urls": []},
        "status": "succeeded",
    }
    row.update(overrides)
    return row


def _combo_task(
    run: SkeletonAnalysisRun,
    domain: str,
    article_type_code: str,
    *,
    article_type_name: str | None = None,
    **overrides,
) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "article_type_code": article_type_code,
        "article_type_name": article_type_name or article_type_code,
        "input_snapshot": {"urls": []},
        "status": "pending",
    }
    row.update(overrides)
    return row


def _seed_partial_success_run_via_tasks(
    db, *, project_id: int, tenant_id: int
) -> SkeletonAnalysisRun:
    """多条分类 + combo task 逐步收敛到 partial_success（combo_failed=1）。"""
    now = now_store()
    run = skeleton_repo.create_run(
        db,
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        params={"prompt_version": 1},
    )
    claimed = skeleton_repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=now
    )
    assert claimed is not None
    skeleton_repo.commit_preparation_manifest(
        db,
        run,
        source_count=2,
        url_total=2,
        params={"prompt_version": 1},
        status="running",
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(run, "keep.example"),
            _classification_task(run, "fail.example"),
        ],
    )
    tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "keep.example", "form_howto", status="succeeded"),
            _combo_task(run, "fail.example", "form_news", status="failed"),
        ],
    )
    assert skeleton_repo.atomic_increment_after_classification(
        db,
        run_id=run.id,
        fetch_succeeded_delta=2,
        classified_delta=2,
        failed_delta=0,
        combo_delta=2,
    )
    assert skeleton_repo.atomic_increment_after_combo(
        db, run_id=run.id, succeeded_delta=1
    )
    assert skeleton_repo.try_finalize_run(db, run_id=run.id, now=now) is None
    assert skeleton_repo.atomic_increment_after_combo(
        db, run_id=run.id, failed_delta=1
    )
    keep_task = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.kind == "combo",
            SkeletonTask.normalized_domain == "keep.example",
        )
    ).scalar_one()
    skeleton_repo.insert_guides(
        db,
        [
            {
                "skeleton_task_id": keep_task.id,
                "tenant_id": tenant_id,
                "status": "succeeded",
                "citation_count": 5,
                "ai_platform_counts": {"deepseek": 2, "doubao": 1},
                "guide_markdown": "# 骨架\n\n可用",
            }
        ],
    )
    terminal = skeleton_repo.try_finalize_run(db, run_id=run.id, now=now)
    db.flush()
    db.refresh(run)
    assert terminal == "partial_success"
    assert run.status == "partial_success"
    assert run.combo_failed == 1
    assert run.completed_at is not None
    return run


def _seed_zero_source_succeeded_run(
    db, *, project_id: int, tenant_id: int
) -> SkeletonAnalysisRun:
    now = now_store()
    run = skeleton_repo.create_run(
        db,
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=now - timedelta(days=30),
        window_end=now,
        top_n=30,
        params={"prompt_version": 1},
    )
    claimed = skeleton_repo.claim_pending_run_for_preparation(
        db, run_id=run.id, started_at=now
    )
    assert claimed is not None
    run.completed_at = now
    skeleton_repo.commit_preparation_manifest(
        db,
        run,
        source_count=0,
        url_total=0,
        params={"prompt_version": 1},
        status="succeeded",
    )
    db.flush()
    db.refresh(run)
    assert run.status == "succeeded"
    assert run.combo_total == 0
    assert run.url_classification_failed == 0
    assert run.completed_at is not None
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


def test_build_candidates_from_partial_success_excludes_failed_combo(
    db, target_brand
):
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
    run = _seed_partial_success_run_via_tasks(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
    )

    result = build_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue.id],
        ),
    )
    source_ids = [s.source_id for s in result.publication_sources]
    assert source_ids == ["keep.example"]
    assert "fail.example" not in source_ids
    assert [t.article_type_code for t in result.publication_sources[0].article_types] == [
        "form_howto"
    ]
    usable = skeleton_repo.get_latest_usable_run(
        db, project_id=target_brand.project_id
    )
    assert usable is not None
    assert usable.id == run.id
    assert usable.status == "partial_success"


def test_build_candidates_zero_source_success_returns_empty_not_error(
    db, target_brand
):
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
    run = _seed_zero_source_succeeded_run(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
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
    assert skeleton_repo.list_succeeded_guides(
        db, project_id=target_brand.project_id, run_id=run.id
    ) == []


def test_build_candidates_groups_by_leaf_type(db, target_brand):
    """同一信源下两个二级各自产出最优候选；一级粒度组（''）正常出候选。"""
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
                "article_subtype_code": "guide_single_day",
                "article_type_name": "单日游攻略",
                "status": "succeeded",
                "citation_count": 8,
                "ai_platform_counts": {"deepseek": 2},
            },
            {
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_howto",
                "article_subtype_code": "guide_multi_day",
                "article_type_name": "多日游攻略",
                "status": "succeeded",
                "citation_count": 6,
                "ai_platform_counts": {"deepseek": 2},
            },
            {
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_faq",
                "article_type_name": "景区与服务问答",
                "status": "succeeded",
                "citation_count": 4,
                "ai_platform_counts": {"deepseek": 2},
            },
        ],
    )
    # guide 冗余叶子类型：二级 + 一级粒度组（''）
    guides = skeleton_repo.list_succeeded_guides(
        db, project_id=target_brand.project_id, run_id=_latest_run_id(db, target_brand)
    )
    by_name = {g.task.article_type_name: g for g in guides}
    assert by_name["单日游攻略"].guide.article_subtype_code == "guide_single_day"
    assert by_name["多日游攻略"].guide.article_subtype_code == "guide_multi_day"
    assert by_name["景区与服务问答"].guide.article_subtype_code == ""

    result = build_publication_config_candidates(
        db,
        project_id=target_brand.project_id,
        payload=ArticleConfigCandidatesRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue.id],
        ),
    )
    src = result.publication_sources[0]
    # 叶子二元组各自产出候选：二级 code 更细，'' 归一级粒度组
    assert [(t.article_type_code, t.article_type_name) for t in src.article_types] == [
        ("guide_single_day", "单日游攻略"),
        ("guide_multi_day", "多日游攻略"),
        ("form_faq", "景区与服务问答"),
    ]


def _latest_run_id(db, target_brand) -> int:
    run = skeleton_repo.get_latest_usable_run(
        db, project_id=target_brand.project_id
    )
    assert run is not None
    return run.id
