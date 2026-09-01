# Dispatch Stale Work Projections Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ensure an existing work projection with a valid prior snapshot (`status=stale`) can be dispatched for its requested rebuild generation.

**Architecture:** Work projection state creation deliberately uses `stale` when `completed_generation > 0`, preserving the previous snapshot while requesting a newer generation. The dispatcher must treat that state as eligible and atomically transition it to `dispatched`, using the same lease/token process used for `pending` work states.

**Tech Stack:** Python 3.12, SQLAlchemy 2.0, pytest, Dramatiq dispatcher.

**Spec:** `docs/geo-monitor/设计文档.md`

## Global Constraints

- Preserve existing retry, lease, P0/P1 quota, and same-project barrier semantics.
- Do not alter the run-level dispatcher or work projection state generation model.
- Use a test-first red-green cycle and the backend virtual environment.
- The deployed test environment must not enable complete reads until a rebuilt work reports a current, complete snapshot.

---

### Task 1: Dispatch stale work rebuilds

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_projection_dispatch.py`

**Interfaces:**
- Consumes: `WorkCitationWorkProjectionState.status`, `requested_generation`, and `dispatch_not_before`.
- Produces: a `ProjectionDispatch("work", work_id, generation, token, project_id)` and the state transition `stale -> dispatched`.

- [ ] **Step 1: Write the failing regression test**

Create a work state with `status="stale"`, `completed_generation=1`, `requested_generation=2`, and a due `dispatch_not_before`. Invoke `dispatch_available_projection_tasks` with a recording work sender. Assert one work dispatch is sent and that the state becomes `dispatched` with a dispatch token and lease.

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py -k stale
```

Expected: the stale state is not dispatched because the candidate/claim status filters exclude it.

- [ ] **Step 3: Make the minimal production change**

Add an `include_stale` option to the shared candidate predicate and enable it only from `_select_work_candidates`; keep Run candidate selection unchanged. Include `_STALE` in `_claim_work_dispatched`'s compare-and-set status filter. Do not include `_STALE` for run states.

- [ ] **Step 4: Run the focused test and full dispatcher suite**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_dispatch.py
```

Expected: the new regression and existing dispatch, lease, barrier, priority, and retry cases pass.

- [ ] **Step 5: Run the projection API regression**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_api.py
```

Expected: existing stale/read-state serialization and read consistency tests remain green.

- [ ] **Step 6: Deploy and verify the existing stale records**

Commit the focused source and test changes, integrate the commit into `test`, rebuild the API/Worker image on the test server, restart the scheduler and work-tracking worker, then verify the 22 stale records reach `completed` and the sample detail response reports a current, complete snapshot.
