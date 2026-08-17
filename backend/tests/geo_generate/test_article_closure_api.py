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
    SkeletonTask,
)
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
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
    for guide in guides:
        combo_tasks = tasks_repo.insert_combo_tasks(
            db,
            [
                {
                    "run_id": run.id,
                    "tenant_id": tenant_id,
                    "kind": "combo",
                    "normalized_domain": guide["normalized_domain"],
                    "site_name": guide.get("site_name") or guide["normalized_domain"],
                    "article_type_code": guide["article_type_code"],
                    "article_type_name": guide.get("article_type_name")
                    or guide["article_type_code"],
                    "input_snapshot": {"urls": []},
                    "status": "succeeded",
                }
            ],
        )
        db.add(
            SkeletonArticleGuide(
                skeleton_task_id=combo_tasks[0].id,
                run_id=run.id,
                tenant_id=tenant_id,
                **{
                    key: value
                    for key, value in guide.items()
                    if key
                    not in {
                        "normalized_domain",
                        "site_name",
                        "article_type_code",
                        "article_type_name",
                    }
                },
            )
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


def _seed_valid_generation_selection(db, target_brand):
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
            }
        ],
    )
    return analysis, issue


def _article_count(db) -> int:
    db.expire_all()
    return db.query(GenerateArticle).count()


def test_generate_creates_pending_articles_and_dispatches(
    client, target_brand, db, monkeypatch
):
    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: sent.append(article_id),
    )
    db.commit()

    response = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                }
            ],
        },
    )

    assert response.json()["code"] == 0
    item = response.json()["data"]["items"][0]
    assert item["status"] == "pending"
    assert sent == [item["id"]]
    row = article_repo.get_by_id(db, item["id"])
    assert row is not None
    assert row.optimization_snapshot["analysis"]["id"] == analysis.id
    assert "reason_prompt" not in str(row.optimization_snapshot)
    assert row.publication_source["source_id"] == "keep.example"
    assert row.article_type["article_type_code"] == "form_howto"


def test_generate_rejects_stale_succeeded_analysis(client, target_brand, db, monkeypatch):
    stale, issue = _seed_valid_generation_selection(db, target_brand)
    _seed_analysis_with_issue(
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
        prompt_id=99,
    )
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": stale.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                }
            ],
        },
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == 40946
    assert _article_count(db) == before


def test_generate_rejects_issue_from_other_analysis(client, target_brand, db, monkeypatch):
    analysis_a, _issue_a = _seed_valid_generation_selection(db, target_brand)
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
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis_a.id,
            "optimization_issue_ids": [issue_b.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                }
            ],
        },
    )
    assert resp.json()["code"] == 40400
    assert _article_count(db) == before


def test_generate_rejects_unknown_source(client, target_brand, db, monkeypatch):
    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "missing.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                }
            ],
        },
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == 40947
    assert _article_count(db) == before


def test_generate_rejects_type_not_on_source(client, target_brand, db, monkeypatch):
    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_news",
                    "image_ids": [],
                }
            ],
        },
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == 40947
    assert _article_count(db) == before


def test_generate_rejects_missing_image(client, target_brand, db, monkeypatch):
    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [999999],
                }
            ],
        },
    )
    assert resp.json()["code"] == 40400
    assert _article_count(db) == before


def test_generate_rejects_soft_deleted_image(client, target_brand, db, monkeypatch):
    from app.geo_generate.repositories import images as image_repo

    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    image = image_repo.create_image(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=None,
        file_name="gone.png",
        oss_id="oss-gone",
    )
    image_repo.soft_delete_image(db, image)
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [image.id],
                }
            ],
        },
    )
    assert resp.json()["code"] == 40400
    assert _article_count(db) == before


def test_generate_rejects_cross_brand_image(client, target_brand, db, monkeypatch):
    from app.geo_generate.repositories import images as image_repo
    from app.geo_monitoring.models import Brand

    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    competitor = Brand(
        project_id=target_brand.project_id,
        brand_name="竞品",
        brand_type="competitor",
        status="active",
        tenant_id=target_brand.tenant_id,
    )
    db.add(competitor)
    db.flush()
    image = image_repo.create_image(
        db,
        project_id=target_brand.project_id,
        brand_id=competitor.id,
        group_id=None,
        file_name="comp.png",
        oss_id="oss-comp",
    )
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [image.id],
                }
            ],
        },
    )
    assert resp.json()["code"] == 40400
    assert _article_count(db) == before


def test_generate_broker_unavailable_writes_no_article(
    client, target_brand, db, monkeypatch
):
    from app.core.exceptions import BusinessException

    analysis, issue = _seed_valid_generation_selection(db, target_brand)

    def _raise_unavailable() -> None:
        raise BusinessException(
            message="生成分发器不可用", code=50343, status_code=503
        )

    monkeypatch.setattr(
        "app.geo_generate.services.articles.ensure_generation_broker_available",
        _raise_unavailable,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                }
            ],
        },
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == 50343
    assert _article_count(db) == before


def test_generate_rejects_when_no_need_platforms(client, target_brand, db, monkeypatch):
    analysis, issue = _seed_analysis_with_issue(
        db,
        project_id=target_brand.project_id,
        tenant_id=target_brand.tenant_id,
        platforms=[
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "needs_optimization": False,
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
                "ai_platform_counts": {"deepseek": 2},
            }
        ],
    )
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()
    before = _article_count(db)

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                }
            ],
        },
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == 40947
    assert _article_count(db) == before


def test_generate_duplicate_configs_create_two_articles(
    client, target_brand, db, monkeypatch
):
    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: sent.append(article_id),
    )
    db.commit()
    before = _article_count(db)
    config = {
        "publication_source_id": "keep.example",
        "article_type_code": "form_howto",
        "image_ids": [],
    }

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [config, config],
        },
    )
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 2
    assert len({item["id"] for item in body["data"]["items"]}) == 2
    assert _article_count(db) == before + 2
    assert sent == [item["id"] for item in body["data"]["items"]]


def test_generate_image_snapshot_preserves_request_order(
    client, target_brand, db, monkeypatch
):
    from app.geo_generate.repositories import image_groups as image_group_repo
    from app.geo_generate.repositories import images as image_repo

    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    group = image_group_repo.create_group(
        db, project_id=target_brand.project_id, name="产品图"
    )
    image_b = image_repo.create_image(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=group.id,
        file_name="b.png",
        oss_id="oss-b",
    )
    image_a = image_repo.create_image(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=group.id,
        file_name="a.png",
        oss_id="oss-a",
    )
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: None,
    )
    db.commit()

    resp = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [image_a.id, image_b.id],
                }
            ],
        },
    )
    assert resp.json()["code"] == 0
    row = article_repo.get_by_id(db, resp.json()["data"]["items"][0]["id"])
    assert row is not None
    assert row.image == [
        {
            "id": image_a.id,
            "oss_id": image_a.oss_id,
            "file_name": image_a.file_name,
            "group_id": group.id,
            "group_name": group.name,
        },
        {
            "id": image_b.id,
            "oss_id": image_b.oss_id,
            "file_name": image_b.file_name,
            "group_id": group.id,
            "group_name": group.name,
        },
    ]


def test_generate_marks_only_failed_dispatch_item_failed(db, target_brand):
    from app.geo_generate.schemas.articles import ArticleCreateRequest
    from app.geo_generate.services import articles as article_service

    analysis, issue = _seed_valid_generation_selection(db, target_brand)
    db.commit()
    calls = 0

    def dispatch(article_id: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("SENSITIVE_BROKER_DETAIL")

    result = article_service.create_generated_articles(
        db,
        project_id=target_brand.project_id,
        payload=ArticleCreateRequest(
            optimization_analysis_id=analysis.id,
            optimization_issue_ids=[issue.id],
            articles=[
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                },
                {
                    "publication_source_id": "keep.example",
                    "article_type_code": "form_howto",
                    "image_ids": [],
                },
            ],
        ),
        dispatch=dispatch,
    )
    assert [item.status for item in result.items] == ["pending", "failed"]
    db.expire_all()
    rows = (
        db.query(GenerateArticle)
        .filter(GenerateArticle.id.in_([item.id for item in result.items]))
        .order_by(GenerateArticle.id.asc())
        .all()
    )
    assert rows[0].status == "pending"
    assert rows[1].status == "failed"
    assert rows[1].error_summary is not None
    assert rows[1].error_summary["message"] == "文章生成任务投递失败"
    assert rows[1].error_summary["stage"] == "dispatch"
    assert rows[1].error_summary["exc_type"] == "RuntimeError"
    assert "SENSITIVE_BROKER_DETAIL" not in rows[1].error_summary["message"]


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
