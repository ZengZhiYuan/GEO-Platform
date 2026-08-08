"""生成文章工作台创作闭环 API（候选/生成骨架 + 删除）契约测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.timezone import now_store
from app.geo_generate.models import GenerateArticle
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


def test_candidates_skeleton_returns_50342(client, target_brand):
    resp = client.post(
        _candidates_url(target_brand.project_id),
        json={"optimization_analysis_id": 9001, "optimization_issue_ids": [9101]},
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == 50342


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
