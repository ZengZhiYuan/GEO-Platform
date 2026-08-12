# Run Citation Tracking API Decoupling Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Run citation tracking an explicitly called API capability whose only workflow gate is terminal collection.

**Architecture:** Keep the existing trigger/status routes, Run tracking fields, dispatch token, Actor, and deterministic snapshot. Extract one shared collection-readiness policy for finalize and tracking, then remove every analysis, integrity, scheduling, project-serialization, and smoke dependency that treats tracking as a project stage.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Dramatiq, Pydantic, pytest, Alembic.

## Global Constraints

- Preserve both `/api/geo-monitoring` and `/api/v1/geo-monitoring` routes.
- Trigger rejects active collection with HTTP 409 / `40910`.
- Trigger never writes `workflow_finalized_at` and ignores workflow/analysis/integrity state.
- GET remains observable before collection completes and returns `collection_ready`.
- No new table, migration, environment variable, Scheduler task, or automatic tracking call.
- Use `backend/.venv` for all Python commands.

---

### Task 1: Independent API Gate

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Create: `backend/app/geo_monitoring/services/collection_readiness.py`
- Modify: `backend/app/geo_monitoring/services/run_finalization.py`
- Modify: `backend/app/geo_monitoring/services/run_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`

**Interfaces:**
- Produces `inspect_collection_readiness(db: Session, run: MonitorRun) -> CollectionReadiness`.
- `CollectionReadiness` exposes `collection_ready: bool` and blocker counts.
- `build_tracking_payload(..., collection_ready: bool)` exposes the API field.

- [x] Write API tests proving terminal collection is sufficient without finalize, analysis, or integrity.
- [x] Write API tests proving GET returns `collection_ready=false` while POST returns `40910` for active collection.
- [x] Run the focused tests and observe expected failures.
- [x] Extract the shared collection-readiness query and make finalize reuse it.
- [x] Replace mode-aware tracking readiness with collection readiness.
- [x] Remove trigger's implicit finalize call and GET's readiness rejection.
- [x] Run the focused API and stage tests until green.

### Task 2: Remove Reverse Workflow Coupling

**Files:**
- Modify: `backend/tests/worker/test_analysis_actor.py`
- Modify: `backend/tests/geo_monitoring/test_fact_integrity.py`
- Modify: `backend/tests/geo_monitoring/test_projects.py`
- Modify: `backend/tests/geo_monitoring/test_runs.py`
- Modify: `backend/app/worker/actors/analysis.py`
- Modify: `backend/app/geo_monitoring/services/fact_integrity.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/app/geo_monitoring/services/projects.py`
- Modify: `backend/app/geo_monitoring/services/run_finalization.py`

**Interfaces:**
- Analysis and integrity services no longer import or mutate Run tracking lifecycle helpers.
- Project activity predicates ignore tracking state.

- [x] Write failing tests proving analysis failure/retry leaves tracking unchanged.
- [x] Write failing tests proving integrity failure/revocation leaves snapshots unchanged.
- [x] Write failing tests proving tracking pending/running does not block a new Run or analysis retry.
- [x] Remove tracking state transitions from analysis, integrity, and finalize recovery.
- [x] Remove tracking state from project blocking predicates.
- [x] Run affected analysis, integrity, project, run, and scheduler tests until green.

### Task 3: Actor Publication Guard

**Files:**
- Modify: `backend/tests/worker/test_run_citation_tracking_actor.py`
- Modify: `backend/tests/geo_monitoring/test_run_citation_tracking_stage.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/geo_monitoring/services/run_citation_tracking.py`

**Interfaces:**
- Actor claim and completion use the same collection-readiness policy as the API.

- [x] Write failing tests where collection becomes active before Actor claim or publication.
- [x] Make claim refuse active collection without publishing a snapshot and release the current owner for later retry.
- [x] Make completion recheck terminal collection before publishing.
- [x] Preserve dispatch-token idempotence and sanitized failure handling.
- [x] Reclaim stale pending/running owners on an explicit trigger after 30 minutes, with token CAS protecting the new attempt from late Actor writes.
- [x] Apply the same owner CAS to snapshot-boundary publication so a late Actor cannot move the new attempt's inventory timestamp.
- [x] Run stage and Actor tests; PostgreSQL-only concurrency tests remain environment-dependent.

### Task 4: Operational and Contract Documentation

**Files:**
- Modify: `backend/scripts/run_production_smoke_test.py`
- Modify: `backend/tests/scripts/test_production_smoke.py`
- Modify: `README.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/分析任务生命周期说明.md`
- Modify: `docs/change-notes/run-workflow-finalization-citation-tracking.md`
- Modify: `docs/change-notes/work-citation-tracking-change-control-report.md`

**Interfaces:**
- Real smoke validates tracking only through an explicit opt-in call, not as part of the fixed project loop.

- [x] Write a failing smoke test proving the business loop does not poll tracking by default.
- [x] Remove fixed tracking polling from the business loop.
- [x] Update API examples, response fields, errors, and caller-owned orchestration guidance.
- [x] Remove automatic/fixed workflow claims from lifecycle and README documents.
- [x] Record compatibility and deployment impact in monitoring change-notes.

### Task 5: Verification and Delivery

- [x] Run Ruff on changed Python files.
- [x] Run focused citation tracking, analysis, integrity, project, scheduler, and smoke tests.
- [x] Run the full monitoring regression and risk-matched backend regression.
- [x] Run `compileall`, document-reference checks, `git diff --check`, Alembic heads, and offline upgrade SQL generation; no migration changed in this correction.
- [x] Review the final diff for unrelated files and credentials.
- [x] Receive explicit delivery authorization, fetch the remote feature and integration branches, and confirm the feature branch has no remote divergence before commit.
