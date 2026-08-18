from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonUrlClassification,
)


@pytest.fixture
def skeleton_run(db):
    row = SkeletonAnalysisRun(
        project_id=1,
        tenant_id=9,
        window_start=datetime(2026, 7, 9),
        window_end=datetime(2026, 8, 9),
        top_n=30,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_run_has_classification_counters_and_tenant(db):
    row = SkeletonAnalysisRun(
        project_id=1, tenant_id=9,
        window_start=datetime(2026, 7, 9), window_end=datetime(2026, 8, 9),
        top_n=30,
    )
    db.add(row); db.commit(); db.refresh(row)
    assert row.status == "pending"
    assert row.url_total == row.url_classified == row.url_classification_failed == 0
    assert row.tenant_id == 9


def test_fetch_success_requires_method(db, skeleton_run):
    row = SkeletonUrlClassification(
        run_id=skeleton_run.id, project_id=1, tenant_id=9,
        normalized_domain="example.com", url="https://example.com/a",
        normalized_url="https://example.com/a", url_hash="a" * 64,
        citation_count=1, fetch_status="succeeded", fetch_method=None,
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()


def test_guide_unique_per_run_domain_type(db, skeleton_run):
    kwargs = dict(
        run_id=skeleton_run.id, project_id=1, tenant_id=9,
        normalized_domain="example.com", article_type_code="form_howto",
        article_type_name="攻略类", status="succeeded",
    )
    db.add(SkeletonArticleGuide(**kwargs)); db.commit()
    db.add(SkeletonArticleGuide(**kwargs))
    with pytest.raises(IntegrityError):
        db.commit()
