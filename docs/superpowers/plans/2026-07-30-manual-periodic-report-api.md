# Manual Periodic Report API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a controlled API that manually triggers periodic report creation using the same project, report type, period window, PDF rendering, and OSS upload path as the scheduled weekly/monthly/quarterly/yearly report jobs.

**Architecture:** Extract the existing periodic batch creation logic from `backend/app/worker/actors/report.py` into a report service so both scheduler/worker and API share one implementation. Add a project-scoped API endpoint that validates tenant access, validates natural period boundaries, creates or reuses one project periodic `GeoReport`, and optionally enqueues `generate_report_task` for asynchronous PDF render and OSS upload.

**Tech Stack:** FastAPI, Pydantic, SQLAlchemy 2.0 ORM, Dramatiq, pytest, existing `GeoReport`, `resolve_metric_scope`, `compute_previous_period`, `is_natural_period`, `process_report_generation`, and `generate_report_task`.

## Global Constraints

- Work on current branch unless the user explicitly asks to create or switch branches.
- Protect existing uncommitted changes; do not modify unrelated files.
- New API path must use `/api/geo-monitoring` and remain compatible with `/api/v1/geo-monitoring` through existing router registration.
- API responses must use project standard envelopes: ordinary success returns `{ "code": 0, "message": "success", "data": ... }`; paginated APIs keep `{ items, total, page, page_size }`.
- Periodic reports must keep the existing database contract: `report_type` is one of `weekly`, `monthly`, `quarterly`, `yearly`; `run_id=null`; `format=pdf`; `period_start` and `period_end` are non-null.
- Manual periodic generation must not accept arbitrary report metric JSON. Data is controlled by `project_id`, `report_type`, `period_start`, and `period_end`, then loaded from existing analyzed runs through `daily_latest` scope.
- Default behavior must match scheduled jobs: only natural periods are allowed, period windows are left-closed/right-open `[period_start, period_end)`, and generation is asynchronous through the report worker.
- Rendering and OSS upload must remain outside long database transactions.
- Tests must not call real OSS, Redis, external providers, or paid services.
- Add a `docs/change-notes/<topic>.md` entry for the new interface contract; do not directly update total docs outside `test` or explicit integration context unless the current branch policy allows it.

---

## File Structure

- Modify: `backend/app/worker/actors/report.py`
  - Keep Dramatiq actors as thin wrappers.
  - Replace in-actor periodic batch business logic with calls to a shared service.

- Create: `backend/app/geo_monitoring/reports/periodic_service.py`
  - Own periodic report request validation, existing report reuse rules, data availability checks, metadata creation, enqueue failure marking, and batch orchestration.
  - Expose functions usable by both API and worker:
    - `periodic_file_name(report_type: str, period_start: datetime, period_end: datetime) -> str`
    - `trigger_periodic_report_for_project(db: Session, project_id: int, request: PeriodicReportTriggerRequest, dispatch_report: Callable[[int], None]) -> PeriodicReportTriggerResult`
    - `run_periodic_report_batch_for_all_projects(db: Session, request: PeriodicReportTriggerRequest, dispatch_report: Callable[[int], None]) -> PeriodicReportBatchResult`

- Modify: `backend/app/geo_monitoring/api/reports.py`
  - Add request/response schemas for the manual periodic trigger endpoint.
  - Add `POST /projects/{project_id}/reports/periodic`.
  - Serialize report metadata through existing `_report_payload`.

- Test: `backend/tests/geo_monitoring/reports/test_api.py`
  - Add endpoint behavior tests using existing API client and fake report actor send.

- Test: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`
  - Add or extend service/actor tests to prove scheduled batch still delegates to the same logic.

- Modify: `backend/app/geo_monitoring/reports/__init__.py`
  - Export periodic service functions only if existing package exports are used by tests or callers.

- Create: `docs/change-notes/manual-periodic-report-api.md`
  - Record API contract, behavior, tests, and deployment impact.

---

### Task 1: Add Service-Level Periodic Trigger Contract

**Files:**
- Create: `backend/app/geo_monitoring/reports/periodic_service.py`
- Test: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`

**Interfaces:**
- Consumes:
  - `GeoReport` from `app.geo_monitoring.reports.storage`
  - `PERIODIC_REPORT_TYPES`, `is_natural_period` from `app.geo_monitoring.reports.period`
  - `resolve_metric_scope(db, project_id, run_id=None, start_at=..., end_at=..., end_exclusive=True)`
  - `stamp_tenant_fields(report)`
  - `is_stale_generating_report(report)`
- Produces:
  - `PeriodicReportTriggerRequest(report_type: str, period_start: datetime, period_end: datetime, enqueue: bool = True)`
  - `PeriodicReportTriggerResult(project_id: int, action: str, report: GeoReport | None, enqueue_failed: bool = False, error_message: str | None = None)`
  - `periodic_file_name(report_type: str, period_start: datetime, period_end: datetime) -> str`

- [ ] **Step 1: Write the failing service test for creating and dispatching one weekly report**

Add this test to `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`. If the file does not exist, create it and reuse fixtures from `backend/tests/geo_monitoring/reports/conftest.py`.

```python
from datetime import datetime

from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest,
    trigger_periodic_report_for_project,
)
from app.geo_monitoring.reports.storage import GeoReport


def test_manual_periodic_trigger_creates_weekly_report_and_dispatches(
    db, analyzed_run
):
    sent_report_ids: list[int] = []
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
        enqueue=True,
    )

    result = trigger_periodic_report_for_project(
        db,
        analyzed_run["project_id"],
        request,
        dispatch_report=sent_report_ids.append,
    )

    assert result.action == "created"
    assert result.report is not None
    assert sent_report_ids == [result.report.id]
    row = db.get(GeoReport, result.report.id)
    assert row.project_id == analyzed_run["project_id"]
    assert row.run_id is None
    assert row.report_type == "weekly"
    assert row.status == "pending"
    assert row.format == "pdf"
    assert row.relative_storage_path is None
    assert row.period_start == datetime(2026, 7, 20, 0, 0, 0)
    assert row.period_end == datetime(2026, 7, 27, 0, 0, 0)
    assert row.file_name == "report-weekly-20260720-20260727.pdf"
```

- [ ] **Step 2: Run the test to verify it fails**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py::test_manual_periodic_trigger_creates_weekly_report_and_dispatches
```

Expected: FAIL with `ModuleNotFoundError` or import error for `periodic_service`.

- [ ] **Step 3: Implement the minimal service contract**

Create `backend/app/geo_monitoring/reports/periodic_service.py`:

```python
"""Shared periodic report creation service for scheduler and manual API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.period import PERIODIC_REPORT_TYPES, is_natural_period
from app.geo_monitoring.reports.storage import GeoReport, is_stale_generating_report
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields


@dataclass(frozen=True)
class PeriodicReportTriggerRequest:
    report_type: str
    period_start: datetime
    period_end: datetime
    enqueue: bool = True


@dataclass(frozen=True)
class PeriodicReportTriggerResult:
    project_id: int
    action: str
    report: GeoReport | None
    enqueue_failed: bool = False
    error_message: str | None = None


def periodic_file_name(report_type: str, period_start: datetime, period_end: datetime) -> str:
    return (
        f"report-{report_type}-"
        f"{period_start.strftime('%Y%m%d')}-{period_end.strftime('%Y%m%d')}.pdf"
    )


def _validate_period_request(request: PeriodicReportTriggerRequest) -> None:
    if request.report_type not in PERIODIC_REPORT_TYPES:
        raise BusinessException(message=f"非法周期类型: {request.report_type}", code=40060)
    if not is_natural_period(request.report_type, request.period_start, request.period_end):
        raise BusinessException(message="非法自然周期边界", code=40060)


def _find_existing_report(
    db: Session,
    *,
    project_id: int,
    request: PeriodicReportTriggerRequest,
) -> GeoReport | None:
    return db.execute(
        select(GeoReport).where(
            GeoReport.project_id == project_id,
            GeoReport.report_type == request.report_type,
            GeoReport.period_start == request.period_start,
            GeoReport.period_end == request.period_end,
            GeoReport.format == "pdf",
        )
    ).scalars().first()


def _dispatch_if_requested(
    db: Session,
    report: GeoReport,
    *,
    request: PeriodicReportTriggerRequest,
    dispatch_report: Callable[[int], None],
) -> tuple[bool, str | None]:
    if not request.enqueue:
        return False, None
    try:
        dispatch_report(report.id)
    except Exception as exc:  # noqa: BLE001
        report.status = "failed"
        report.error_message = "周期报告入队失败"
        db.commit()
        return True, str(exc)
    return False, None


def trigger_periodic_report_for_project(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportTriggerResult:
    _validate_period_request(request)
    existing = _find_existing_report(db, project_id=project_id, request=request)
    if existing is not None:
        if existing.is_deleted:
            return PeriodicReportTriggerResult(project_id, "deleted", None)
        if existing.status == "completed":
            return PeriodicReportTriggerResult(project_id, "completed", existing)
        if existing.status == "generating" and not is_stale_generating_report(existing):
            return PeriodicReportTriggerResult(project_id, "generating", existing)
        enqueue_failed, error_message = _dispatch_if_requested(
            db, existing, request=request, dispatch_report=dispatch_report
        )
        return PeriodicReportTriggerResult(
            project_id,
            "reused",
            existing,
            enqueue_failed=enqueue_failed,
            error_message=error_message,
        )

    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=None,
        start_at=request.period_start,
        end_at=request.period_end,
        end_exclusive=True,
    )
    if not scope.run_ids or scope.anchor_run_id is None:
        return PeriodicReportTriggerResult(project_id, "no_data", None)

    report = GeoReport(
        project_id=project_id,
        run_id=None,
        status="pending",
        format="pdf",
        file_name=periodic_file_name(
            request.report_type, request.period_start, request.period_end
        ),
        relative_storage_path=None,
        report_type=request.report_type,
        period_start=request.period_start,
        period_end=request.period_end,
    )
    stamp_tenant_fields(report)
    db.add(report)
    db.commit()
    db.refresh(report)
    enqueue_failed, error_message = _dispatch_if_requested(
        db, report, request=request, dispatch_report=dispatch_report
    )
    return PeriodicReportTriggerResult(
        project_id,
        "created",
        report,
        enqueue_failed=enqueue_failed,
        error_message=error_message,
    )
```

- [ ] **Step 4: Run the service test to verify it passes**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py::test_manual_periodic_trigger_creates_weekly_report_and_dispatches
```

Expected: PASS.

---

### Task 2: Cover Idempotency and Validation Rules

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`
- Modify: `backend/app/geo_monitoring/reports/periodic_service.py`

**Interfaces:**
- Consumes: `trigger_periodic_report_for_project(...)`
- Produces: stable `action` values: `created`, `reused`, `completed`, `generating`, `deleted`, `no_data`

- [ ] **Step 1: Write failing tests for existing reports and invalid periods**

Add tests:

```python
import pytest

from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest,
    trigger_periodic_report_for_project,
)


def test_manual_periodic_trigger_reuses_pending_report(db, analyzed_run):
    sent_report_ids: list[int] = []
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )
    first = trigger_periodic_report_for_project(
        db, analyzed_run["project_id"], request, dispatch_report=lambda _id: None
    )

    second = trigger_periodic_report_for_project(
        db, analyzed_run["project_id"], request, dispatch_report=sent_report_ids.append
    )

    assert second.action == "reused"
    assert second.report.id == first.report.id
    assert sent_report_ids == [first.report.id]


def test_manual_periodic_trigger_rejects_non_natural_week(db, analyzed_run):
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=datetime(2026, 7, 21, 0, 0, 0),
        period_end=datetime(2026, 7, 28, 0, 0, 0),
    )

    with pytest.raises(BusinessException) as exc:
        trigger_periodic_report_for_project(
            db,
            analyzed_run["project_id"],
            request,
            dispatch_report=lambda _id: None,
        )

    assert exc.value.code == 40060
    assert "非法自然周期边界" in exc.value.message
```

- [ ] **Step 2: Run the new tests to verify failures are meaningful**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py
```

Expected: any failure should point to missing service behavior, not fixture errors.

- [ ] **Step 3: Adjust service behavior only if tests reveal gaps**

If duplicate creation raises a database unique error, catch the commit failure in `trigger_periodic_report_for_project`, rollback, re-query with `_find_existing_report`, and dispatch the existing report when it is not deleted and not completed:

```python
try:
    db.commit()
except Exception:  # noqa: BLE001
    db.rollback()
    existing_after_race = _find_existing_report(db, project_id=project_id, request=request)
    if (
        existing_after_race is not None
        and not existing_after_race.is_deleted
        and existing_after_race.status != "completed"
    ):
        enqueue_failed, error_message = _dispatch_if_requested(
            db,
            existing_after_race,
            request=request,
            dispatch_report=dispatch_report,
        )
        return PeriodicReportTriggerResult(
            project_id,
            "reused",
            existing_after_race,
            enqueue_failed=enqueue_failed,
            error_message=error_message,
        )
    raise
```

- [ ] **Step 4: Run the service tests again**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py
```

Expected: PASS.

---

### Task 3: Refactor Scheduled Batch Actor to Use the Service

**Files:**
- Modify: `backend/app/worker/actors/report.py`
- Modify: `backend/app/geo_monitoring/reports/periodic_service.py`
- Test: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`

**Interfaces:**
- Consumes:
  - `PeriodicReportTriggerRequest`
  - `trigger_periodic_report_for_project`
- Produces:
  - `PeriodicReportBatchResult(scanned: int, no_data: int, created: int, reused: int, completed: int, deleted: int, enqueue_failed: int)`
  - `run_periodic_report_batch_for_all_projects(...) -> PeriodicReportBatchResult`

- [ ] **Step 1: Write failing test that batch result keeps current count keys**

Add:

```python
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest,
    run_periodic_report_batch_for_all_projects,
)


def test_periodic_batch_service_returns_existing_count_shape(db, analyzed_run):
    request = PeriodicReportTriggerRequest(
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )

    result = run_periodic_report_batch_for_all_projects(
        db, request, dispatch_report=lambda _id: None
    )

    assert result.as_dict().keys() == {
        "scanned",
        "no_data",
        "created",
        "reused",
        "completed",
        "deleted",
        "enqueue_failed",
    }
    assert result.scanned >= 1
    assert result.created == 1
```

- [ ] **Step 2: Run the failing test**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py::test_periodic_batch_service_returns_existing_count_shape
```

Expected: FAIL because `run_periodic_report_batch_for_all_projects` is not implemented.

- [ ] **Step 3: Implement batch result and all-project service**

Append to `periodic_service.py`:

```python
@dataclass
class PeriodicReportBatchResult:
    scanned: int = 0
    no_data: int = 0
    created: int = 0
    reused: int = 0
    completed: int = 0
    deleted: int = 0
    enqueue_failed: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "scanned": self.scanned,
            "no_data": self.no_data,
            "created": self.created,
            "reused": self.reused,
            "completed": self.completed,
            "deleted": self.deleted,
            "enqueue_failed": self.enqueue_failed,
        }


def run_periodic_report_batch_for_all_projects(
    db: Session,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportBatchResult:
    from app.geo_monitoring.models import MonitorProject

    _validate_period_request(request)
    result = PeriodicReportBatchResult()
    projects = list(
        db.execute(
            select(MonitorProject).where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
            )
        ).scalars().all()
    )
    for project in projects:
        result.scanned += 1
        item = trigger_periodic_report_for_project(
            db, project.id, request, dispatch_report=dispatch_report
        )
        if item.action == "no_data":
            result.no_data += 1
        elif item.action == "created":
            result.created += 1
        elif item.action == "reused":
            result.reused += 1
        elif item.action == "completed":
            result.completed += 1
        elif item.action == "deleted":
            result.deleted += 1
        if item.enqueue_failed:
            result.enqueue_failed += 1
    return result
```

- [ ] **Step 4: Replace actor body with service call**

In `backend/app/worker/actors/report.py`, keep `_dispatch_report` and replace the business body of `run_periodic_report_batch` with:

```python
@dramatiq.actor(queue_name="report", max_retries=0)
def run_periodic_report_batch(
    report_type: str, period_start_iso: str, period_end_iso: str
) -> dict:
    from datetime import datetime

    from app.geo_monitoring.reports.periodic_service import (
        PeriodicReportTriggerRequest,
        run_periodic_report_batch_for_all_projects,
    )

    request = PeriodicReportTriggerRequest(
        report_type=report_type,
        period_start=datetime.fromisoformat(period_start_iso),
        period_end=datetime.fromisoformat(period_end_iso),
        enqueue=True,
    )
    db = _open_session()
    try:
        counts = run_periodic_report_batch_for_all_projects(
            db, request, dispatch_report=_dispatch_report
        ).as_dict()
        logger.info("periodic batch report_type=%s counts=%s", report_type, counts)
        return counts
    finally:
        db.close()
```

Remove imports from `report.py` that become unused after the refactor: `select`, `BusinessException`, `GeoReport`, `is_stale_generating_report`, and `stamp_tenant_fields`.

- [ ] **Step 5: Run actor and service tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py
```

Expected: PASS.

---

### Task 4: Add Manual Periodic Report API Endpoint

**Files:**
- Modify: `backend/app/geo_monitoring/api/reports.py`
- Test: `backend/tests/geo_monitoring/reports/test_api.py`

**Interfaces:**
- Consumes:
  - `PeriodicReportTriggerRequest`
  - `trigger_periodic_report_for_project`
  - existing `ensure_project_tenant_access(db, project_id)`
  - existing `_report_payload(report)`
- Produces:
  - `POST /api/geo-monitoring/projects/{project_id}/reports/periodic`
  - Request body:
    - `report_type: "weekly" | "monthly" | "quarterly" | "yearly"`
    - `period_start: datetime`
    - `period_end: datetime`
    - `enqueue: bool = true`
  - Success data:
    - `project_id`
    - `action`
    - `enqueue_failed`
    - `report`

- [ ] **Step 1: Write failing API test for manual weekly trigger**

Add to `backend/tests/geo_monitoring/reports/test_api.py`:

```python
def test_manual_periodic_report_api_creates_weekly_report(
    client, analyzed_run, monkeypatch
):
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-20T00:00:00",
            "period_end": "2026-07-27T00:00:00",
            "enqueue": True,
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["project_id"] == analyzed_run["project_id"]
    assert body["data"]["action"] == "created"
    assert body["data"]["enqueue_failed"] is False
    report = body["data"]["report"]
    assert report["run_id"] is None
    assert report["report_type"] == "weekly"
    assert report["format"] == "pdf"
    assert report["status"] == "pending"
    assert report["period_start"] == "2026-07-20T00:00:00"
    assert report["period_end"] == "2026-07-27T00:00:00"
    assert report["relative_storage_path"] is None
    assert sent_report_ids == [report["id"]]
```

- [ ] **Step 2: Run the API test to verify it fails**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py::test_manual_periodic_report_api_creates_weekly_report
```

Expected: FAIL with 404 or route not found.

- [ ] **Step 3: Add schemas and endpoint**

In `backend/app/geo_monitoring/api/reports.py`, update imports:

```python
from typing import Literal
```

Add imports:

```python
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest as PeriodicReportServiceRequest,
    trigger_periodic_report_for_project,
)
```

Add schemas near `ReportCreateRequest`:

```python
class PeriodicReportCreateRequest(BaseModel):
    report_type: Literal["weekly", "monthly", "quarterly", "yearly"]
    period_start: datetime
    period_end: datetime
    enqueue: bool = True
```

Add endpoint before `list_reports_for_project`:

```python
@router.post(
    "/projects/{project_id}/reports/periodic",
    summary="手动触发项目周期报告生成",
)
def create_periodic_report_for_project(
    payload: PeriodicReportCreateRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    ensure_project_tenant_access(db, project_id)
    result = trigger_periodic_report_for_project(
        db,
        project_id,
        PeriodicReportServiceRequest(
            report_type=payload.report_type,
            period_start=payload.period_start,
            period_end=payload.period_end,
            enqueue=payload.enqueue,
        ),
        dispatch_report=generate_report_task.send,
    )
    return success(
        {
            "project_id": project_id,
            "action": result.action,
            "enqueue_failed": result.enqueue_failed,
            "error_message": result.error_message,
            "report": _report_payload(result.report) if result.report is not None else None,
        }
    )
```

- [ ] **Step 4: Run the API test to verify it passes**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py::test_manual_periodic_report_api_creates_weekly_report
```

Expected: PASS.

---

### Task 5: Add API Error and No-Data Coverage

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_api.py`
- Modify: `backend/app/geo_monitoring/api/reports.py`
- Modify: `backend/app/geo_monitoring/reports/periodic_service.py`

**Interfaces:**
- Consumes: endpoint from Task 4
- Produces: stable business responses for invalid period, no data, and `enqueue=false`

- [ ] **Step 1: Write failing test for invalid natural period**

Add:

```python
def test_manual_periodic_report_api_rejects_non_natural_week(client, analyzed_run):
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-21T00:00:00",
            "period_end": "2026-07-28T00:00:00",
        },
    )

    body = resp.json()
    assert body["code"] == 40060
    assert "非法自然周期边界" in body["message"]
```

- [ ] **Step 2: Write failing test for `enqueue=false`**

Add:

```python
def test_manual_periodic_report_api_can_create_without_enqueue(
    client, analyzed_run, monkeypatch
):
    sent_report_ids: list[int] = []
    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-20T00:00:00",
            "period_end": "2026-07-27T00:00:00",
            "enqueue": False,
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "created"
    assert body["data"]["report"]["status"] == "pending"
    assert sent_report_ids == []
```

- [ ] **Step 3: Write failing test for a no-data period**

Add:

```python
def test_manual_periodic_report_api_returns_no_data_without_report(client, analyzed_run):
    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2098-12-29T00:00:00",
            "period_end": "2099-01-05T00:00:00",
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["action"] == "no_data"
    assert body["data"]["report"] is None
```

- [ ] **Step 4: Run the new API tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py -k "manual_periodic_report"
```

Expected: PASS after Tasks 4 and 5 are implemented.

---

### Task 6: Confirm Real Generation Path Remains Worker-Only

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_api.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py` only if a test exposes a regression

**Interfaces:**
- Consumes:
  - `generate_report_task.send(report_id)`
  - `process_report_generation(db, report_id, oss_client=..., storage=...)`
- Produces:
  - API only creates/reuses metadata and enqueues; it does not render PDF or call OSS inside the request.

- [ ] **Step 1: Add failing regression test that API does not call render/OSS directly**

Add:

```python
def test_manual_periodic_report_api_does_not_render_or_upload_in_request(
    client, analyzed_run, monkeypatch
):
    sent_report_ids: list[int] = []

    def fail_if_rendered(*args, **kwargs):
        raise AssertionError("periodic report API must not render PDF synchronously")

    monkeypatch.setattr(report_actor.generate_report_task, "send", sent_report_ids.append)
    monkeypatch.setattr(
        "app.geo_monitoring.reports.pdf_renderer.render_pdf_from_html",
        fail_if_rendered,
    )

    resp = client.post(
        f"/api/geo-monitoring/projects/{analyzed_run['project_id']}/reports/periodic",
        json={
            "report_type": "weekly",
            "period_start": "2026-07-20T00:00:00",
            "period_end": "2026-07-27T00:00:00",
        },
    )

    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["report"]["status"] == "pending"
    assert sent_report_ids == [body["data"]["report"]["id"]]
```

- [ ] **Step 2: Run the regression test**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py::test_manual_periodic_report_api_does_not_render_or_upload_in_request
```

Expected: PASS. If it fails, remove synchronous rendering/uploading from the API path.

---

### Task 7: Update API Documentation and Change Note

**Files:**
- Create: `docs/change-notes/manual-periodic-report-api.md`
- Modify: `docs/API接口文档.md` only if the current branch is `test` or the user explicitly wants total docs updated in this task.
- Modify: `docs/原型功能_API映射整合精简版.md` only if the current branch is `test` or the user explicitly wants total docs updated in this task.

**Interfaces:**
- Consumes: endpoint contract from Task 4
- Produces: clear documentation for frontend, QA, and release verification.

- [ ] **Step 1: Create change note**

Create `docs/change-notes/manual-periodic-report-api.md`:

```markdown
# 手动触发周期报告接口

## 背景

上线前需要在不等待固定 Cron 的情况下验证周报/月报/季报/年报生成链路，包括周期数据聚合、PDF 渲染、OSS 上传与报告中心展示。

## 接口变化

新增 `POST /api/geo-monitoring/projects/{project_id}/reports/periodic`。

请求体：

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `report_type` | string | 是 | - | `weekly` / `monthly` / `quarterly` / `yearly` |
| `period_start` | datetime | 是 | - | 周期左闭边界，本地存储时区 `Asia/Shanghai` |
| `period_end` | datetime | 是 | - | 周期右开边界，本地存储时区 `Asia/Shanghai` |
| `enqueue` | boolean | 否 | `true` | 是否投递 `generate_report_task` |

响应 `data`：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `action` | string | `created` / `reused` / `completed` / `generating` / `deleted` / `no_data` |
| `enqueue_failed` | boolean | 入队是否失败 |
| `error_message` | string/null | 入队异常摘要 |
| `report` | object/null | [ReportOut]；无数据或软删除占键时为 `null` |

## 行为说明

- 本接口复用定时周期报告逻辑，不接受任意报告指标 JSON。
- 报告数据由 `project_id + report_type + period_start + period_end` 决定，按 daily-latest scope 从已有分析结果聚合。
- 仅允许自然周期边界；非法周期返回 `code=40060`。
- 新建周期报告固定 `format=pdf`、`run_id=null`、`relative_storage_path=null`。
- 默认 `enqueue=true`，只入队，不在 API 请求内同步渲染 PDF 或调用 OSS。
- 已存在同项目、同周期、同类型 PDF 报告时复用现有记录；已完成报告不重复入队。

## 测试

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py`
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_api.py -k "manual_periodic_report"`

## 部署影响

- 无数据库迁移。
- 无新增环境变量。
- 生产仍依赖既有 `report` worker、OSS 配置和 API 鉴权。
```

- [ ] **Step 2: If total API docs are in scope, add section 19.8**

Add this after current report center section:

```markdown
### 19.8 手动触发项目周期报告生成

| 项目 | 说明 |
| --- | --- |
| **接口名称** | 手动触发项目周期报告生成 |
| **请求方式** | `POST` |
| **接口路径** | `/api/geo-monitoring/projects/{project_id}/reports/periodic` |

**Body 入参：**

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `report_type` | string | 是 | - | `weekly` / `monthly` / `quarterly` / `yearly` |
| `period_start` | datetime | 是 | - | 周期左闭边界 |
| `period_end` | datetime | 是 | - | 周期右开边界 |
| `enqueue` | boolean | 否 | `true` | 是否投递报告 worker |

**出参 `data`：**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | 项目 ID |
| `action` | string | `created` / `reused` / `completed` / `generating` / `deleted` / `no_data` |
| `enqueue_failed` | boolean | 入队是否失败 |
| `error_message` | string/null | 入队异常摘要 |
| `report` | ReportOut/null | 报告元数据；无数据或软删除占键时为空 |

**行为说明：** 本接口用于上线前或运维手动验收周期报告链路。它不接收任意报告指标 JSON，而是按项目与周期窗口复用定时周期报告的 daily-latest 聚合、PDF 渲染与 OSS 上传逻辑。默认仅创建/复用报告元数据并入队，PDF 渲染和 OSS 上传仍在 `report` worker 中完成。

**常见错误：** `40060` 非法报告类型或非法自然周期边界；`40400` 项目不存在、已删除或当前租户不可见。
```

- [ ] **Step 3: Check docs**

Run:

```powershell
git diff --check
```

Expected: no trailing whitespace or conflict markers.

---

### Task 8: Final Verification

**Files:**
- Verify only; no intended edits.

**Interfaces:**
- Consumes: all tasks above.
- Produces: evidence that API, service, actor, docs, and CodeGraph are healthy.

- [ ] **Step 1: Run targeted report tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports
```

Expected: PASS.

- [ ] **Step 2: Run broader geo monitoring tests if time allows**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

Expected: PASS.

- [ ] **Step 3: Run diff check**

Run:

```powershell
git diff --check
```

Expected: no whitespace errors.

- [ ] **Step 4: Sync CodeGraph after source changes**

Run:

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: index reports clean or synced state. If CodeGraph fails but tests passed, report the indexing failure separately.

- [ ] **Step 5: Inspect final changed files**

Run:

```powershell
git status --short
git diff -- backend/app/geo_monitoring/api/reports.py backend/app/geo_monitoring/reports/periodic_service.py backend/app/worker/actors/report.py backend/tests/geo_monitoring/reports/test_api.py backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py docs/change-notes/manual-periodic-report-api.md
```

Expected: only files needed for this feature changed, with no secrets,乱码, or unrelated edits.

---

## Self-Review

- Spec coverage: The plan covers endpoint contract, report type control, period data control, reuse of scheduled weekly logic, asynchronous worker generation, no arbitrary metric JSON, no DB migration, docs, and verification.
- Completion scan: The plan contains concrete files, functions, tests, and commands for each task.
- Type consistency: `PeriodicReportTriggerRequest`, `PeriodicReportTriggerResult`, `PeriodicReportBatchResult`, `trigger_periodic_report_for_project`, and `run_periodic_report_batch_for_all_projects` use consistent names and signatures across tasks.
- Scope check: This is one bounded backend API feature. Frontend controls are intentionally out of scope until a UI request exists.
