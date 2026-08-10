"""生成文章工作台创作闭环 API（候选/生成骨架 + 删除）契约测试。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.core.timezone import now_store
from app.geo_generate.models import (
    GenerateArticle,
    OptimizationAnalysis,
    OptimizationIssue,
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
)
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.schemas.articles import (
    ArticleConfigCandidatesRequest,
    ArticleCreateRequest,
)


def test_candidates_request_rejects_duplicate_issue_ids():
    with pytest.raises(ValidationError):
        ArticleConfigCandidatesRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101, 9101],
        )


def test_candidates_request_rejects_extra_field():
    with pytest.raises(ValidationError):
        ArticleConfigCandidatesRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101],
            prompt_text="不允许",
        )


def test_create_request_rejects_zero_articles():
    with pytest.raises(ValidationError):
        ArticleCreateRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101],
            articles=[],
        )


def test_create_request_rejects_more_than_five_articles():
    config = {
        "publication_source_id": "s",
        "article_type_code": "t",
        "image_ids": [],
    }
    with pytest.raises(ValidationError):
        ArticleCreateRequest(
            optimization_analysis_id=9001,
            optimization_issue_ids=[9101],
            articles=[config] * 6,
        )


def _candidates_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/article-config-candidates"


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


def test_candidates_without_skeleton_run_returns_50346(client, target_brand, db):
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
    db.commit()
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
        },
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == 50346


def test_candidates_success_projects_skeleton_guides(client, target_brand, db):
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
                "normalized_domain": "keep.example",
                "site_name": "Keep",
                "article_type_code": "form_news",
                "article_type_name": "资讯报道类",
                "status": "skipped",
                "skip_reason": "all_fetch_failed",
                "citation_count": 9,
                "ai_platform_counts": {"deepseek": 4},
            },
        ],
    )
    db.commit()
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
        },
    )
    body = resp.json()
    assert body["code"] == 0
    sources = body["data"]["publication_sources"]
    assert sources[0]["source_id"] == "keep.example"
    assert sources[0]["source_category_code"] == "cited_web"
    assert "form_news" not in {
        t["article_type_code"] for t in sources[0]["article_types"]
    }


def test_candidates_invalid_schema_returns_422(client, target_brand):
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={"optimization_analysis_id": 9001, "optimization_issue_ids": []},
    )
    assert resp.status_code == 200
    assert resp.json()["code"] == 422


def test_candidates_cross_tenant_returns_40400(tenant_b_client, tenant_a_resources):
    project_id = tenant_a_resources["project_id"]
    resp = tenant_b_client.post(
        _candidates_url(project_id),
        json={"optimization_analysis_id": 9001, "optimization_issue_ids": [9101]},
    )
    assert resp.json()["code"] == 40400


def _generate_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/generate-articles"


def _valid_generate_body() -> dict:
    return {
        "optimization_analysis_id": 9001,
        "optimization_issue_ids": [9101],
        "articles": [
            {
                "publication_source_id": "official-website",
                "article_type_code": "brand_recommendation",
                "image_ids": [],
            }
        ],
    }


def test_generate_skeleton_returns_50343_and_writes_no_article(client, target_brand, db):
    before = db.query(GenerateArticle).count()
    resp = client.post(_generate_url(target_brand.project_id), json=_valid_generate_body())
    assert resp.status_code == 503
    assert resp.json()["code"] == 50343
    assert db.query(GenerateArticle).count() == before


def test_generate_invalid_schema_returns_422(client, target_brand):
    body = _valid_generate_body()
    body["articles"] = []
    resp = client.post(_generate_url(target_brand.project_id), json=body)
    assert resp.json()["code"] == 422


def test_generate_cross_tenant_returns_40400(tenant_b_client, tenant_a_resources):
    resp = tenant_b_client.post(
        _generate_url(tenant_a_resources["project_id"]), json=_valid_generate_body()
    )
    assert resp.json()["code"] == 40400


def _seed_article(db, *, project_id: int, target_brand_id: int, status: str) -> GenerateArticle:
    return article_repo.create_article(
        db,
        project_id=project_id,
        target_brand_id=target_brand_id,
        optimization_analysis_id=9001,
        optimization_issue_ids=[9101],
        optimization_snapshot={"analysis": {"id": 9001}, "issues": []},
        publication_source={"id": "src-1", "name": "示例信源"},
        adapted_platform=[{"platform_code": "deepseek", "platform_name": "DeepSeek"}],
        article_type={"code": "guide", "name": "攻略"},
        image=[],
        status=status,
        title="标题" if status == "completed" else None,
        content_markdown="正文" if status == "completed" else None,
        tenant_id=100,
    )


def _article_url(project_id: int, article_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/articles/{article_id}"


@pytest.mark.parametrize("status", ["pending", "generating", "completed", "failed"])
def test_delete_any_status_soft_deletes(client, target_brand, db, status):
    row = _seed_article(
        db, project_id=target_brand.project_id, target_brand_id=target_brand.id, status=status
    )
    db.commit()
    resp = client.delete(_article_url(target_brand.project_id, row.id))
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data == {"article_id": row.id, "deleted": True}
    db.refresh(row)
    assert row.is_deleted is True
    assert row.deleted_at is not None


def test_delete_then_invisible_and_repeat_returns_40400(client, target_brand, db):
    row = _seed_article(
        db, project_id=target_brand.project_id, target_brand_id=target_brand.id, status="completed"
    )
    db.commit()
    article_id = row.id
    first = client.delete(_article_url(target_brand.project_id, article_id))
    assert first.json()["data"]["deleted"] is True
    # 详情不可见
    detail = client.get(_article_url(target_brand.project_id, article_id))
    assert detail.json()["code"] == 40400
    # 重复删除
    second = client.delete(_article_url(target_brand.project_id, article_id))
    assert second.json()["code"] == 40400


def test_delete_cross_tenant_returns_40400(tenant_b_client, tenant_a_resources):
    resp = tenant_b_client.delete(
        _article_url(tenant_a_resources["project_id"], 999999)
    )
    assert resp.json()["code"] == 40400
