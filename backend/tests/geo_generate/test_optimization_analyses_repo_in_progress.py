"""优化分析仓储：进行中批次（pending/running）最新一条。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.geo_generate.optimization.models import OptimizationAnalysis
from app.geo_generate.optimization import repo_analyses as repo

PERIOD_END = datetime(2026, 8, 8, 6, 0, 0)
PERIOD_START = PERIOD_END - timedelta(days=7)
BASE_CREATED = datetime(2026, 8, 10, 10, 0, 0)


def _create(
    db,
    *,
    project_id: int = 1,
    tenant_id: int | None = 9,
    status: str = "pending",
    created_at: datetime | None = None,
) -> OptimizationAnalysis:
    row = repo.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=100,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        monitor_run_ids=[],
        status=status,
        tenant_id=tenant_id,
    )
    if created_at is not None:
        row.created_at = created_at
    db.flush()
    return row


def test_get_in_progress_analysis_none_when_empty(db):
    assert (
        repo.get_in_progress_analysis(db, project_id=1, tenant_id=9) is None
    )


def test_get_in_progress_analysis_prefers_pending_over_succeeded(db):
    _create(db, status="succeeded", created_at=BASE_CREATED + timedelta(hours=2))
    pending = _create(
        db, status="pending", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = repo.get_in_progress_analysis(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == pending.id
    assert found.status == "pending"


def test_get_in_progress_analysis_returns_latest_of_two_pending(db):
    older = _create(db, status="pending", created_at=BASE_CREATED)
    newer = _create(
        db, status="pending", created_at=BASE_CREATED + timedelta(minutes=5)
    )
    db.commit()

    found = repo.get_in_progress_analysis(db, project_id=1)
    assert found is not None
    assert found.id == newer.id
    assert found.id != older.id


def test_get_in_progress_analysis_skips_deleted_and_other_tenant(db):
    deleted = _create(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=3)
    )
    deleted.is_deleted = True
    other_tenant = _create(
        db,
        status="pending",
        tenant_id=99,
        created_at=BASE_CREATED + timedelta(hours=2),
    )
    mine = _create(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = repo.get_in_progress_analysis(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == mine.id
    assert found.id not in {deleted.id, other_tenant.id}
