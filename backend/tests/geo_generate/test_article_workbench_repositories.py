from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.timezone import now_store
from app.geo_generate.articles import repo as articles
from app.geo_generate.optimization import repo_analyses as optimization_analyses, repo_issues as optimization_issues
from app.geo_generate.core.error_summary import build_error_summary


def _period(end: datetime) -> tuple[datetime, datetime]:
    return end - timedelta(days=7), end


def _issue_fields(*, analysis_id: int, project_id: int, prompt_id: int, tenant_id: int = 9):
    return dict(
        analysis_id=analysis_id,
        project_id=project_id,
        prompt_id=prompt_id,
        prompt_text="杭州亲子游怎么玩？",
        prompt_type="category_recommendation",
        prompt_type_label="品类推荐",
        contains_brand=False,
        platform_results=[],
        reason_prompt={"system": "s", "user": "u"},
        optimization_reason="需要补充权威信源",
        priority="high",
        analyzed_at=now_store(),
        tenant_id=tenant_id,
    )


def _create_succeeded_analysis(db, *, project_id: int = 1, tenant_id: int = 9):
    end = now_store()
    start, _ = _period(end)
    return optimization_analyses.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[1],
        status="succeeded",
        started_at=end,
        completed_at=end,
        tenant_id=tenant_id,
    )


def test_get_latest_succeeded_prefers_period_end_then_completed_at(db):
    t0 = now_store()
    older_end = t0 - timedelta(days=14)
    newer_end = t0 - timedelta(days=7)

    a_old, _ = _period(older_end)
    a_new, _ = _period(newer_end)

    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_old,
        period_end=older_end,
        monitor_run_ids=[1],
        status="succeeded",
        started_at=older_end,
        completed_at=older_end,
        tenant_id=9,
    )
    first_new = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_new,
        period_end=newer_end,
        monitor_run_ids=[2],
        status="succeeded",
        started_at=newer_end,
        completed_at=newer_end,
        tenant_id=9,
    )
    second_new = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_new,
        period_end=newer_end,
        monitor_run_ids=[3],
        status="succeeded",
        started_at=newer_end,
        completed_at=newer_end + timedelta(minutes=1),
        tenant_id=9,
    )
    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=a_new,
        period_end=newer_end + timedelta(days=7),
        monitor_run_ids=[],
        status="failed",
        error_summary=build_error_summary(message="boom", stage="pipeline"),
        completed_at=newer_end + timedelta(days=7),
        tenant_id=9,
    )
    db.commit()

    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=1, tenant_id=9
    )
    assert latest is not None
    assert latest.id == second_new.id
    assert latest.id != first_new.id


def test_get_latest_succeeded_returns_none_for_tenant_mismatch(db):
    end = now_store()
    start, _ = _period(end)
    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[1],
        status="succeeded",
        started_at=end,
        completed_at=end,
        tenant_id=9,
    )
    db.commit()

    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=1, tenant_id=99
    )
    assert latest is None


def test_get_latest_succeeded_returns_none_without_succeeded(db):
    end = now_store()
    start, _ = _period(end)
    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[1],
        status="failed",
        error_summary=build_error_summary(message="boom", stage="pipeline"),
        completed_at=end,
        tenant_id=9,
    )
    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[2],
        status="running",
        started_at=end,
        tenant_id=9,
    )
    db.commit()

    latest = optimization_analyses.get_latest_succeeded(
        db, project_id=1, tenant_id=9
    )
    assert latest is None


def test_get_latest_analysis_returns_newest_any_status(db):
    end = now_store()
    start, _ = _period(end)
    optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[1],
        status="failed",
        error_summary=build_error_summary(message="boom", stage="pipeline"),
        completed_at=end,
        tenant_id=9,
    )
    newer = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[],
        status="pending",
        tenant_id=9,
    )
    db.commit()

    got = optimization_analyses.get_latest_analysis(db, project_id=1, tenant_id=9)
    assert got is not None
    assert got.id == newer.id
    assert got.status == "pending"


def test_get_latest_analysis_returns_none_without_rows(db):
    assert (
        optimization_analyses.get_latest_analysis(db, project_id=1, tenant_id=9)
        is None
    )


def test_update_analysis_fields_pending_to_running(db):
    end = now_store()
    start, _ = _period(end)
    row = optimization_analyses.create_analysis(
        db,
        project_id=1,
        target_brand_id=2,
        period_start=start,
        period_end=end,
        monitor_run_ids=[],
        status="pending",
        tenant_id=9,
    )
    db.commit()

    started = end
    updated = optimization_analyses.update_analysis_fields(
        db, row, status="running", started_at=started
    )
    db.commit()
    db.refresh(updated)

    assert updated.status == "running"
    assert updated.started_at == started


def test_issue_unique_per_analysis_prompt(db):
    analysis = _create_succeeded_analysis(db)
    db.flush()
    optimization_issues.create_issue(
        db, **_issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=301)
    )
    db.flush()
    with pytest.raises(IntegrityError):
        optimization_issues.create_issue(
            db, **_issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=301)
        )
        db.flush()


def test_issue_list_by_analysis_returns_same_batch_only(db):
    a1 = _create_succeeded_analysis(db)
    a2 = _create_succeeded_analysis(db)
    db.flush()
    i1 = optimization_issues.create_issue(
        db, **_issue_fields(analysis_id=a1.id, project_id=1, prompt_id=301)
    )
    i2 = optimization_issues.create_issue(
        db, **_issue_fields(analysis_id=a1.id, project_id=1, prompt_id=302)
    )
    optimization_issues.create_issue(
        db, **_issue_fields(analysis_id=a2.id, project_id=1, prompt_id=301)
    )
    db.commit()

    rows = optimization_issues.list_by_analysis(
        db, project_id=1, analysis_id=a1.id, tenant_id=9
    )
    assert [r.id for r in rows] == [i1.id, i2.id]


def test_issue_list_by_ids_empty_returns_empty(db):
    assert (
        optimization_issues.list_by_ids(db, project_id=1, issue_ids=[], tenant_id=9)
        == []
    )


def test_issue_list_by_ids_hides_other_project(db):
    analysis = _create_succeeded_analysis(db, project_id=1)
    db.flush()
    issue = optimization_issues.create_issue(
        db, **_issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=301)
    )
    db.commit()

    assert (
        optimization_issues.list_by_ids(
            db, project_id=2, issue_ids=[issue.id], tenant_id=9
        )
        == []
    )
    rows = optimization_issues.list_by_ids(
        db, project_id=1, issue_ids=[issue.id], tenant_id=9
    )
    assert [r.id for r in rows] == [issue.id]


def test_issue_get_by_id_filters_soft_deleted_and_tenant(db):
    analysis = _create_succeeded_analysis(db)
    db.flush()
    issue = optimization_issues.create_issue(
        db, **_issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=301)
    )
    db.commit()

    assert (
        optimization_issues.get_by_id(db, issue.id, project_id=1, tenant_id=9) is not None
    )
    assert (
        optimization_issues.get_by_id(db, issue.id, project_id=1, tenant_id=99) is None
    )

    issue.is_deleted = True
    db.add(issue)
    db.commit()

    assert (
        optimization_issues.get_by_id(db, issue.id, project_id=1, tenant_id=9) is None
    )


def test_create_issues_batch(db):
    analysis = _create_succeeded_analysis(db)
    db.flush()
    created = optimization_issues.create_issues(
        db,
        [
            _issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=401),
            _issue_fields(analysis_id=analysis.id, project_id=1, prompt_id=402),
        ],
    )
    db.commit()
    assert len(created) == 2
    rows = optimization_issues.list_by_analysis(
        db, project_id=1, analysis_id=analysis.id, tenant_id=9
    )
    assert [r.prompt_id for r in rows] == [401, 402]


def _article_fields(*, project_id: int = 1, analysis_id: int = 10, title: str | None = None):
    return dict(
        project_id=project_id,
        target_brand_id=2,
        optimization_analysis_id=analysis_id,
        optimization_issue_ids=[101],
        optimization_snapshot={"analysis": {"id": analysis_id}, "issues": []},
        publication_source={"id": "todo"},
        adapted_platform=[],
        article_type={"code": "todo"},
        image=[],
        status="pending",
        title=title,
        tenant_id=9,
    )


def test_list_articles_filters_and_soft_delete(db):
    a1 = articles.create_article(db, **_article_fields(title="亲子游攻略 A"))
    a2 = articles.create_article(
        db,
        **{**_article_fields(title="美食指南 B"), "status": "completed", "content_markdown": "# hi"},
    )
    db.commit()

    rows, total = articles.list_articles(
        db, project_id=1, tenant_id=9, keyword="亲子", page=1, page_size=20
    )
    assert total == 1
    assert rows[0].id == a1.id

    articles.soft_delete_article(db, a1)
    db.commit()
    assert articles.get_by_id(db, a1.id, project_id=1, tenant_id=9) is None
    rows2, total2 = articles.list_articles(db, project_id=1, tenant_id=9)
    assert total2 == 1
    assert rows2[0].id == a2.id


def test_create_articles_batch(db):
    created = articles.create_articles(
        db,
        [
            _article_fields(analysis_id=10, title="批量文章 1"),
            _article_fields(analysis_id=10, title="批量文章 2"),
        ],
    )
    db.commit()
    assert len(created) == 2
    rows, total = articles.list_by_analysis(
        db, project_id=1, optimization_analysis_id=10, tenant_id=9
    )
    assert total == 2
    assert {r.title for r in rows} == {"批量文章 1", "批量文章 2"}


def test_list_by_analysis_filters_analysis_id(db):
    a10 = articles.create_article(db, **_article_fields(analysis_id=10, title="分析10"))
    articles.create_article(db, **_article_fields(analysis_id=20, title="分析20"))
    db.commit()

    rows, total = articles.list_by_analysis(
        db, project_id=1, optimization_analysis_id=10, tenant_id=9
    )
    assert total == 1
    assert rows[0].id == a10.id


def test_article_get_by_id_hides_other_tenant(db):
    row = articles.create_article(db, **_article_fields(title="租户隔离"))
    db.commit()

    assert articles.get_by_id(db, row.id, project_id=1, tenant_id=9) is not None
    assert articles.get_by_id(db, row.id, project_id=1, tenant_id=99) is None
    rows, total = articles.list_articles(db, project_id=1, tenant_id=99)
    assert total == 0
    assert rows == []


def test_update_article_fields(db):
    row = articles.create_article(db, **_article_fields(title="待更新"))
    db.commit()

    updated = articles.update_article_fields(
        db, row, status="generating", title="已更新标题"
    )
    db.commit()
    db.refresh(updated)

    assert updated.status == "generating"
    assert updated.title == "已更新标题"
