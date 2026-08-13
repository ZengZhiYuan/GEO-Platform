"""骨架仓储：进行中任务（pending/running）最新一条。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.geo_generate.skeleton.models import SkeletonAnalysisRun
from app.geo_generate.skeleton import repo_runs as repo

WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)
BASE_CREATED = datetime(2026, 8, 10, 10, 0, 0)


def _create_run(
    db,
    *,
    project_id: int = 1,
    tenant_id: int | None = 9,
    status: str = "pending",
    created_at: datetime | None = None,
) -> SkeletonAnalysisRun:
    run = repo.create_run(
        db,
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        top_n=30,
        params=None,
    )
    if status != "pending":
        run.status = status
    if created_at is not None:
        run.created_at = created_at
    db.flush()
    return run


def test_get_in_progress_run_none_when_empty(db):
    assert (
        repo.get_in_progress_run(db, project_id=1, tenant_id=9) is None
    )


def test_get_in_progress_run_prefers_pending_over_succeeded(db):
    _create_run(db, status="succeeded", created_at=BASE_CREATED + timedelta(hours=2))
    pending = _create_run(
        db, status="pending", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = repo.get_in_progress_run(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == pending.id
    assert found.status == "pending"


def test_get_in_progress_run_returns_latest_of_two_pending(db):
    older = _create_run(db, status="pending", created_at=BASE_CREATED)
    newer = _create_run(
        db, status="pending", created_at=BASE_CREATED + timedelta(minutes=5)
    )
    db.commit()

    found = repo.get_in_progress_run(db, project_id=1)
    assert found is not None
    assert found.id == newer.id
    assert found.id != older.id


def test_get_in_progress_run_skips_deleted_and_other_tenant(db):
    deleted = _create_run(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=3)
    )
    deleted.is_deleted = True
    other_tenant = _create_run(
        db,
        status="pending",
        tenant_id=99,
        created_at=BASE_CREATED + timedelta(hours=2),
    )
    mine = _create_run(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = repo.get_in_progress_run(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == mine.id
    assert found.id not in {deleted.id, other_tenant.id}
