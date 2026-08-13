"""生成文章工作台查询与编辑 API 契约测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.core.timezone import now_store
from app.geo_generate.articles.models import GenerateArticle
from app.geo_generate.assets.models import KbImage, KbImageGroup
from app.geo_generate.optimization.models import OptimizationAnalysis, OptimizationIssue
from app.geo_generate.articles import repo as article_repo
from app.geo_generate.assets import repo_images as image_repo
from app.geo_monitoring.models import Brand


def _issues_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/optimization-issues"


def _articles_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/articles"


def _article_url(project_id: int, article_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/articles/{article_id}"


def _create_article(
    db,
    *,
    project_id: int,
    target_brand_id: int,
    title: str | None,
    status: str = "pending",
    created_at: datetime | None = None,
    is_deleted: bool = False,
    content_markdown: str | None = None,
    optimization_analysis_id: int = 9001,
    optimization_issue_ids: list[int] | None = None,
    optimization_snapshot: dict | None = None,
    publication_source: dict | None = None,
    article_type: dict | None = None,
    image: list | None = None,
    error_summary: dict | None = None,
    generation_started_at: datetime | None = None,
    generation_completed_at: datetime | None = None,
    tenant_id: int = 100,
) -> GenerateArticle:
    fields = dict(
        project_id=project_id,
        target_brand_id=target_brand_id,
        optimization_analysis_id=optimization_analysis_id,
        optimization_issue_ids=optimization_issue_ids or [101],
        optimization_snapshot=optimization_snapshot
        if optimization_snapshot is not None
        else {"analysis": {"id": 9001}, "issues": []},
        publication_source=publication_source
        if publication_source is not None
        else {"id": "src-1", "name": "示例信源"},
        adapted_platform=[{"platform_code": "deepseek", "platform_name": "DeepSeek"}],
        article_type=article_type
        if article_type is not None
        else {"code": "guide", "name": "攻略"},
        image=image if image is not None else [],
        status=status,
        title=title,
        content_markdown=content_markdown,
        error_summary=error_summary,
        generation_started_at=generation_started_at,
        generation_completed_at=generation_completed_at,
        tenant_id=tenant_id,
    )
    if created_at is not None:
        fields["created_at"] = created_at
        fields["updated_at"] = created_at
    row = article_repo.create_article(db, **fields)
    if is_deleted:
        article_repo.soft_delete_article(db, row)
    return row


def _platform(
    *,
    code: str,
    name: str,
    needs_optimization: bool,
) -> dict:
    return {
        "platform_code": code,
        "platform_name": name,
        "evaluation_type": "mention_rate",
        "evaluation_status": "evaluated",
        "valid_sample_count": 10,
        "excluded_sample_count": 0,
        "needs_optimization": needs_optimization,
        "exclusion_reason": None,
        "metrics": {"mention_rate": "0.4000" if needs_optimization else "0.8000"},
    }


def _create_analysis(
    db,
    *,
    project_id: int,
    target_brand_id: int,
    period_end: datetime,
    monitor_run_ids: list[int],
    status: str = "succeeded",
    completed_at: datetime | None = None,
    tenant_id: int = 100,
) -> OptimizationAnalysis:
    period_start = period_end - timedelta(days=7)
    row = OptimizationAnalysis(
        project_id=project_id,
        target_brand_id=target_brand_id,
        period_start=period_start,
        period_end=period_end,
        monitor_run_ids=monitor_run_ids,
        status=status,
        started_at=period_end,
        completed_at=completed_at if completed_at is not None else period_end,
        tenant_id=tenant_id,
    )
    db.add(row)
    db.flush()
    return row


def _create_issue(
    db,
    *,
    analysis_id: int,
    project_id: int,
    prompt_id: int,
    platform_results: list[dict],
    tenant_id: int = 100,
) -> OptimizationIssue:
    row = OptimizationIssue(
        analysis_id=analysis_id,
        project_id=project_id,
        prompt_id=prompt_id,
        prompt_text=f"问题 Prompt {prompt_id}",
        prompt_type="category_recommendation",
        prompt_type_label="品类推荐",
        core_keyword_id=21,
        core_keyword="亲子游",
        contains_brand=False,
        platform_results=platform_results,
        reason_prompt={"system": "s", "user": "u"},
        optimization_reason="需要补充权威信源",
        priority="high",
        analyzed_at=now_store(),
        tenant_id=tenant_id,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def succeeded_analysis_with_issues(db, target_brand):
    """一个 succeeded 批次 + 2 条问题（platform_results 含 true/false）。"""
    end = now_store()
    analysis = _create_analysis(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        period_end=end,
        monitor_run_ids=[1001, 1002],
    )
    issue_a = _create_issue(
        db,
        analysis_id=analysis.id,
        project_id=target_brand.project_id,
        prompt_id=301,
        platform_results=[
            _platform(code="deepseek", name="DeepSeek", needs_optimization=True),
            _platform(code="doubao", name="豆包", needs_optimization=False),
        ],
    )
    issue_b = _create_issue(
        db,
        analysis_id=analysis.id,
        project_id=target_brand.project_id,
        prompt_id=302,
        platform_results=[
            _platform(code="wenxin", name="文心一言", needs_optimization=True),
            _platform(code="kimi", name="Kimi", needs_optimization=False),
        ],
    )
    db.commit()
    db.refresh(analysis)
    db.refresh(issue_a)
    db.refresh(issue_b)
    return analysis, [issue_a, issue_b]


def test_optimization_issues_cold_start_returns_pending(client, target_brand, monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.optimization_analysis.analyze_optimization_analysis.send",
        lambda analysis_id: sent.append(analysis_id),
    )
    response = client.get(_issues_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["analysis"] is None
    assert data["issues"] == []
    assert data["total"] == 0
    assert data["analysis_run_status"] == "pending"
    assert len(sent) == 1

    response2 = client.get(_issues_url(target_brand.project_id))
    data2 = response2.json()["data"]
    assert data2["analysis_run_status"] == "pending"
    assert len(sent) == 1


def test_optimization_issues_returns_latest_batch_and_derives_platforms(
    client, succeeded_analysis_with_issues, target_brand
):
    analysis, issues = succeeded_analysis_with_issues
    response = client.get(_issues_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]

    assert data["analysis"]["id"] == analysis.id
    assert data["analysis"]["monitor_run_ids"] == [1001, 1002]
    assert data["analysis"]["analyzed_range_count"] == 2
    assert data["analysis_run_status"] == "succeeded"
    assert data["total"] == 2
    assert len(data["issues"]) == 2
    assert [item["id"] for item in data["issues"]] == [issues[0].id, issues[1].id]

    first = data["issues"][0]
    assert first["optimization_platforms"] == [
        {"platform_code": "deepseek", "platform_name": "DeepSeek"}
    ]
    second = data["issues"][1]
    assert second["optimization_platforms"] == [
        {"platform_code": "wenxin", "platform_name": "文心一言"}
    ]

    for item in data["issues"]:
        assert "platform_results" not in item
        assert "reason_prompt" not in item
        assert item["prompt_type"] == "category_recommendation"
        assert item["prompt_type_label"] == "品类推荐"
        assert item["priority"] == "high"
        assert item["optimization_reason"]


def test_optimization_issues_prefers_newer_succeeded_batch(client, db, target_brand):
    older_end = now_store() - timedelta(days=14)
    newer_end = now_store() - timedelta(days=7)

    older = _create_analysis(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        period_end=older_end,
        monitor_run_ids=[1],
    )
    _create_issue(
        db,
        analysis_id=older.id,
        project_id=target_brand.project_id,
        prompt_id=401,
        platform_results=[
            _platform(code="deepseek", name="DeepSeek", needs_optimization=True),
        ],
    )
    newer = _create_analysis(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        period_end=newer_end,
        monitor_run_ids=[2, 3],
        completed_at=newer_end + timedelta(minutes=1),
    )
    newer_issue = _create_issue(
        db,
        analysis_id=newer.id,
        project_id=target_brand.project_id,
        prompt_id=402,
        platform_results=[
            _platform(code="doubao", name="豆包", needs_optimization=True),
        ],
    )
    db.commit()

    response = client.get(_issues_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["analysis"]["id"] == newer.id
    assert data["analysis"]["analyzed_range_count"] == 2
    assert data["analysis_run_status"] == "succeeded"
    assert data["total"] == 1
    assert len(data["issues"]) == 1
    assert data["issues"][0]["id"] == newer_issue.id
    assert data["issues"][0]["optimization_platforms"] == [
        {"platform_code": "doubao", "platform_name": "豆包"}
    ]


@pytest.fixture
def sample_articles(db, target_brand):
    """多状态文章 + 一条软删，created_at/updated_at 可区分排序。"""
    base = now_store()
    oldest = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="杭州亲子游全攻略",
        status="completed",
        content_markdown="# 正文不应出现在列表",
        created_at=base - timedelta(hours=3),
    )
    middle = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="美食指南草稿",
        status="pending",
        created_at=base - timedelta(hours=2),
    )
    newest = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title=None,
        status="generating",
        created_at=base - timedelta(hours=1),
    )
    deleted = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="已软删文章",
        status="failed",
        created_at=base,
        is_deleted=True,
    )
    db.commit()
    for row in (oldest, middle, newest, deleted):
        db.refresh(row)
    return {
        "oldest": oldest,
        "middle": middle,
        "newest": newest,
        "deleted": deleted,
    }


def test_list_articles_default_excludes_soft_deleted_and_orders_by_updated_desc(
    client, sample_articles, target_brand
):
    response = client.get(_articles_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total"] == 3
    assert data["page"] == 1
    assert data["page_size"] == 10
    ids = [item["id"] for item in data["items"]]
    assert ids == [
        sample_articles["newest"].id,
        sample_articles["middle"].id,
        sample_articles["oldest"].id,
    ]
    assert sample_articles["deleted"].id not in ids


def test_list_articles_orders_by_updated_at_desc_after_edit(
    client, db, target_brand
):
    """created_at 更早但最近编辑的文章按 updated_at 倒序置顶。"""
    base = now_store()
    created_first = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="创建较早",
        status="completed",
        content_markdown="# 旧正文",
        created_at=base - timedelta(hours=2),
    )
    created_later = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="创建较晚",
        status="completed",
        content_markdown="# 新正文",
        created_at=base - timedelta(hours=1),
    )
    db.commit()
    db.refresh(created_later)

    # 编辑较早创建的文章：updated_at 刷到最新，created_at 不变
    response = client.put(
        _article_url(target_brand.project_id, created_first.id),
        json={"title": "创建较早", "content_markdown": "# 编辑后的正文"},
    )
    assert response.json()["code"] == 0
    db.refresh(created_first)
    assert created_first.updated_at > created_later.updated_at

    body = client.get(_articles_url(target_brand.project_id)).json()
    ids = [item["id"] for item in body["data"]["items"]]
    assert ids[0] == created_first.id
    assert ids[1] == created_later.id


def test_list_articles_status_filter_completed(
    client, sample_articles, target_brand
):
    response = client.get(
        _articles_url(target_brand.project_id),
        params={"status": "completed"},
    )
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["id"] == sample_articles["oldest"].id
    assert data["items"][0]["status"] == "completed"
    assert data["items"][0]["title"] == "杭州亲子游全攻略"


def test_list_articles_keyword_contains_and_blank_keyword_no_filter(
    client, sample_articles, target_brand
):
    matched = client.get(
        _articles_url(target_brand.project_id),
        params={"keyword": "亲子"},
    ).json()
    assert matched["code"] == 0
    assert matched["data"]["total"] == 1
    assert matched["data"]["items"][0]["id"] == sample_articles["oldest"].id

    blank = client.get(
        _articles_url(target_brand.project_id),
        params={"keyword": "   "},
    ).json()
    assert blank["code"] == 0
    assert blank["data"]["total"] == 3


def test_list_articles_items_omit_heavy_fields(
    client, sample_articles, target_brand
):
    response = client.get(_articles_url(target_brand.project_id))
    body = response.json()
    assert body["code"] == 0
    for item in body["data"]["items"]:
        assert "content_markdown" not in item
        assert "optimization_snapshot" not in item
        assert "article_type" not in item
        assert "image" not in item
        assert "publication_source" in item
        assert "adapted_platform" in item
        assert "created_at" in item
        assert "updated_at" in item


def test_get_article_detail_returns_edit_fields_only(
    client, db, target_brand
):
    started = now_store() - timedelta(minutes=10)
    completed = now_store() - timedelta(minutes=5)
    snapshot = {
        "analysis": {"id": 9001, "period_end": "2026-08-01T00:00:00"},
        "issues": [
            {
                "id": 101,
                "prompt_text": "亲子游推荐",
                "optimization_platforms": [
                    {"platform_code": "deepseek", "platform_name": "DeepSeek"}
                ],
            }
        ],
    }
    img1 = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="one.webp",
        oss_id="OSS-ONE",
    )
    img2 = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="two.webp",
        oss_id="OSS-TWO",
    )
    db.add_all([img1, img2])
    db.flush()
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="杭州亲子游全攻略",
        status="completed",
        content_markdown="# 杭州亲子游\n\n正文内容",
        optimization_analysis_id=9001,
        optimization_issue_ids=[101, 102],
        optimization_snapshot=snapshot,
        publication_source={"id": "src-1", "name": "示例信源"},
        article_type={"code": "guide", "name": "攻略"},
        image=[{"id": img2.id}, {"id": img1.id}],
        generation_started_at=started,
        generation_completed_at=completed,
    )
    db.commit()
    db.refresh(article)

    response = client.get(_article_url(target_brand.project_id, article.id))
    body = response.json()
    assert body["code"] == 0
    data = body["data"]

    assert data["id"] == article.id
    assert data["title"] == "杭州亲子游全攻略"
    assert data["status"] == "completed"
    assert data["content_markdown"] == "# 杭州亲子游\n\n正文内容"
    assert data["updated_at"] is not None
    assert data["oss_ids"] == ["OSS-TWO", "OSS-ONE"]
    # 详情仅服务编辑回显；完整 image 与选题/配置快照不在此暴露
    for absent in (
        "publication_source",
        "adapted_platform",
        "article_type",
        "image",
        "optimization_analysis_id",
        "optimization_issue_ids",
        "optimization_snapshot",
        "error_message",
        "error_summary",
        "generation_started_at",
        "generation_completed_at",
        "created_at",
        "reason_prompt",
    ):
        assert absent not in data


def test_get_article_detail_oss_ids_skips_soft_deleted(client, db, target_brand):
    alive = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="alive.webp",
        oss_id="OSS-ALIVE",
    )
    doomed = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="doomed.webp",
        oss_id="OSS-DOOMED",
    )
    db.add_all([alive, doomed])
    db.flush()
    image_repo.soft_delete_image(db, doomed)
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="部分失效配图",
        status="completed",
        content_markdown="# body",
        image=[{"id": doomed.id}, {"id": alive.id}],
    )
    db.commit()
    db.refresh(article)

    data = client.get(_article_url(target_brand.project_id, article.id)).json()["data"]
    assert data["oss_ids"] == ["OSS-ALIVE"]


def test_put_article_content_echoes_oss_ids(client, db, target_brand):
    image = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="echo.webp",
        oss_id="OSS-ECHO",
    )
    db.add(image)
    db.flush()
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="旧标题",
        status="completed",
        content_markdown="# 旧",
        image=[{"id": image.id}],
    )
    db.commit()
    db.refresh(article)

    data = client.put(
        _article_url(target_brand.project_id, article.id),
        json={"title": "新标题", "content_markdown": "# 新正文"},
    ).json()["data"]
    assert data["oss_ids"] == ["OSS-ECHO"]


def test_put_article_rejects_oss_ids_in_body(client, db, target_brand):
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="forbid",
        status="completed",
        content_markdown="# body",
    )
    db.commit()
    db.refresh(article)

    body = client.put(
        _article_url(target_brand.project_id, article.id),
        json={
            "title": "标题",
            "content_markdown": "# ok",
            "oss_ids": ["OSS-SHOULD-FAIL"],
        },
    ).json()
    assert body["code"] == 422


def test_get_article_detail_rejects_unknown_or_cross_project(
    client, db, target_brand, project_a
):
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="跨项目探测",
        status="completed",
        content_markdown="# body",
    )
    db.commit()
    db.refresh(article)
    assert project_a.id != target_brand.project_id

    missing = client.get(_article_url(target_brand.project_id, 999999)).json()
    assert missing["code"] == 40400

    cross = client.get(_article_url(project_a.id, article.id)).json()
    assert cross["code"] == 40400


def test_put_article_content_updates_completed_and_keeps_status(
    client, db, target_brand
):
    snapshot = {"analysis": {"id": 9001}, "issues": [{"id": 101}]}
    publication = {"id": "src-keep", "name": "不可变信源"}
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="旧标题",
        status="completed",
        content_markdown="# 旧正文",
        optimization_snapshot=snapshot,
        publication_source=publication,
    )
    db.commit()
    db.refresh(article)
    before_updated_at = article.updated_at

    response = client.put(
        _article_url(target_brand.project_id, article.id),
        json={
            "title": "杭州亲子游全攻略",
            "content_markdown": "# 杭州亲子游全攻略\n\n新正文",
        },
    )
    body = response.json()
    assert response.status_code == 200
    assert body["code"] == 0
    data = body["data"]
    assert data["id"] == article.id
    assert data["title"] == "杭州亲子游全攻略"
    assert data["content_markdown"] == "# 杭州亲子游全攻略\n\n新正文"
    assert data["status"] == "completed"
    assert data["updated_at"] is not None
    assert set(data.keys()) == {
        "id",
        "title",
        "content_markdown",
        "status",
        "updated_at",
        "oss_ids",
    }
    assert data["oss_ids"] == []

    db.refresh(article)
    assert article.title == "杭州亲子游全攻略"
    assert article.content_markdown == "# 杭州亲子游全攻略\n\n新正文"
    assert article.status == "completed"
    assert article.updated_at > before_updated_at


@pytest.mark.parametrize("status", ["pending", "generating", "failed"])
def test_put_article_content_rejects_non_completed(
    client, db, target_brand, status
):
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="不可保存",
        status=status,
        content_markdown="# draft",
    )
    db.commit()
    db.refresh(article)

    response = client.put(
        _article_url(target_brand.project_id, article.id),
        json={"title": "新标题", "content_markdown": "# 新正文"},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40944
    assert "不可编辑保存" in body["message"]


def test_put_article_content_validation_rejects_empty_and_extra_fields(
    client, db, target_brand
):
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="校验目标",
        status="completed",
        content_markdown="# body",
    )
    db.commit()
    db.refresh(article)
    url = _article_url(target_brand.project_id, article.id)

    empty_title = client.put(
        url, json={"title": "   ", "content_markdown": "# ok"}
    )
    assert empty_title.status_code == 200
    assert empty_title.json()["code"] == 422

    empty_body = client.put(
        url, json={"title": "标题", "content_markdown": "   "}
    )
    assert empty_body.status_code == 200
    assert empty_body.json()["code"] == 422

    extra = client.put(
        url,
        json={
            "title": "标题",
            "content_markdown": "# ok",
            "status": "failed",
        },
    )
    assert extra.status_code == 200
    assert extra.json()["code"] == 422


def test_put_article_content_rejects_unknown_or_cross_project(
    client, db, target_brand, project_a
):
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="跨项目探测",
        status="completed",
        content_markdown="# body",
    )
    db.commit()
    db.refresh(article)
    payload = {"title": "不应写入", "content_markdown": "# 不应写入"}

    missing = client.put(
        _article_url(target_brand.project_id, 999999), json=payload
    ).json()
    assert missing["code"] == 40400

    cross_project = client.put(
        _article_url(project_a.id, article.id), json=payload
    ).json()
    assert cross_project["code"] == 40400


def test_article_workbench_apis_reject_cross_tenant(
    db, target_brand, tenant_b_client
):
    """租户 B 访问租户 A 项目上 4 个工作台接口均 40400，不泄露存在性。"""
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="跨租户探测",
        status="completed",
        content_markdown="# body",
    )
    db.commit()
    db.refresh(article)
    project_id = target_brand.project_id
    payload = {"title": "不应写入", "content_markdown": "# 不应写入"}

    issues = tenant_b_client.get(_issues_url(project_id)).json()
    assert issues["code"] == 40400

    listed = tenant_b_client.get(_articles_url(project_id)).json()
    assert listed["code"] == 40400

    detail = tenant_b_client.get(
        _article_url(project_id, article.id)
    ).json()
    assert detail["code"] == 40400

    saved = tenant_b_client.put(
        _article_url(project_id, article.id), json=payload
    ).json()
    assert saved["code"] == 40400


def test_put_article_content_does_not_mutate_snapshots(
    client, db, target_brand
):
    snapshot = {
        "analysis": {"id": 9001},
        "issues": [{"id": 101, "prompt_text": "亲子游"}],
    }
    publication = {"id": "src-1", "name": "示例信源"}
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="旧标题",
        status="completed",
        content_markdown="# 旧",
        optimization_snapshot=snapshot,
        publication_source=publication,
    )
    db.commit()
    db.refresh(article)

    response = client.put(
        _article_url(target_brand.project_id, article.id),
        json={
            "title": "新标题",
            "content_markdown": "# 新正文",
        },
    )
    body = response.json()
    assert body["code"] == 0
    assert set(body["data"].keys()) == {
        "id",
        "title",
        "content_markdown",
        "status",
        "updated_at",
        "oss_ids",
    }
    assert "optimization_snapshot" not in body["data"]
    assert "publication_source" not in body["data"]
    assert "image" not in body["data"]

    db.refresh(article)
    assert article.optimization_snapshot == snapshot
    assert article.publication_source == publication


def test_put_saves_md_placeholders_into_oss_ids(client, db, target_brand):
    group = KbImageGroup(
        project_id=target_brand.project_id,
        name="正文插图组",
        sort_order=0,
    )
    db.add(group)
    db.flush()
    legacy = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="legacy.webp",
        oss_id="OSS-MD-LEGACY",
    )
    inserted = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=group.id,
        file_name="inserted.webp",
        oss_id="OSS-MD-INSERTED",
    )
    db.add_all([legacy, inserted])
    db.flush()
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="旧标题",
        status="completed",
        content_markdown="# 旧正文",
        image=[{"id": legacy.id}],
    )
    db.commit()
    db.refresh(article)
    db.refresh(inserted)

    data = client.put(
        _article_url(target_brand.project_id, article.id),
        json={
            "title": "新标题",
            "content_markdown": f"正文 ![OssImage](oss://{inserted.oss_id}) 结尾",
        },
    ).json()["data"]
    assert data["oss_ids"] == [inserted.oss_id, legacy.oss_id]

    db.refresh(article)
    assert [item["id"] for item in article.image] == [inserted.id, legacy.id]
    first = article.image[0]
    assert set(first.keys()) == {"id", "oss_id", "file_name", "group_id", "group_name"}
    assert first["id"] == inserted.id
    assert first["oss_id"] == inserted.oss_id
    assert first["file_name"] == "inserted.webp"
    assert first["group_id"] == group.id
    assert first["group_name"] == group.name


def test_put_skips_illegal_oss_id_in_markdown(client, db, target_brand):
    competitor = Brand(
        project_id=target_brand.project_id,
        brand_name="竞品越权用",
        brand_type="competitor",
        status="active",
        tenant_id=target_brand.tenant_id,
    )
    db.add(competitor)
    db.flush()
    alive = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="alive.webp",
        oss_id="OSS-MD-ALIVE",
    )
    deleted = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="deleted.webp",
        oss_id="OSS-MD-DELETED",
    )
    cross_brand = KbImage(
        project_id=target_brand.project_id,
        brand_id=competitor.id,
        file_name="cross.webp",
        oss_id="OSS-MD-CROSS",
    )
    db.add_all([alive, deleted, cross_brand])
    db.flush()
    image_repo.soft_delete_image(db, deleted)
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="标题",
        status="completed",
        content_markdown="# 旧正文",
        image=[{"id": alive.id}],
    )
    db.commit()
    db.refresh(article)

    md = (
        f"![OssImage](oss://{deleted.oss_id}) "
        f"![OssImage](oss://{cross_brand.oss_id}) "
        f"![OssImage](oss://NOT-EXIST) "
        f"![OssImage](oss://{alive.oss_id})"
    )
    body = client.put(
        _article_url(target_brand.project_id, article.id),
        json={"title": "新标题", "content_markdown": md},
    ).json()
    assert body["code"] == 0
    assert body["data"]["oss_ids"] == [alive.oss_id]

    db.refresh(article)
    assert [item["id"] for item in article.image] == [alive.id]


def test_put_without_placeholder_keeps_snapshot(client, db, target_brand):
    image = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="keep.webp",
        oss_id="OSS-MD-KEEP",
    )
    db.add(image)
    db.flush()
    snapshot = [
        {
            "id": image.id,
            "oss_id": image.oss_id,
            "file_name": "keep.webp",
            "group_id": None,
            "group_name": None,
        }
    ]
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="旧标题",
        status="completed",
        content_markdown="# 旧正文",
        image=snapshot,
    )
    db.commit()
    db.refresh(article)
    before_snapshot = list(article.image)

    data = client.put(
        _article_url(target_brand.project_id, article.id),
        json={"title": "新标题", "content_markdown": "# 纯文本正文"},
    ).json()["data"]
    assert data["oss_ids"] == [image.oss_id]

    db.refresh(article)
    assert article.image == before_snapshot


def test_put_rejects_oss_ids_in_body(client, db, target_brand):
    article = _create_article(
        db,
        project_id=target_brand.project_id,
        target_brand_id=target_brand.id,
        title="forbid",
        status="completed",
        content_markdown="# body",
    )
    db.commit()
    db.refresh(article)

    body = client.put(
        _article_url(target_brand.project_id, article.id),
        json={
            "title": "标题",
            "content_markdown": "# ok",
            "oss_ids": ["OSS-SHOULD-FAIL"],
        },
    ).json()
    assert body["code"] == 422
