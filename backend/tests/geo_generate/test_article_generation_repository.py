"""文章生成状态仓储：条件认领与条件收尾。"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.services.error_summary import build_error_summary

NOW = datetime(2026, 8, 10, 12, 0, 0)
DONE_AT = datetime(2026, 8, 10, 12, 5, 0)

OLD_ERROR = build_error_summary(message="旧错误", stage="pipeline")
DISPATCH_ERROR = build_error_summary(
    message="文章生成任务投递失败", stage="dispatch"
)
FAIL_ERROR = build_error_summary(message="生成失败", stage="llm")
CONTROLLED_ERROR = build_error_summary(message="受控失败摘要", stage="pipeline")


def _article_fields(*, status: str = "pending", **overrides):
    fields = dict(
        project_id=1,
        target_brand_id=2,
        optimization_analysis_id=10,
        optimization_issue_ids=[101],
        optimization_snapshot={"analysis": {"id": 10}, "issues": []},
        publication_source={"id": "todo"},
        adapted_platform=[],
        article_type={"code": "todo"},
        image=[],
        status=status,
        title=None,
        tenant_id=9,
    )
    fields.update(overrides)
    return fields


@pytest.fixture
def pending_article(db):
    row = article_repo.create_article(db, **_article_fields(status="pending"))
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def generating_article(db):
    row = article_repo.create_article(
        db,
        **_article_fields(
            status="generating",
            generation_started_at=NOW,
            error_summary=OLD_ERROR,
        ),
    )
    db.commit()
    db.refresh(row)
    return row


def test_claim_pending_article_only_once(db, pending_article):
    claimed = article_repo.claim_pending_article(
        db, pending_article.id, started_at=NOW
    )
    assert claimed is not None
    assert claimed.status == "generating"
    assert claimed.generation_started_at == NOW

    duplicate = article_repo.claim_pending_article(
        db, pending_article.id, started_at=NOW
    )
    assert duplicate is None


def test_claim_pending_article_rejects_non_pending(db, generating_article):
    claimed = article_repo.claim_pending_article(
        db, generating_article.id, started_at=NOW
    )
    assert claimed is None


def test_complete_generating_article_rejects_soft_deleted(db, generating_article):
    generating_article.is_deleted = True
    db.flush()
    changed = article_repo.complete_generating_article(
        db,
        generating_article.id,
        title="标题",
        content_markdown="正文",
        completed_at=NOW,
    )
    assert changed is False


def test_fail_pending_article_does_not_override_generating(db, generating_article):
    changed = article_repo.fail_pending_article(
        db,
        generating_article.id,
        error_summary=DISPATCH_ERROR,
        completed_at=DONE_AT,
    )
    assert changed is False
    db.refresh(generating_article)
    assert generating_article.status == "generating"
    assert generating_article.error_summary == OLD_ERROR


def test_fail_pending_article_marks_pending_failed(db, pending_article):
    changed = article_repo.fail_pending_article(
        db,
        pending_article.id,
        error_summary=DISPATCH_ERROR,
        completed_at=DONE_AT,
    )
    assert changed is True
    db.refresh(pending_article)
    assert pending_article.status == "failed"
    assert pending_article.error_summary == DISPATCH_ERROR
    assert pending_article.error_summary["message"] == "文章生成任务投递失败"
    assert pending_article.error_summary["stage"] == "dispatch"
    assert pending_article.generation_completed_at == DONE_AT


def test_complete_generating_article_only_accepts_generating(db, pending_article):
    changed = article_repo.complete_generating_article(
        db,
        pending_article.id,
        title="标题",
        content_markdown="正文",
        completed_at=DONE_AT,
    )
    assert changed is False
    db.refresh(pending_article)
    assert pending_article.status == "pending"


def test_fail_generating_article_only_accepts_generating(db, pending_article):
    changed = article_repo.fail_generating_article(
        db,
        pending_article.id,
        error_summary=FAIL_ERROR,
        completed_at=DONE_AT,
    )
    assert changed is False
    db.refresh(pending_article)
    assert pending_article.status == "pending"


def test_complete_generating_article_clears_error_summary(db, generating_article):
    changed = article_repo.complete_generating_article(
        db,
        generating_article.id,
        title="生成标题",
        content_markdown="# 正文",
        completed_at=DONE_AT,
    )
    assert changed is True
    db.refresh(generating_article)
    assert generating_article.status == "completed"
    assert generating_article.title == "生成标题"
    assert generating_article.content_markdown == "# 正文"
    assert generating_article.error_summary is None
    assert generating_article.generation_completed_at == DONE_AT


def test_fail_generating_article_writes_completed_at(db, generating_article):
    changed = article_repo.fail_generating_article(
        db,
        generating_article.id,
        error_summary=CONTROLLED_ERROR,
        completed_at=DONE_AT,
    )
    assert changed is True
    db.refresh(generating_article)
    assert generating_article.status == "failed"
    assert generating_article.error_summary == CONTROLLED_ERROR
    assert generating_article.error_summary["message"] == "受控失败摘要"
    assert generating_article.generation_completed_at == DONE_AT
