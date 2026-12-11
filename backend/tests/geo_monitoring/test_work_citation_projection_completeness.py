"""持续增量之后的完整性：核对当前 Run，保留历史缺口与未来区间保护。"""

from datetime import datetime, timezone
from io import BytesIO

import openpyxl
import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    MonitorRun,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.services import work_citation_projection_read as read_service
from tests.geo_monitoring.test_work_citation_projection_api import (
    _create_work,
    _projection_settings,
    _resolve_scope_for,
    _seed_citation_facts,
    _seed_completed_watermark,
    _seed_second_run_with_state,
    _seed_work_state,
)

UTC = timezone.utc
START = "2026-08-06T00:00:00+00:00"
END = "2026-08-07T18:00:00+00:00"
SCANNED_END = datetime(2026, 8, 5, tzinfo=UTC)


def _seed_incremental(client, session_factory, project_id):
    url = "https://example.com/confirmed-increment"
    work = _create_work(client, project_id, url=url)
    _seed_citation_facts(
        session_factory, project_id=project_id, work_id=work["id"], url=url
    )
    _seed_completed_watermark(
        session_factory,
        project_id,
        work_ids=[work["id"]],
        processed_at=datetime(2026, 8, 6, 12, 1),
    )
    _seed_work_state(
        session_factory,
        project_id=project_id,
        work_id=work["id"],
        coverage_start_at=datetime(2026, 8, 1, tzinfo=UTC),
        coverage_through_at=SCANNED_END,
        requested_at=SCANNED_END,
        completed_at=SCANNED_END,
    )
    return work


def test_completed_increment_confirms_query_without_rewriting_scan(
    client, session_factory, project_id, monkeypatch
):
    work = _seed_incremental(client, session_factory, project_id)
    _projection_settings(monkeypatch, read_enabled=True)
    base = f"/api/geo-monitoring/projects/{project_id}/citation-tracking"
    params = {"start_at": START, "end_at": END}
    for path in [
        "/summary",
        "/works",
        f"/works/{work['id']}",
        f"/works/{work['id']}/citations",
        f"/works/{work['id']}/trend",
    ]:
        body = client.get(base + path, params=params).json()
        assert body["code"] == 0
        data = body["data"]
        assert data["query_scope"]["status"] == "complete", (path, data)
        assert (
            data["query_scope"]["calculated_period"]
            == data["query_scope"]["requested_period"]
        )
        if path == "/works":
            assert data["items"][0]["projection"]["is_complete"] is True
            assert data["items"][0]["citation_summary"]["citation_count"] == 2
        elif "projection" in data:
            assert data["projection"]["is_complete"] is True
    response = client.get(base + "/works/export", params=params)
    assert response.status_code == 200
    workbook = openpyxl.load_workbook(BytesIO(response.content), read_only=True)
    assert workbook["引用明细"].max_row == 3
    with session_factory() as db:
        state = db.scalar(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work["id"]
            )
        )
        assert state.coverage_through_at.replace(tzinfo=UTC) == SCANNED_END


@pytest.mark.parametrize(
    "gap_status", ["pending", "dispatched", "running", "failed", "stale", "completed"]
)
def test_increment_cannot_bridge_an_unconfirmed_run_before_query_start(
    client, session_factory, project_id, monkeypatch, gap_status
):
    work = _seed_incremental(client, session_factory, project_id)
    _seed_second_run_with_state(
        session_factory,
        project_id,
        status=gap_status,
        completed_at=datetime(2026, 8, 5, 12),
    )
    if gap_status == "completed":
        with session_factory() as db:
            gap = db.scalar(
                select(MonitorRun).where(
                    MonitorRun.run_no == "WORK-CITATION-SCOPE-RUN-2"
                )
            )
            state = db.scalar(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == gap.id
                )
            )
            state.projection_version = (
                read_service.CURRENT_WORK_CITATION_PROJECTION_VERSION
            )
            state.processed_at = datetime(2026, 8, 5, 12, 1)
            db.commit()
    _projection_settings(monkeypatch, read_enabled=True)
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={"start_at": START, "end_at": END},
    ).json()
    assert body["code"] == 0
    assert body["data"]["query_scope"]["is_complete"] is True
    assert body["data"]["projection"]["is_complete"] is (gap_status == "completed")


@pytest.mark.parametrize(
    "invalid_snapshot",
    ["new_generation", "old_version", "missing_end", "earlier_start"],
)
def test_increment_does_not_replace_missing_or_untrusted_initial_coverage(
    client, session_factory, project_id, monkeypatch, invalid_snapshot
):
    work = _seed_incremental(client, session_factory, project_id)
    with session_factory() as db:
        state = db.scalar(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work["id"]
            )
        )
        if invalid_snapshot == "new_generation":
            state.requested_generation += 1
            state.status = "stale"
        elif invalid_snapshot == "old_version":
            state.completed_projection_version = 1
        elif invalid_snapshot == "missing_end":
            state.coverage_through_at = None
        db.commit()
    _projection_settings(monkeypatch, read_enabled=True)
    start = "2026-07-01T00:00:00Z" if invalid_snapshot == "earlier_start" else START
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={"start_at": start, "end_at": END},
    ).json()["data"]
    assert data["query_scope"]["is_complete"] is True
    assert data["projection"]["is_complete"] is False


def test_reprocessed_prefix_cannot_extend_past_an_unfinished_run(
    client, session_factory, project_id, monkeypatch
):
    _seed_incremental(client, session_factory, project_id)
    _seed_second_run_with_state(
        session_factory,
        project_id,
        status="pending",
        completed_at=datetime(2026, 8, 7, 12),
    )
    with session_factory() as db:
        first = db.scalar(
            select(MonitorRun).where(MonitorRun.run_no == "WORK-CITATION-RUN-1")
        )
        state = db.scalar(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == first.id
            )
        )
        state.processed_at = datetime(2026, 8, 20)
        db.commit()
    scope = _resolve_scope_for(session_factory, project_id, start_at=START, end_at=END)
    assert scope.status == "partial"
    assert scope.calculated_end == datetime(2026, 8, 7, 12, tzinfo=UTC)


def test_empty_future_interval_is_not_declared_complete(
    client, session_factory, project_id, monkeypatch
):
    monkeypatch.setattr(
        read_service,
        "now_utc",
        lambda: datetime(2026, 8, 7, 9, tzinfo=UTC),
        raising=False,
    )
    scope = _resolve_scope_for(
        session_factory,
        project_id,
        start_at="2026-08-07T00:00:00Z",
        end_at="2026-08-08T00:00:00Z",
    )
    assert scope.status == "partial"
    assert scope.calculated_end == datetime(2026, 8, 7, 9, tzinfo=UTC)


def test_source_change_during_confirmation_never_returns_complete(
    client, session_factory, project_id, monkeypatch
):
    _seed_incremental(client, session_factory, project_id)
    from app.geo_monitoring.services import (
        work_citation_projection_state as state_service,
    )

    generations = iter([1, 2])
    monkeypatch.setattr(
        state_service,
        "_load_project_source_generation",
        lambda *args: next(generations),
    )
    scope = _resolve_scope_for(session_factory, project_id, start_at=START, end_at=END)
    assert scope.status == "unavailable"
    assert scope.calculated_end is None


@pytest.mark.parametrize(
    "completed_at", [datetime(2026, 8, 5, 12), datetime(2026, 8, 7, 12)]
)
def test_never_publishable_run_without_state_does_not_block_confirmation(
    client, session_factory, project_id, monkeypatch, completed_at
):
    work = _seed_incremental(client, session_factory, project_id)
    _seed_second_run_with_state(
        session_factory, project_id, status="pending", completed_at=completed_at
    )
    with session_factory() as db:
        run = db.scalar(
            select(MonitorRun).where(MonitorRun.run_no == "WORK-CITATION-SCOPE-RUN-2")
        )
        run.fact_integrity_status = "failed"
        state = db.scalar(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run.id
            )
        )
        db.delete(state)
        db.commit()
    _projection_settings(monkeypatch, read_enabled=True)
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={"start_at": START, "end_at": END},
    ).json()["data"]
    assert data["query_scope"]["is_complete"] is True
    assert data["projection"]["is_complete"] is True


def test_unavailable_confirmation_never_marks_an_old_snapshot_complete(
    client, session_factory, project_id, monkeypatch
):
    work = _seed_incremental(client, session_factory, project_id)
    with session_factory() as db:
        state = db.scalar(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work["id"]
            )
        )
        state.coverage_through_at = datetime(2026, 8, 8, tzinfo=UTC)
        db.commit()
    _projection_settings(monkeypatch, read_enabled=True)
    from app.geo_monitoring.services import (
        work_citation_projection_state as state_service,
    )

    generations = iter([1, 2])
    monkeypatch.setattr(
        state_service,
        "_load_project_source_generation",
        lambda *args: next(generations),
    )
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work['id']}",
        params={"start_at": START, "end_at": END},
    ).json()["data"]
    assert data["query_scope"]["status"] == "unavailable"
    assert data["projection"]["is_complete"] is False
