# Project Overview Citation Tracking Badge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a stable citation-tracking result badge to every non-null `latest_run` returned by the project overview API.

**Architecture:** Reuse `ProjectOverviewBadgeRead` and derive the badge from the already batch-loaded latest `MonitorRun`. Read tracking lifecycle and counters from the Run columns and `result_json.citation_tracking`, without adding database queries or persistence.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, pytest.

## Global Constraints

- Backend only; do not modify `frontend/`.
- Do not add a database field or migration.
- Do not add per-project queries.
- The badge describes only the latest Run and does not claim automatic/manual trigger provenance.
- On this feature branch, record the contract in a monitoring change-note; leave the monitoring master API/prototype documents for integration on `test`.
- Do not stage or commit without separate user authorization.

---

### Task 1: Add the Badge Contract and Derivation

**Files:**
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/app/geo_monitoring/services/project_overview.py`
- Modify: `backend/tests/geo_monitoring/test_project_overview_api.py`

**Interfaces:**
- Consumes: latest `MonitorRun` already returned by `_load_latest_runs()`.
- Produces: `_build_citation_tracking_badge(run: MonitorRun) -> ProjectOverviewBadgeRead` and `latest_run.citation_tracking_badge`.

- [x] **Step 1: Write failing API tests**

Add literal assertions for `not_started`, `waiting`, `running`, `completed`, `completed_no_works`, `failed`, and `skipped`. The mutation caught is a missing or incorrectly derived project-card badge.

- [x] **Step 2: Run the tests and verify RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_overview_api.py --basetemp .pytest-tmp\project-overview-badge-red
```

Expected: FAIL because `citation_tracking_badge` is absent.

- [x] **Step 3: Implement the minimal schema and pure derivation**

Add `citation_tracking_badge: ProjectOverviewBadgeRead` to `ProjectOverviewLatestRunRead`. Implement one pure helper that safely treats non-dict `result_json`/tracking payloads as empty and maps persisted tracking state to the approved code/label table.

- [x] **Step 4: Run the tests and verify GREEN**

Run the command from Step 2. Expected: all tests in the file PASS.

- [x] **Step 5: Verify query-count stability**

Use the existing project overview query-count coverage, or add a focused assertion if absent, to prove the badge does not introduce per-project SQL.

---

### Task 2: Document and Verify the Contract

**Files:**
- Create: `docs/change-notes/project-overview-citation-tracking-badge.md`
- Reference: `docs/superpowers/specs/2026-08-12-project-overview-citation-tracking-badge-design.md`

**Interfaces:**
- Documents the seven stable badge codes and their display purpose.

- [x] **Step 1: Add the monitoring change-note**

Record the response-only contract change, no migration/config/deployment impact, frontend mapping guidance, and test command.

- [x] **Step 2: Run final verification**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_overview_api.py --basetemp .pytest-tmp\project-overview-badge-final
backend\.venv\Scripts\ruff.exe check backend\app\geo_monitoring\schemas.py backend\app\geo_monitoring\services\project_overview.py backend\tests\geo_monitoring\test_project_overview_api.py
git diff --check
```

Expected: tests and Ruff pass; diff check reports no whitespace errors.

- [x] **Step 3: Review scope**

Confirm no frontend, migration, configuration, scheduling, provider, LLM, or database connectivity change is included.

---

### Task 3: Review Hardening

- [x] Restrict `completed_no_works` to an explicit non-bool integer zero; malformed or missing counts fall back to generic `completed`.
- [x] Cover both `dispatching` and `queued` waiting states plus malformed completed payloads.
- [x] Replace the fixed internal SQL count assertion with a request-level invariant proving SELECT count does not grow from one to multiple projects.
