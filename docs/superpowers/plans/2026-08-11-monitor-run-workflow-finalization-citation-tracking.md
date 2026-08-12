# Monitor Run Workflow Finalization and Citation Tracking Implementation Plan

**Status:** Tasks 1–9 are complete. Tasks 10–12 implement the 2026-08-12 revised external-orchestration contract; project owners choose where to call the citation-tracking trigger.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provide one mode-aware citation-tracking trigger. Project owners call it after analysis/integrity for `full`, or after collection for `collection_only`; monitoring internals never choose that call site.

**Architecture:** Persist immutable `workflow_mode` beside the finalization barrier and tracking state. Collection terminal events only refresh aggregation. The common trigger checks readiness for `full`; for `collection_only` it first performs the short, locked collection finalization transaction and then dispatches after commit. Matching and lifecycle remain shared.

**Tech Stack:** Python 3.12 (current `backend/.venv` is 3.12.10), FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Dramatiq, PostgreSQL/SQLite test dialects, pytest.

**Design spec:** `docs/superpowers/specs/2026-08-11-monitor-run-workflow-finalization-citation-tracking-design.md`

## Global Constraints

- Do not implement any 60/120-minute **project-finalization** window, deadline column, timeout finalizer, Scheduler scan, tracking heartbeat, automatic tracking backoff, or new tracking stale-recovery mechanism. Preserve existing Provider/collection timeouts, Worker safety limits, and existing analysis stale protection.
- `on_observation_terminal()` only refreshes collection counters/status. It does not write the finalization barrier or dispatch Broker work.
- `workflow_finalized_at IS NOT NULL` is mandatory for tracking. `full` receives it from the existing finalize/analysis workflow; `collection_only` receives it from the tracking trigger after collection checks pass.
- Automatic/scheduled Run creation writes `workflow_mode="full"` and `fact_integrity_status="pending"`. Manual Run creation writes `workflow_mode="collection_only"`, `analysis_status="skipped"`, and `fact_integrity_status=NULL`.
- Do not infer workflow behavior only from `trigger_type`; retry and recovery must preserve the Run's immutable `workflow_mode`.
- Every new Run starts with `citation_tracking_status="pending"`, even when `WORK_CITATION_TRACKING_ENABLED=false`; the tracking decision later changes it to `skipped` when disabled.
- Existing Runs migrate to `citation_tracking_status="skipped"` and must not be automatically finalized, analyzed, or backfilled.
- Observation/Citation and TrackedWork/URL alias remain the only facts; do not add a tracking task table or matched-citation result table.
- Keep work link checking independent; Run citation tracking must not call LLM, Provider, DNS, or work-page HTTP.
- Report generation/status is not a citation-tracking prerequisite. Fixed orders are `full: collection finalize → analysis → fact-integrity passed → citation tracking` and `collection_only: collection finalize → citation tracking`.
- All normal and force analysis paths share the finalization and `workflow_mode="full"` gates. A collection-only Run cannot be implicitly promoted by `/analyze` or `force=True`.
- Collection persistence and finalization use one lock order: lock `MonitorProject` only for create/cancel/reactivate coordination, then lock `MonitorRun`, then `ProviderBatch`/`Observation`, then `CollectionAttempt`/`ObservationCitation`. No path may lock an Observation or ProviderBatch and later acquire its Run lock.
- A finalized Run rejects all late collection fact writes. A writer that acquired the Run lock first may finish; finalization then observes those committed facts. A finalizer that acquired it first makes later writers wait and then return an ignored/no-op outcome.
- Visible cancelled Runs return `40910` from finalize/analyze/track triggers. Nonexistent, cross-tenant, project-mismatched, and soft-deleted Runs remain hidden as `40400`; do not bypass existing undeleted repositories to distinguish deleted records.
- Cancelling a collection-terminal but unfinalized Run cancels the whole downstream workflow without rewriting collection facts: preserve the real collection status/counts, set Run status cancelled, analysis skipped, and tracking skipped with `run_cancelled`.
- Manual/force reanalysis and failed tracking retry lock Project then Run and reject while another Run for the same project is active. Allowed reanalysis resets analysis to pending and resets terminal tracking to pending while preserving attempt/history metadata.
- Citation matching evaluates the TrackedWork/alias inventory visible when tracking actually starts, not when finalization occurs. Inventory counts and matches come from one SQL statement/CTE or one database consistency snapshot and record `inventory_evaluated_at`.
- A later integrity audit that revokes `passed` invalidates only a `full` Run's tracking with `fact_integrity_revoked` and `invalidated_at`; collection-only tracking has no analysis-integrity dependency.
- Provider, LLM, Broker, and work-page network calls must remain outside long database transactions.
- New APIs are mounted through both `/api/geo-monitoring` and `/api/v1/geo-monitoring` and preserve Bearer auth, tenant hiding, response envelopes, and `40400` semantics.
- Use Red-Green TDD for every behavior change. Run backend commands only with `backend\.venv\Scripts\python.exe` or `backend\.venv\Scripts\alembic.exe`.
- Do not modify `docs/API接口文档.md` or `docs/原型功能_API映射整合精简版.md` on this feature branch; update the monitoring change-note, collection lifecycle, analysis lifecycle, and work-citation frontend integration document instead.
- Preserve unrelated untracked files. Do not stage, commit, create/switch branches, push, or open a PR unless the user explicitly requests it.

---

## 2026-08-12 Revision Execution Scope

Tasks 1–8 document the existing uncommitted baseline and its historical Red-Green sequence. Do not execute them again and do not restore their superseded assumptions. For the approved dual-workflow change, execute Tasks 9–12 in order. In particular, any Task 1–8 sentence saying collection terminal events only refresh counters, finalize is the only normal next-stage trigger, or every citation Run requires analysis/integrity is historical and is replaced by the Global Constraints above.

## File Structure

### New files

- `backend/alembic/versions/20260812_0046-geo_monitoring_0045_run_workflow_mode.py` — forward-only `workflow_mode` column, check constraint, safe legacy backfill, and new-row server default.
- `backend/alembic/versions/20260811_0044-geo_monitoring_0043_run_workflow_finalization.py` — additive Run columns, status constraint, and legacy/new default transition.
- `backend/app/geo_monitoring/services/run_finalization.py` — prerequisite counts, durable finalize transaction, dispatch compensation, and finalize response model.
- `backend/app/geo_monitoring/services/run_citation_tracking.py` — citation-stage state transitions, dispatch/claim/complete/fail/skip logic, and status serialization.
- `backend/tests/geo_monitoring/test_run_finalization_api.py` — finalize API contract, prerequisite barrier, idempotency, and dispatch recovery.
- `backend/tests/geo_monitoring/test_run_citation_tracking_stage.py` — Run-scoped matching and state-service tests.
- `backend/tests/worker/test_run_citation_tracking_actor.py` — Actor claim, deterministic execution, failure, and duplicate-message tests.
- `backend/tests/geo_monitoring/test_run_finalization_concurrency.py` — PostgreSQL two-session proof of the Run-row persistence barrier and lock ordering.
- `docs/change-notes/run-workflow-finalization-citation-tracking.md` — monitoring feature-branch contract and lifecycle delta.

### Existing files to modify

- `backend/app/geo_monitoring/models.py` — four MonitorRun columns and citation status check constraint.
- `backend/app/geo_monitoring/schemas.py` — Run detail/progress/finalize response fields including `workflow_mode`.
- `backend/app/geo_monitoring/api/runs.py` — finalize endpoint.
- `backend/app/geo_monitoring/services/runs.py` — persist manual `collection_only`, finalize terminal collection state, route the next stage after commit, shared project-busy query, cancellation state.
- `backend/app/geo_monitoring/api/analysis.py` — enforce finalization before manual analysis and reuse the shared enqueue path.
- `backend/app/worker/actors/analysis.py` — enforce `full` plus finalization in automatic/force paths; never dispatch tracking after integrity publication.
- `backend/app/geo_monitoring/services/collection.py` — reject late writes after finalization.
- `backend/app/geo_monitoring/services/work_citation_tracking.py` — reusable Run-scoped deterministic matching plus one mode-aware fact-eligibility predicate for Run and live project queries.
- `backend/app/geo_monitoring/work_citation_schemas.py` — trigger/status response schemas.
- `backend/app/geo_monitoring/api/work_citation_tracking.py` — Run trigger and status endpoints.
- `backend/app/worker/actors/work_tracking.py` — add Run citation Actor while retaining independent link-check Actor.
- `backend/app/geo_monitoring/services/schedules.py` — use the shared project-busy predicate and initialize `full` plus tracking pending.
- `backend/tests/test_migration_baseline.py`, `backend/tests/test_migrations.py` — new migration chain/head and SQL contract.
- `backend/tests/geo_monitoring/test_work_citation_models.py` — ORM defaults and constraints.
- `backend/tests/geo_monitoring/test_run_lifecycle.py`, `backend/tests/worker/test_analysis_actor.py`, `backend/tests/geo_monitoring/test_analysis_api.py` — changed analysis trigger contract.
- `backend/tests/geo_monitoring/test_collection_contract.py` — finalized official/single-task persistence guard.
- `backend/tests/geo_monitoring/test_molizhishu_callback.py`, `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py` — finalized fact freeze.
- `backend/tests/geo_monitoring/test_fact_integrity.py` — integrity revocation invalidates a previously published tracking snapshot.
- `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` — trigger/status API and feature gate.
- `backend/tests/geo_monitoring/test_runs.py`, `backend/tests/scheduler/test_schedules_service.py` — project serial execution and new Run fields.
- `backend/tests/geo_monitoring/test_stop_monitoring.py`, `backend/tests/geo_monitoring/test_projects.py` — skipped terminal state on cancellation/deletion.
- `docs/geo-monitor/采集任务生命周期说明.md`, `docs/geo-monitor/分析任务生命周期说明.md` — replace collection-terminal auto-analysis with explicit finalize flow.

---

### Task 1: Persist the Workflow Barrier and Citation Stage on MonitorRun

**Files:**
- Create: `backend/alembic/versions/20260811_0044-geo_monitoring_0043_run_workflow_finalization.py`
- Modify: `backend/app/geo_monitoring/models.py:317-470`
- Modify: `backend/app/geo_monitoring/schemas.py:880-950`
- Modify: `backend/tests/test_migration_baseline.py:115-220,280-310`
- Modify: `backend/tests/test_migrations.py:790-825`
- Modify: `backend/tests/geo_monitoring/test_work_citation_models.py`
- Modify: `backend/tests/geo_monitoring/test_runs.py:825-875`

**Interfaces:**
- Produces ORM fields: `MonitorRun.workflow_finalized_at`, `citation_tracking_status`, `citation_tracking_started_at`, `citation_tracking_finished_at`.
- Produces API fields with identical names on `MonitorRunOut`, `RunDetailRead`, and `RunProgressOut`.
- Produces DB constraint `ck_geo_monitor_run_citation_tracking_status` for `pending|running|completed|failed|skipped`.
- Produces Alembic revision `geo_monitoring_0043` with `down_revision="geo_monitoring_0042"`.

- [ ] **Step 1: Add failing migration-chain and ORM contract tests**

Add the new migration filename to `EXPECTED_MIGRATIONS`, change the expected head, and add focused assertions:

```python
RUN_WORKFLOW_FINALIZATION_NAME = (
    "20260811_0044-geo_monitoring_0043_run_workflow_finalization.py"
)

def test_run_workflow_finalization_migration_extends_current_head():
    migration = (VERSIONS_DIR / RUN_WORKFLOW_FINALIZATION_NAME).read_text(
        encoding="utf-8"
    )
    assert 'revision = "geo_monitoring_0043"' in migration
    assert 'down_revision = "geo_monitoring_0042"' in migration
    for column in (
        "workflow_finalized_at",
        "citation_tracking_status",
        "citation_tracking_started_at",
        "citation_tracking_finished_at",
    ):
        assert f'"{column}"' in migration
    assert "ck_geo_monitor_run_citation_tracking_status" in migration
    assert "analysis_not_before_at" not in migration
    assert "collection_hard_deadline_at" not in migration
```

Add an ORM test that constructs a fresh `MonitorRun` and asserts the application default is `pending`, while the migration text explicitly backfills legacy rows to `skipped` before changing the new-row default to `pending`.

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_migration_baseline.py `
  backend\tests\geo_monitoring\test_work_citation_models.py
```

Expected: FAIL because the revision and MonitorRun fields do not exist.

- [ ] **Step 3: Add the SQLAlchemy fields and Pydantic output fields**

Use the existing naive storage-time convention:

```python
workflow_finalized_at: Mapped[datetime | None] = mapped_column(
    DateTime(), nullable=True
)
citation_tracking_status: Mapped[str] = mapped_column(
    String(30), default="pending", server_default="pending", nullable=False
)
citation_tracking_started_at: Mapped[datetime | None] = mapped_column(
    DateTime(), nullable=True
)
citation_tracking_finished_at: Mapped[datetime | None] = mapped_column(
    DateTime(), nullable=True
)
```

Add the check constraint to `MonitorRun.__table_args__`. Add the four fields to `MonitorRunOut`; add the same fields to `RunProgressOut` so the lightweight polling response exposes workflow/tracking progress. Update the exact-key assertion in `test_get_run_progress_reports_finished_over_total`.

- [ ] **Step 4: Write the additive migration**

The migration must:

1. add nullable timestamp columns;
2. add `citation_tracking_status` with a temporary `skipped` default so existing rows are safe;
3. add the check constraint;
4. set the final server default to `pending` for new rows;
5. downgrade by dropping the constraint and four columns in reverse order.

Use an explicit legacy-safe sequence equivalent to:

```python
op.add_column(
    "geo_monitor_run",
    sa.Column(
        "citation_tracking_status",
        sa.String(length=30),
        nullable=False,
        server_default="skipped",
    ),
)
with op.batch_alter_table("geo_monitor_run") as batch_op:
    batch_op.create_check_constraint(
        "ck_geo_monitor_run_citation_tracking_status",
        "citation_tracking_status IN "
        "('pending','running','completed','failed','skipped')",
    )
    batch_op.alter_column(
        "citation_tracking_status",
        existing_type=sa.String(length=30),
        server_default="pending",
    )
```

Use `op.batch_alter_table("geo_monitor_run")` for the check-constraint and final-default change so SQLite migration tests and PostgreSQL SQL generation follow one explicit implementation path. Lock the generated PostgreSQL SQL in `test_migrations.py`.

- [ ] **Step 5: Run focused model/migration tests and verify GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_migration_baseline.py `
  backend\tests\test_migrations.py `
  backend\tests\geo_monitoring\test_work_citation_models.py `
  backend\tests\geo_monitoring\test_runs.py::test_get_run_progress_reports_finished_over_total
```

Expected for this task in isolation: PASS and one Alembic head named `geo_monitoring_0043`. In the current worktree, the concurrent default-normal migration extends that revision, so the repository head is `geo_monitoring_0044`.

- [ ] **Step 6: Review checkpoint**

Run `git diff --check` and inspect only the Task 1 files. Do not stage or commit.

---

### Task 2: Add Minimal Citation-Stage State Primitives

**Files:**
- Create: `backend/app/geo_monitoring/services/run_citation_tracking.py`
- Create: `backend/tests/geo_monitoring/test_run_citation_tracking_stage.py`

**Interfaces:**
- Produces `build_tracking_payload(run: MonitorRun) -> dict[str, Any]`.
- Produces `mark_tracking_skipped(db: Session, run: MonitorRun, reason: str) -> None`.
- Produces `claim_tracking_run(db: Session, run_id: int) -> MonitorRun | None`; only `pending` is claimable.
- Produces `reset_failed_tracking_for_retry(db: Session, run: MonitorRun) -> None` for the explicit trigger path.
- Produces `complete_tracking_run(db: Session, run_id: int, snapshot: dict[str, Any]) -> None`.
- Produces `fail_tracking_run(db: Session, run_id: int, error: str) -> None`.
- Later Tasks extend this module with dispatch but must preserve these signatures.

- [ ] **Step 1: Write failing state-transition tests**

Import the existing deterministic graph helper with
`from tests.geo_monitoring.agents.test_graph import _seed_run`, then cover:

```python
def test_mark_tracking_skipped_records_reason_without_overwriting_result_json(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.result_json = {"other_key": "kept"}
    mark_tracking_skipped(db, run, "no_valid_answers")
    assert run.citation_tracking_status == "skipped"
    assert run.result_json["citation_tracking"]["skip_reason"] == "no_valid_answers"
    assert run.result_json["other_key"] == "kept"

def test_claim_tracking_run_is_compare_and_set_idempotent(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.citation_tracking_status = "pending"
    db.commit()
    first = claim_tracking_run(db, run.id)
    second = claim_tracking_run(db, run.id)
    assert first is not None
    assert second is None

def test_complete_tracking_run_preserves_unrelated_result_json(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.citation_tracking_status = "running"
    run.result_json = {"other_key": "kept"}
    db.commit()
    complete_tracking_run(db, run.id, {"citation_count": 0})
    db.refresh(run)
    assert run.result_json["other_key"] == "kept"
    assert run.citation_tracking_status == "completed"

def test_complete_tracking_run_rechecks_integrity_before_publish(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.workflow_finalized_at = now_store()
    run.analysis_status = "completed"
    run.fact_integrity_status = "failed"
    run.citation_tracking_status = "running"
    db.commit()
    complete_tracking_run(db, run.id, {"citation_count": 1})
    db.refresh(run)
    assert run.citation_tracking_status == "skipped"
    assert run.result_json["citation_tracking"]["skip_reason"] == (
        "fact_integrity_failed"
    )
```

Also test that failed cannot be claimed until `reset_failed_tracking_for_retry` changes it to pending; error text is sanitized/truncated using the project’s existing sanitizer.

- [ ] **Step 2: Run the new test file and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_citation_tracking_stage.py
```

Expected: import failure because the service does not exist.

- [ ] **Step 3: Implement the smallest state service**

Use Run-row locking and merge the nested JSON namespace rather than replacing `result_json`:

```python
def _merge_tracking_result(run: MonitorRun, **updates: Any) -> None:
    result_json = dict(run.result_json or {})
    tracking = dict(result_json.get("citation_tracking") or {})
    tracking.update(updates)
    result_json["citation_tracking"] = tracking
    run.result_json = result_json

def mark_tracking_skipped(
    db: Session, run: MonitorRun, reason: str
) -> None:
    run.citation_tracking_status = "skipped"
    run.citation_tracking_finished_at = now_store()
    _merge_tracking_result(run, skip_reason=reason, last_error=None)
    db.flush()
```

`claim_tracking_run` must use a locked current row and only transition `pending` to `running`. It increments `attempt_count`, sets started time, clears finished time, and commits before later deterministic work. `reset_failed_tracking_for_retry` locks a failed row, changes it to pending, clears current timestamps and `last_error`, and preserves `attempt_count`. `complete_tracking_run` locks the Run again and only publishes `completed` while the Run remains finalized, undeleted/uncancelled, analysis-ready, and integrity-passed; otherwise it discards the supplied snapshot and records `workflow_not_finalized`, `run_cancelled`, `analysis_failed`, or `fact_integrity_failed`.

- [ ] **Step 4: Run the state tests and verify GREEN**

Run the Task 2 test file. Expected: PASS.

- [ ] **Step 5: Review checkpoint**

Run `git diff --check`; inspect state transitions and JSON preservation. Do not stage or commit.

---

### Task 3: Move Normal Analysis Triggering to the Finalize Barrier

**Files:**
- Create: `backend/app/geo_monitoring/services/run_finalization.py`
- Create: `backend/tests/geo_monitoring/test_run_finalization_api.py`
- Modify: `backend/app/geo_monitoring/services/runs.py:138-310,367-430`
- Modify: `backend/app/geo_monitoring/api/runs.py:1-110`
- Modify: `backend/app/geo_monitoring/schemas.py:880-960`
- Modify: `backend/app/worker/actors/analysis.py:56-180`
- Modify: `backend/app/geo_monitoring/api/analysis.py:82-155`
- Modify: `backend/tests/geo_monitoring/test_run_lifecycle.py:100-200`
- Modify: `backend/tests/worker/test_analysis_actor.py:217-240,342-400,561-620`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py:1-85`

**Interfaces:**
- Produces `WorkflowBlockers` dataclass with `observation_count`, `attempt_count`, `provider_batch_count`, and `as_dict()`.
- Produces `WorkflowFinalizeResult` dataclass with `run: MonitorRun` and `analysis_queued: bool`.
- Produces `finalize_run_workflow(db: Session, run_id: int) -> WorkflowFinalizeResult`.
- Extends `maybe_enqueue_run_analysis(run_id, *, db=None, force=False, dispatch=None) -> bool`; `dispatch` defaults to `analyze_run.send` and exists for deterministic tests.
- Produces API `POST /runs/{run_id}/finalize` under both monitoring prefixes.
- Reuses the existing visible-Run lookup so missing, cross-tenant, project-mismatched, and soft-deleted Runs return `40400`; a visible cancelled Run returns `40910`.
- Finalization locks `MonitorRun FOR UPDATE` before inspecting or refreshing any child collection state and never performs Broker/Provider/LLM calls while holding the lock.

- [ ] **Step 1: Replace auto-enqueue expectations with failing barrier tests**

Change the existing collection-terminal tests so they assert aggregation without dispatch:

```python
def test_on_observation_terminal_only_refreshes_run(
    collection_env, session_factory, monkeypatch
):
    seeded = _seed_collection_run(session_factory)
    sent: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.analyze_run.send",
        lambda run_id: sent.append(run_id),
    )
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        observation.status = "success"
        observation.is_valid = True
        db.flush()
        on_observation_terminal(db, seeded["run_id"])
        assert (
            db.get(MonitorRun, seeded["run_id"]).collection_status
            == "completed"
        )
    assert sent == []
```

Add failing tests for `maybe_enqueue_run_analysis` and manual `/analyze`:

```python
def test_maybe_enqueue_requires_workflow_finalization(session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
        assert maybe_enqueue_run_analysis(run_id, db=db) is False

def test_manual_analyze_rejects_unfinalized_run(client, session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert response.status_code == 409
    assert response.json()["code"] == 40910
```

- [ ] **Step 2: Add failing finalize API tests**

Seed blockers independently and assert `40910` plus counts for:

- Observation `pending/running`;
- CollectionAttempt `pending/running/submitted`;
- ProviderBatch nonterminal;
- collection status nonterminal;
- visible cancelled Run (`40910`).

Separately assert nonexistent, cross-tenant, project-mismatched, and soft-deleted Runs are indistinguishable `40400`; tests must not query an unfiltered Run repository merely to reveal deletion.

Add the success/idempotency test:

```python
first = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")
second = client.post(f"/api/geo-monitoring/runs/{run_id}/finalize")
assert first.status_code == second.status_code == 200
assert first.json()["data"]["workflow_finalized_at"] == (
    second.json()["data"]["workflow_finalized_at"]
)
assert dispatched_run_ids == [run_id]
```

Add tests for zero valid answers (`analysis_status=skipped`, tracking skipped) and Broker dispatch failure (`50303`, finalized timestamp preserved, analysis reset to retryable `skipped`, repeat finalize dispatches again).

- [ ] **Step 3: Run the Task 3 tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_finalization_api.py `
  backend\tests\geo_monitoring\test_analysis_api.py `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\geo_monitoring\test_run_lifecycle.py
```

Expected: failures prove collection still auto-enqueues and finalize/gates are absent.

- [ ] **Step 4: Remove collection-terminal analysis dispatch**

Reduce `on_observation_terminal()` to:

```python
def on_observation_terminal(db: Session, run_id: int) -> None:
    run = run_repo.get_by_id(db, run_id)
    if run is None or run.is_deleted:
        return
    refresh_run_aggregation(db, run)
    db.commit()
```

Remove the now-invalid `previous_status`, the direct `maybe_enqueue_run_analysis()` call, and the currently unreferenced `retrigger_run_analysis_after_recovery()` function. Do not leave a force-analysis compatibility path that bypasses finalize.

- [ ] **Step 5: Implement prerequisite counting and finalize transaction**

In `run_finalization.py`, query exact monitoring-side blockers using three scalar count statements, one each for Observation, CollectionAttempt joined to Observation, and ProviderBatch:

```python
from app.geo_monitoring.services.collection import TERMINAL_BATCH_STATUSES

ACTIVE_OBSERVATION = ("pending", "running")
ACTIVE_ATTEMPT = ("pending", "running", "submitted")

@dataclass(frozen=True)
class WorkflowBlockers:
    observation_count: int
    attempt_count: int
    provider_batch_count: int

    @property
    def blocked(self) -> bool:
        return any((self.observation_count, self.attempt_count, self.provider_batch_count))
```

`finalize_run_workflow` must first load the tenant-visible Run, then lock that same undeleted Run row with `SELECT ... FOR UPDATE`. Only after holding the Run lock may it count or lock Observation, CollectionAttempt, and ProviderBatch state, refresh aggregation, and reject blockers/nonterminal collection with `40910`. It writes the first `workflow_finalized_at`, merges `result_json.workflow_finalize`, and commits before calling `maybe_enqueue_run_analysis` outside the finalize transaction. Repeated finalize calls reuse the original timestamp and enqueue only when the persisted analysis state is retryable; they never reopen collection writes.

The finalize transaction must follow the shared order `MonitorRun -> ProviderBatch/Observation -> CollectionAttempt/ObservationCitation`. It must not lock `MonitorProject`; project locking is reserved for create/cancel/reactivate serialization. There are no external calls within the locked transaction.

On dispatch exception, start a new short transaction, conditionally reset a still-unexecuted `analysis_status="pending"` to `skipped`, write `result_json.analysis_runtime.analysis_dispatch_error`, and raise `BusinessException("分析任务投递失败", code=50303, status_code=503)`.

- [ ] **Step 6: Add finalization to every analysis entry point**

At the top of `maybe_enqueue_run_analysis` and `trigger_run_analysis`, enforce:

```python
# Internal enqueue helper:
if run.workflow_finalized_at is None:
    return False

# HTTP trigger service:
if run.workflow_finalized_at is None:
    raise BusinessException(
        code=40910,
        message="项目流程尚未收尾，不能开始分析",
        status_code=409,
    )
```

The internal helper returns `False`; the HTTP API raises `40910`. `force=True` must still pass this check. A visible cancelled Run also raises/returns the cancelled outcome rather than queuing. When there are no valid answers, call `mark_tracking_skipped(db, run, "no_valid_answers")` before committing analysis skipped.

- [ ] **Step 7: Add the finalize route and response schema**

Add `RunFinalizeOut`:

```python
class RunFinalizeOut(BaseModel):
    run_id: int
    workflow_finalized: bool
    workflow_finalized_at: datetime
    analysis_queued: bool
    analysis_status: str
    citation_tracking_status: str
```

Add `@router.post("/runs/{run_id}/finalize")`, call the service, and return the standard success envelope. Do not create a second v1 router; existing router composition provides both prefixes.

- [ ] **Step 8: Run Task 3 tests and verify GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_finalization_api.py `
  backend\tests\geo_monitoring\test_analysis_api.py `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\geo_monitoring\test_run_lifecycle.py
```

Expected: PASS.

- [ ] **Step 9: Review checkpoint**

Search `rg -n "maybe_enqueue_run_analysis" backend/app` and verify every remaining caller is finalization-aware. Run `git diff --check`. Do not stage or commit.

---

### Task 4: Enforce the Shared Persistence Barrier at Every Collection Write

**Files:**
- Modify: `backend/app/geo_monitoring/services/collection.py:600-980,1647-1825`
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py:231-380`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_callback.py:455-760`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py:1100-1380`
- Modify: `backend/tests/worker/test_analysis_actor.py:180-240`
- Create: `backend/tests/geo_monitoring/test_run_finalization_concurrency.py`

**Interfaces:**
- Produces a shared collection write-context helper (exact name may follow local conventions) that resolves the owning Run and acquires `MonitorRun FOR UPDATE` before locking/mutating Observation, ProviderBatch, CollectionAttempt, or ObservationCitation.
- Produces `_run_accepts_collection_writes(run: MonitorRun | None) -> bool` as the single state predicate inside `collection.py`; the predicate is only trusted after the Run lock is held.
- Provider callback returns `MolizhishuCallbackResult(outcome="ignored", message="run workflow finalized")` after finalization.
- Official/single-task late success or failure returns without mutating Observation, Attempt, Citation, or Run aggregation.
- Proves the barrier with a PostgreSQL two-session test; SQLite unit tests remain useful for state coverage but are not accepted as evidence for `FOR UPDATE` behavior.

- [ ] **Step 1: Write failing official-write and callback freeze tests**

Cover both paths:

```python
def test_success_write_ignores_finalized_run(session_factory, tmp_path):
    runtime = _make_collection_runtime(session_factory, tmp_path)
    collection_service.configure_runtime(runtime)
    try:
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            snapshot = _observation_snapshot(db, seeded)
            run = db.get(MonitorRun, seeded["run_id"])
            run.workflow_finalized_at = now_store()
            db.commit()

        collection_service.persist_observation_success(
            snapshot,
            _molizhishu_platform_answer(
                citations=[{"url": "https://example.com/late"}]
            ),
        )

        with session_factory() as db:
            observation = db.get(Observation, seeded["observation_id"])
            citation_count = db.scalar(
                select(func.count())
                .select_from(ObservationCitation)
                .where(ObservationCitation.observation_id == observation.id)
            )
            assert observation.status == "running"
            assert citation_count == 0
    finally:
        collection_service.reset_runtime()

def test_callback_ignores_finalized_run(session_factory, tmp_path):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        db.commit()
    payload = _completed_callback_payload(
        task_id=seeded["provider_task_id"],
        subtask_id=seeded["provider_subtask_id"],
    )
    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(db, payload)
        assert result.outcome == "ignored"
        assert "workflow finalized" in (result.message or "")
```

Also prove no Attempt provider status, ProviderBatch counters, or Citation rows change.

- [ ] **Step 2: Run callback/provider tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_collection_contract.py `
  backend\tests\geo_monitoring\test_molizhishu_callback.py `
  backend\tests\geo_monitoring\test_molizhishu_provider_batch.py
```

Expected: finalized Run currently accepts late recovery or writes.

- [ ] **Step 3: Refactor every collection mutation to the Run-first lock order**

Before changing facts in each path, resolve the parent Run ID without locking a child row, acquire `MonitorRun FOR UPDATE`, check the finalized/cancelled/deleted predicate, and only then lock or mutate child rows in this order: `ProviderBatch/Observation`, followed by `CollectionAttempt/ObservationCitation`. Apply this to:

- `claim_observation`;
- `persist_observation_success`;
- `persist_observation_failure`;
- `apply_observation_provider_result` before pending/failure/completed branches;
- ProviderBatch callback aggregation before updating batch raw result/counters and before any Observation mutation.

Use one predicate:

```python
def _run_accepts_collection_writes(run: MonitorRun | None) -> bool:
    return bool(
        run is not None
        and not run.is_deleted
        and run.status != "cancelled"
        and run.workflow_finalized_at is None
    )
```

Do not turn ignored late data into a new failure. Log only Run/Observation IDs and the controlled reason. Remove any child-first `with_for_update()` sequence that subsequently reads/locks the Run; a plain unlocked pre-read may be used only to discover the owning Run ID and must be revalidated after acquiring the Run lock.

The required race semantics are:

- writer locks Run first: it commits the fact mutation; finalization waits, then counts the latest committed facts;
- finalizer locks Run first: writer waits, reloads the finalized Run, and exits ignored without mutating facts;
- neither side performs external calls while the Run lock is held.

- [ ] **Step 4: Remove recovery-time force analysis assumptions**

Update callback/provider tests that currently monkeypatch `maybe_enqueue_run_analysis`. Before finalize, recovery may update collection facts but must not analyze; after finalize, recovery is ignored. Delete compatibility comments/tests that expect callback recovery to force completed analysis.

- [ ] **Step 5: Run Task 4 tests and verify GREEN**

Run the two callback files plus:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\geo_monitoring\test_stop_monitoring.py
```

Expected: PASS; stop-monitoring behavior remains unchanged.

- [ ] **Step 6: Add and run the PostgreSQL two-session barrier proof**

Create a test that uses two independent SQLAlchemy Sessions against a PostgreSQL test database. In one case, pause the collection writer after it locks the Run and prove finalize blocks until the writer commits, then observes the terminal child state. In the inverse case, pause finalize after it locks the Run and prove a late writer blocks, then returns ignored after finalize commits without inserting/updating ObservationCitation/Attempt/provider counters.

Mark the test with the repository's PostgreSQL integration marker/fixture if one exists. If no PostgreSQL test fixture exists, add the smallest opt-in fixture driven by an explicit test database URL; it must skip with a clear reason when PostgreSQL is unavailable and must never fall back to production `DATABASE_URL`. The final verification environment must run this test against PostgreSQL before the persistence barrier is declared concurrency-verified.

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_finalization_concurrency.py
```

Expected on the PostgreSQL verification environment: PASS for both interleavings.

- [ ] **Step 7: Review checkpoint**

Use `rg` to inspect every assignment to `Observation.status`, every ProviderBatch/Attempt state mutation, and every Citation insertion in `collection.py`; verify all paths acquire the Run before a mutable child row and then apply the finalized-Run guard. Do not stage or commit.

---

### Task 5: Compute and Execute Run-Scoped Citation Tracking

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:350-450,760-840`
- Modify: `backend/app/geo_monitoring/services/run_citation_tracking.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/worker/actors/analysis.py:211-280`
- Modify: `backend/tests/geo_monitoring/test_run_citation_tracking_stage.py`
- Create: `backend/tests/worker/test_run_citation_tracking_actor.py`
- Modify: `backend/tests/worker/test_analysis_actor.py:727-875`

**Interfaces:**
- Produces `compute_run_citation_snapshot(db: Session, *, project_id: int, run_id: int, inventory_evaluated_at: datetime) -> dict[str, Any]` in the existing work-citation query service.
- Produces `maybe_enqueue_tracking(db: Session, run_id: int, *, dispatch=None, allow_failed=False) -> bool`.
- Produces Dramatiq Actor `track_run_citations(run_id: int)` in the already deployed `work_tracking` module/queue.
- Superseded by Tasks 10–12: Analysis Actor never calls `maybe_enqueue_tracking`; the project owner calls the public trigger after the required gate is met.
- The Actor records `citation_tracking_started_at` before matching; the TrackedWork/alias inventory visible at that instant is the inventory evaluated by one SQL statement/CTE or one database consistency snapshot.

- [ ] **Step 1: Write failing Run-scope matching tests**

Seed two eligible Runs in the same project with overlapping tracked URLs. Assert the snapshot for Run A excludes Run B:

```python
snapshot = compute_run_citation_snapshot(
    db,
    project_id=project.id,
    run_id=run_a.id,
    inventory_evaluated_at=tracking_started_at,
)
assert snapshot == {
    "tracked_work_count": 2,
    "cited_work_count": 1,
    "citation_count": 1,
    "citing_prompt_count": 1,
}
```

Add cases for invalid Observation, `is_citation=false`, another tenant/project, duplicate citations for the same `(work_id, observation_id)`, zero works, and zero matches.

Also add a boundary case where a work/alias is created after workflow finalization but before tracking claim: it must be included. A work/alias created after `citation_tracking_started_at` must be excluded. Assert the published snapshot includes the exact `inventory_evaluated_at` used for the query.

- [ ] **Step 2: Run the matching tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_citation_tracking_stage.py
```

Expected: import failure for missing `compute_run_citation_snapshot`.

- [ ] **Step 3: Factor the existing matching predicate without changing read APIs**

Extract reusable condition construction so both date-range APIs and Run execution share:

- project/tenant/soft-delete checks;
- `Observation.status="success"` and `is_valid=true`;
- `ObservationCitation.is_citation=true`;
- URL hash/version and legacy normalized URL fallback;
- analysis/integrity eligibility.

The Run function adds `Observation.run_id == run_id` and performs deterministic distinct counts. It must not call the existing summary HTTP layer or use date boundaries as a proxy for Run identity. Do not freeze the TrackedWork/alias inventory at `workflow_finalized_at`; evaluate inventory as of `citation_tracking_started_at`.

Tracked-work totals and matched counts must come from one SQL statement/CTE, or from statements executed inside one explicit database consistency snapshot whose boundary is documented and tested. Do not mix a work count from one visibility point with match rows from another.

- [ ] **Step 4: Write failing Actor and analysis-chain tests**

Define the ready-Run fixture in the new stage test file, using the same
`_seed_run` helper imported in Task 2:

```python
@pytest.fixture
def tracking_ready_run_id(session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        run.analysis_status = "completed"
        run.fact_integrity_status = "passed"
        run.citation_tracking_status = "pending"
        db.commit()
        return run.id
```

Then cover:

```python
def test_track_run_citations_completes_zero_snapshot(
    tracking_ready_run_id, session_factory, monkeypatch
):
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        lambda db, project_id, run_id, inventory_evaluated_at: {
            "tracked_work_count": 0,
            "cited_work_count": 0,
            "citation_count": 0,
            "citing_prompt_count": 0,
        },
    )
    track_run_citations.fn(tracking_ready_run_id)
    with session_factory() as db:
        run = db.get(MonitorRun, tracking_ready_run_id)
        assert run.citation_tracking_status == "completed"
        assert run.result_json["citation_tracking"]["citation_count"] == 0

def test_duplicate_tracking_message_executes_once(
    tracking_ready_run_id, session_factory, monkeypatch
):
    calls: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.work_tracking.compute_run_citation_snapshot",
        lambda db, project_id, run_id, inventory_evaluated_at: calls.append(run_id) or {
            "tracked_work_count": 0,
            "cited_work_count": 0,
            "citation_count": 0,
            "citing_prompt_count": 0,
        },
    )
    track_run_citations.fn(tracking_ready_run_id)
    track_run_citations.fn(tracking_ready_run_id)
    assert calls == [tracking_ready_run_id]
```

In `backend/tests/geo_monitoring/test_run_citation_tracking_stage.py`, add named tests `test_tracking_actor_records_sanitized_failure`, `test_completed_analysis_dispatches_tracking_after_integrity_passed`, `test_integrity_failure_marks_tracking_skipped`, `test_analysis_failure_marks_tracking_skipped`, and `test_feature_disabled_marks_tracking_skipped_after_analysis`. Assert `failed` plus a sanitized `last_error` for the first test, one dispatched Run ID for the second, and `skipped` plus `fact_integrity_failed`, `analysis_failed`, or `feature_disabled` for the final three tests.

Add `partial_success` as an accepted analysis terminal state. Parameterize completion publication over every gate (finalized, undeleted, not cancelled, analysis ready, integrity passed) and assert an invalid completion never overwrites `attempt_count`, `started_at`, `last_error`, `skip_reason`, `invalidated_at`, or other lifecycle metadata with fields supplied by the computed snapshot.

- [ ] **Step 5: Implement dispatch and Actor execution**

In `run_citation_tracking.py`, check gates before dispatch:

```python
READY_ANALYSIS = frozenset({"completed", "partial_success"})

def maybe_enqueue_tracking(
    db: Session,
    run_id: int,
    *,
    dispatch: Callable[[int], None] | None = None,
    allow_failed: bool = False,
) -> bool:
    run = db.scalar(
        select(MonitorRun)
        .where(MonitorRun.id == run_id, MonitorRun.is_deleted.is_(False))
        .with_for_update()
    )
    if run is None or run.workflow_finalized_at is None:
        return False
    if run.status == "cancelled":
        mark_tracking_skipped(db, run, "run_cancelled")
        db.commit()
        return False
    if run.analysis_status not in READY_ANALYSIS:
        return False
    if run.fact_integrity_status != "passed":
        return False
    if not get_settings().WORK_CITATION_TRACKING_ENABLED:
        mark_tracking_skipped(db, run, "feature_disabled")
        db.commit()
        return False
    if run.citation_tracking_status == "failed" and allow_failed:
        reset_failed_tracking_for_retry(db, run)
    if run.citation_tracking_status != "pending":
        return False
    db.commit()

    if dispatch is None:
        from app.worker.actors.work_tracking import track_run_citations

        dispatch = track_run_citations.send
    try:
        dispatch(run_id)
    except Exception as exc:
        fail_tracking_run(db, run_id, str(exc))
        raise
    return True
```

If the feature is disabled, mark skipped with `feature_disabled`. If analysis/integrity has permanently failed, mark skipped with the exact reason. Pending upstream state remains pending and is not treated as an error. `claim_tracking_run` accepts only `pending -> running`; a failed stage must be explicitly reset to pending by a permitted trigger, and a skipped stage is never trigger-recoverable.

Add the Actor to `backend/app/worker/actors/work_tracking.py` so the existing deployed worker imports it:

```python
@dramatiq.actor(queue_name="work_tracking", max_retries=0)
def track_run_citations(run_id: int) -> None:
    with SessionLocal() as db:
        run = claim_tracking_run(db, run_id)
        if run is None:
            return
        try:
            snapshot = compute_run_citation_snapshot(
                db,
                project_id=run.project_id,
                run_id=run.id,
                inventory_evaluated_at=run.citation_tracking_started_at,
            )
            complete_tracking_run(db, run.id, snapshot)
        except Exception as exc:
            fail_tracking_run(db, run_id, str(exc))
            raise
```

Use the existing `work_tracking` queue but keep link-check and Run-tracking services independent.

- [ ] **Step 6: Chain tracking after integrity publication**

Superseded by Tasks 10–12: after successful integrity publication, leave tracking pending. In analysis exception and integrity-failure paths retain `mark_tracking_skipped` with `analysis_failed` or `fact_integrity_failed`. The project owner owns the later public trigger call.

- [ ] **Step 7: Run Task 5 tests and verify GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_citation_tracking_stage.py `
  backend\tests\worker\test_run_citation_tracking_actor.py `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py
```

Expected: PASS and existing citation statistics remain unchanged.

- [ ] **Step 8: Review checkpoint**

Search the new Actor/service for `http`, `llm`, `adapter`, and `check_tracked_work_link`; verify no external matching dependency was introduced. Do not stage or commit.

---

### Task 6: Expose Citation Tracking Trigger and Status APIs

**Files:**
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/run_citation_tracking.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Produces `POST /projects/{project_id}/citation-tracking/runs/{run_id}/trigger`.
- Produces `GET /projects/{project_id}/citation-tracking/runs/{run_id}`.
- Produces `CitationTrackingRunData` and `CitationTrackingRunResponse` Pydantic schemas.
- Reuses `run_id` as the task identity; no `tracking_run_id` or retry endpoint.

- [ ] **Step 1: Write failing API contract tests**

Cover both API prefixes, feature disabled, auth/tenant hiding, Run-project mismatch, soft-deleted Run, visible cancelled Run, unfinalized gate, upstream analysis/integrity gate, pending dispatch, duplicate running/completed calls, skipped terminal behavior, failed retry, and same-project newer Run conflict.

Lock response fields:

```python
assert set(data) == {
    "run_id",
    "project_id",
    "status",
    "workflow_finalized_at",
    "analysis_status",
    "fact_integrity_status",
    "started_at",
    "finished_at",
    "attempt_count",
    "result",
    "last_error",
    "skip_reason",
    "queued",
}
```

For GET, set `queued=False`; for POST, `queued` means this request actually sent a new message.

- [ ] **Step 2: Run focused API tests and verify RED**

Run the work-citation API file. Expected: routes return 404.

- [ ] **Step 3: Add Pydantic schemas and serialization**

Define `CitationTrackingRunData` with nullable timestamps and result/error fields, then wrap it with the project’s generic `ResponseModel`.

Implement `build_tracking_payload(run)` as the single serializer used by GET and POST; extract `attempt_count`, counts, `last_error`, and `skip_reason` from `result_json.citation_tracking`.

- [ ] **Step 4: Add trigger/status routes**

The existing router-level feature dependency automatically protects both routes. Both handlers must:

1. call `service.ensure_project_access`;
2. load the visible Run;
3. require `run.project_id == project_id`, otherwise `40400`; nonexistent, cross-tenant, mismatched, and soft-deleted Runs remain the same `40400`;
4. invoke `maybe_enqueue_tracking(db, run_id, allow_failed=True)` for POST;
5. reject visible cancelled or unfinalized/not-ready Run with `40910`;
6. treat `completed` and `running` as idempotent no-new-dispatch responses; treat `skipped` as terminal and not trigger-recoverable;
7. before retrying failed, lock Project then the selected Run and reject if another active Run exists;
8. return the standard success envelope.

- [ ] **Step 5: Run Task 6 tests and verify GREEN**

Run the work-citation API file plus domain-boundary tests. Expected: PASS under both monitoring prefixes; geo-generate prefix remains 404.

- [ ] **Step 6: Review checkpoint**

Verify the existing router is already registered in `api/__init__.py`; do not add a parallel router. Run `git diff --check`. Do not stage or commit.

---

### Task 7: Serialize Project Reactivation, Cancellation, and Integrity Revocation

**Files:**
- Modify: `backend/app/geo_monitoring/services/runs.py:138-180,367-430,544-620`
- Modify: `backend/app/geo_monitoring/services/schedules.py:25-40,590-740`
- Modify: `backend/tests/geo_monitoring/test_runs.py`
- Modify: `backend/tests/scheduler/test_schedules_service.py:431-475`
- Modify: `backend/tests/geo_monitoring/test_stop_monitoring.py`
- Modify: `backend/tests/geo_monitoring/test_projects.py:270-340`
- Modify: `backend/app/geo_monitoring/api/analysis.py`
- Modify: `backend/app/worker/actors/analysis.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py`
- Modify: `backend/tests/worker/test_analysis_actor.py`
- Modify: `backend/tests/geo_monitoring/test_fact_integrity.py`

**Interfaces:**
- Produces shared `find_blocking_project_run(db: Session, project_id: int, *, exclude_run_id: int | None = None) -> MonitorRun | None` in `services/runs.py`.
- Manual and scheduled Run creation both lock `MonitorProject` and call the shared predicate.
- Active means collection not terminal, or `analysis_status in {pending,running}`, or `citation_tracking_status in {pending,running}`.
- Manual/force reanalysis and failed tracking retry use the same Project lock and active-Run predicate before locking/reactivating the chosen Run.
- Existing cancellation handles a collection-terminal, unfinalized Run as whole-workflow cancellation while preserving all collection facts and the real collection status.
- Integrity audit revocation marks tracking skipped with `fact_integrity_revoked` and `invalidated_at` without erasing the old snapshot.

- [ ] **Step 1: Write failing manual and scheduled blocking tests**

Add cases where the previous Run has collection terminal but:

- `workflow_finalized_at=None`, tracking pending;
- analysis pending/running;
- tracking pending/running;
- tracking completed/failed/skipped.

Expected behavior:

```python
assert create_manual_run_during_pending_tracking.status_code == 409
assert fire_schedule_during_pending_tracking is None
assert execution_log.skip_reason == "running_run_exists"
assert create_after_tracking_terminal.status_code == 200
```

Add a concurrency-oriented service test that acquires the project row lock and proves the second creator observes the first Run before insertion.

Also write failing tests for:

- cancelling a collection-terminal, unfinalized Run preserves `collection_status`, Observation/Attempt/Citation facts, and counters, but sets `run.status=cancelled`, analysis skipped, tracking skipped with `run_cancelled`, records `result_json.workflow_cancel`, releases the project, and makes later finalize return `40910`;
- manual/force reanalysis rejects when the same project has another active Run;
- permitted reanalysis changes analysis to pending, resets any terminal tracking state (`completed`, `failed`, or `skipped`) to pending, clears the current tracking timestamps/error/skip reason, preserves `attempt_count` and prior audit history, commits, then dispatches analysis outside the locks;
- an integrity audit changing passed to failed records `fact_integrity_revoked` and `invalidated_at`, leaves the historical snapshot available for audit, and excludes it from live valid results;
- only a later successful reanalysis/integrity pass can publish a new valid tracking snapshot.

- [ ] **Step 2: Run Run/schedule tests and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_runs.py `
  backend\tests\scheduler\test_schedules_service.py
```

Expected: collection-terminal tracking-pending Run currently does not block.

- [ ] **Step 3: Implement the shared active-flow query**

Use one OR predicate:

```python
or_(
    MonitorRun.status.notin_(RUN_TERMINAL_STATUSES),
    MonitorRun.analysis_status.in_(("pending", "running")),
    MonitorRun.citation_tracking_status.in_(("pending", "running")),
)
```

Always filter `project_id` and `is_deleted=false`. Manual and scheduled creation lock the `MonitorProject` row before this query. Replace Scheduler’s status-only `_find_running_project_run`; preserve its existing skipped execution-log behavior and idempotency key flow.

- [ ] **Step 4: Initialize and cancel tracking state consistently**

Set `citation_tracking_status="pending"` explicitly in the manual `MonitorRun` constructor in `services/runs.py` and the scheduled `MonitorRun` constructor in `services/schedules.py`. In cancel, stop-monitoring, and project deletion paths set tracking skipped with `run_cancelled` before commit/soft-delete. Do not depend solely on server defaults.

Replace the existing early return for a collection-terminal Run when `workflow_finalized_at IS NULL`: lock Project then Run, preserve collection facts/counts and the real `collection_status`, set `run.status="cancelled"`, set analysis skipped, mark tracking skipped with `run_cancelled`, merge a `result_json.workflow_cancel` audit record, and commit. Do not add a parallel abandon endpoint. An already fully terminal workflow remains idempotent under the existing cancel contract.

- [ ] **Step 5: Enforce failed-retry project isolation**

Before `allow_failed=True` tracking retry, lock Project then the selected Run and use the same active query with `exclude_run_id=run.id`. If another active Run exists, leave the old Run failed and raise `40910`.

- [ ] **Step 6: Reactivate analysis and tracking as one serialized workflow**

Refactor manual `/analyze`, force reanalysis, and recovery reanalysis through one preparation service. It must:

1. enforce tenant-visible, undeleted, non-cancelled, finalized Run gates;
2. lock `MonitorProject FOR UPDATE`, reject another active Run, then lock the selected `MonitorRun FOR UPDATE`;
3. reject if this Run's citation tracking is currently pending/running;
4. set analysis pending and reset terminal tracking to pending;
5. clear current `citation_tracking_started_at`, `citation_tracking_finished_at`, `last_error`, `skip_reason`, and `invalidated_at`, while preserving `attempt_count` and append-only/history audit metadata;
6. commit before dispatching analysis; compensate a Broker failure without reopening collection writes.

This rule applies to reanalysis from `analysis_failed`, `fact_integrity_failed`, and previously completed/forced states so the new analysis can always generate a fresh tracking snapshot.

- [ ] **Step 7: Propagate integrity revocation**

When `audit_recent_eligible_run_integrity` (or its current equivalent) changes `fact_integrity_status` from passed to failed, transition the citation stage to skipped with `skip_reason="fact_integrity_revoked"` and set `invalidated_at`. Preserve counts/snapshot/history for audit, but make serializers and live citation queries treat the result as invalid. Do not allow the tracking trigger alone to recover this skipped state; recovery requires reanalysis and a new integrity pass.

- [ ] **Step 8: Run Task 7 tests and verify GREEN**

Run Run, schedule, stop-monitoring, project, analysis API/Actor, and fact-integrity tests. Expected: PASS.

- [ ] **Step 9: Review checkpoint**

Search for every `MonitorRun(` constructor under `backend/app` and test fixtures. Production manual/scheduled constructors must explicitly initialize pending; legacy/test fixtures may rely on server defaults only when the test intentionally covers them. Search every analysis dispatch and tracking reset to confirm it passes the shared Project/Run gate. Review cancel and integrity audit diffs for fact preservation. Do not stage or commit.

---

### Task 8: Synchronize Lifecycle Documentation and Run Final Verification

**Files:**
- Create: `docs/change-notes/run-workflow-finalization-citation-tracking.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/分析任务生命周期说明.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Verify only: `docs/API接口文档.md`, `docs/原型功能_API映射整合精简版.md`

**Interfaces:**
- Produces a feature-branch change-note for later integration into monitoring master documents.
- Documents the operational call order: collect → external prerequisites → finalize → analysis → integrity → citation tracking.

- [ ] **Step 1: Write the change-note and lifecycle updates**

The change-note must include:

- endpoint additions and response/error semantics (`40910`, `50303`);
- four MonitorRun fields and migration revision;
- removal of collection-terminal auto-analysis;
- no time window/Scheduler/hard deadline;
- fact freeze after finalize;
- project blocking until tracking terminal;
- Run-first shared persistence lock and the PostgreSQL concurrency verification requirement;
- collection-terminal unfinalized cancellation semantics;
- analysis reactivation resetting terminal tracking while preserving attempt/history;
- inventory evaluation at tracking start and one-snapshot consistency;
- integrity revocation invalidating an old tracking snapshot;
- `40400` hidden-resource versus `40910` visible-cancelled semantics;
- existing work-link checking unchanged;
- tests executed and deployment/config impact.

Update the collection lifecycle sequence diagram and checklist so `on_observation_terminal` stops at aggregation, then show `POST /runs/{id}/finalize`. Document the Run-first lock barrier for collection writes/finalize and clarify that removing the project window does not remove Provider timeouts, Worker safety limits, or existing analysis stale protection. Update the analysis lifecycle state diagram and “当前实现边界” table so automatic entry means “finalize-triggered”, not “采集终态自动入队”. Document cancellation, reanalysis reset, tracking-start inventory boundary, and integrity invalidation. Fix touched internal links to `docs/geo-monitor/采集任务生命周期说明.md` and `docs/geo-monitor/分析任务生命周期说明.md`.

Update `作品引用追踪前端对接接口文档.md` from nine to eleven public interfaces and document the new GET/POST Run tracking paths, both monitoring prefixes, response fields including `queued`, `40400`/`40910` semantics, pending/running/completed/skipped behavior, failed retry, and the Phase A/Phase B visibility contract for `status`, `attempt_count`, and `citation_tracking_started_at`.

- [ ] **Step 2: Run focused formatting and document checks**

Run:

```powershell
rg -n "采集终态自动入队|maybe_enqueue_run_analysis 自动入队|60 分钟|120 分钟" `
  docs\geo-monitor\采集任务生命周期说明.md `
  docs\geo-monitor\分析任务生命周期说明.md `
  docs\change-notes\run-workflow-finalization-citation-tracking.md
git diff --check
```

Expected: no stale auto-trigger/time-window claims; no whitespace errors.

- [ ] **Step 3: Run migration verification**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: exactly one current repository head and successful SQL generation without connecting to a real database. With the concurrently added default-normal migration present, the chain is `geo_monitoring_0043 -> geo_monitoring_0044` and the expected head is `geo_monitoring_0044`.

- [ ] **Step 4: Run the complete targeted regression**

Run each command with a maximum tool timeout of 60 seconds; split files further rather than raising the timeout:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_migration_baseline.py `
  backend\tests\test_migrations.py `
  backend\tests\geo_monitoring\test_run_finalization_api.py `
  backend\tests\geo_monitoring\test_run_citation_tracking_stage.py

backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\worker\test_run_citation_tracking_actor.py `
  backend\tests\geo_monitoring\test_analysis_api.py `
  backend\tests\geo_monitoring\test_run_lifecycle.py

backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_molizhishu_callback.py `
  backend\tests\geo_monitoring\test_molizhishu_provider_batch.py `
  backend\tests\geo_monitoring\test_stop_monitoring.py

backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py `
  backend\tests\geo_monitoring\test_work_citation_models.py `
  backend\tests\geo_monitoring\test_work_citation_domain_boundary.py `
  backend\tests\geo_monitoring\test_work_link_checker.py

backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_runs.py `
  backend\tests\geo_monitoring\test_projects.py `
  backend\tests\scheduler\test_schedules_service.py `
  backend\tests\scheduler\test_schedule_jobs.py
```

Expected: all PASS; no real Provider, LLM, work URL, or paid service is contacted.

- [ ] **Step 5: Run the PostgreSQL concurrency acceptance test**

Against the explicitly configured non-production PostgreSQL test database, run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_finalization_concurrency.py
```

Expected: PASS, not skipped. If a PostgreSQL test database is unavailable, report the persistence-barrier concurrency acceptance as unverified and do not claim complete verification; SQLite results cannot replace this check.

- [ ] **Step 6: Run the broader monitoring regression**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

If it exceeds the 60-second execution limit, split by subdirectory/file groups and record every result; do not silently omit failures.

- [ ] **Step 7: Final scope and safety review**

Verify:

```powershell
git status --short
git diff --check
rg -n "analysis_not_before_at|collection_hard_deadline_at|citation_tracking_heartbeat_at|citation_tracking_next_attempt_at" backend docs
rg -n "provider_callback_url" backend/app/geo_monitoring
```

Expected:

- only the approved files changed;
- no forbidden time fields or Scheduler flow exist;
- `provider_callback_url` remains inbound Provider configuration, not workflow completion;
- no sensitive key/token/example credential was added;
- unrelated user files remain untouched;
- `.codegraph/` is absent, so no CodeGraph sync is required.

- [ ] **Step 8: Review checkpoint**

Summarize actual tests, migration output, changed contracts, and any remaining risk. Do not stage or commit unless the user separately authorizes it.

---

### Task 9: Persist Immutable Run Workflow Mode

**Files:**
- Create: `backend/alembic/versions/20260812_0046-geo_monitoring_0045_run_workflow_mode.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/app/geo_monitoring/services/schedules.py`
- Modify: `backend/tests/test_migration_baseline.py`
- Modify: `backend/tests/test_migrations.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_models.py`
- Modify: `backend/tests/geo_monitoring/test_runs.py`
- Modify: `backend/tests/scheduler/test_schedules_service.py`

**Interfaces:**
- Produces `MonitorRun.workflow_mode: str` constrained to `full|collection_only`.
- Manual Run constructors produce `collection_only`; scheduled/automatic constructors produce `full`.
- Run detail, progress, finalize, and citation-stage status payloads expose `workflow_mode`.

- [ ] **Step 1: Write failing migration, ORM, constructor, and schema tests**

Add named tests that assert the new revision is `geo_monitoring_0045` with `down_revision="geo_monitoring_0044"`, the constraint accepts only the two modes, and production constructors set exact values:

```python
def test_manual_run_uses_collection_only_workflow(db, run_payload):
    run = create_run(db, run_payload)
    assert run.workflow_mode == "collection_only"
    assert run.analysis_status == "skipped"
    assert run.fact_integrity_status is None


def test_scheduled_run_uses_full_workflow(db, schedule_setup):
    schedule, planned = schedule_setup
    run = schedule_service.fire_schedule(db, schedule.id, planned)
    assert run.workflow_mode == "full"
    assert run.analysis_status == "skipped"
    assert run.fact_integrity_status == "pending"
```

Also assert `workflow_mode` is returned by `MonitorRunOut`, `RunProgressOut`, `RunFinalizeOut`, and `CitationTrackingRunData`.

- [ ] **Step 2: Run focused tests and verify RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_migration_baseline.py `
  backend\tests\test_migrations.py `
  backend\tests\geo_monitoring\test_work_citation_models.py `
  backend\tests\geo_monitoring\test_runs.py `
  backend\tests\scheduler\test_schedules_service.py `
  --basetemp .pytest-tmp\workflow-mode-red
```

Expected: FAIL because `workflow_mode` and migration `geo_monitoring_0045` do not exist.

- [ ] **Step 3: Add the forward-only migration and ORM/schema field**

Implement the revision without editing the already-created `geo_monitoring_0043` or `geo_monitoring_0044` revisions:

```python
revision = "geo_monitoring_0045"
down_revision = "geo_monitoring_0044"


def upgrade() -> None:
    with op.batch_alter_table("geo_monitor_run") as batch_op:
        batch_op.add_column(
            sa.Column(
                "workflow_mode",
                sa.String(length=30),
                nullable=False,
                server_default="full",
            )
        )
        batch_op.create_check_constraint(
            "ck_geo_monitor_run_workflow_mode",
            "workflow_mode IN ('full', 'collection_only')",
        )
```

The legacy backfill is intentionally `full`; migrated Runs remain `citation_tracking_status="skipped"`, so migration must not enqueue or publish historical tracking. Add matching downgrade constraint/column removal. Add to `MonitorRun`:

```python
workflow_mode: Mapped[str] = mapped_column(
    String(30), default="full", server_default="full", nullable=False
)
```

- [ ] **Step 4: Initialize both production paths explicitly**

In `create_run()` set:

```python
workflow_mode="collection_only",
analysis_status="skipped",
fact_integrity_status=None,
```

In scheduled Run creation set:

```python
workflow_mode="full",
analysis_status="skipped",
fact_integrity_status="pending",
```

Do not derive the value at read time from `trigger_type`.

- [ ] **Step 5: Run focused tests and migration checks**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_migration_baseline.py `
  backend\tests\test_migrations.py `
  backend\tests\geo_monitoring\test_work_citation_models.py `
  backend\tests\geo_monitoring\test_runs.py `
  backend\tests\scheduler\test_schedules_service.py `
  --basetemp .pytest-tmp\workflow-mode-green
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: focused tests PASS, one Alembic head is reported, offline upgrade SQL succeeds.

---

### Task 10: Keep Collection Terminal Handling Passive and Expose Collection-Only Trigger Finalization

**Files:**
- Modify: `backend/app/geo_monitoring/services/run_finalization.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`
- Modify: `backend/tests/geo_monitoring/test_run_finalization_api.py`
- Modify: `backend/tests/geo_monitoring/test_runs.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_callback.py`

**Interfaces:**
- Keeps collection terminal handlers aggregation-only; no automatic analysis or tracking dispatch.
- Makes `POST /projects/{project_id}/citation-tracking/runs/{run_id}/trigger` finalize a terminal `collection_only` Run before dispatch.
- Keeps `POST /runs/{run_id}/finalize` as the existing full-workflow collection finalization/analysis entry.

- [x] **Step 1: Write failing passive-terminal and collection-only trigger tests**

Added tests proving collection terminal handling dispatches neither analysis nor tracking, and that the public tracking trigger writes the collection-only barrier then dispatches only after a real successful Observation is persisted.

Mock only the Broker boundary. In every test, persist concrete Observation/Attempt/ProviderBatch states using the existing fixtures. Assert `workflow_finalized_at` commits before the mock is called, the expected Run ID is dispatched exactly once, and the mode-specific opposite dispatcher has zero calls.

- [x] **Step 2: Run focused tests and verify RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_finalization_api.py `
  backend\tests\geo_monitoring\test_runs.py `
  backend\tests\geo_monitoring\test_molizhishu_provider_batch.py `
  backend\tests\geo_monitoring\test_molizhishu_callback.py `
  --basetemp .pytest-tmp\dual-route-red
```

Expected: FAIL before the trigger owns collection-only finalization, because the trigger rejects an unfinalized Run.

- [x] **Step 3: Add collection-only finalization before trigger dispatch**

Reuse the locked prerequisite check in `finalize_collection_for_tracking()`. It only accepts `collection_only`, refreshes aggregation, writes the barrier once, commits, and returns to the trigger. The trigger then calls `maybe_enqueue_tracking()` after the transaction. A `full` Run is rejected before any barrier write.

- [x] **Step 4: Preserve passive terminal handlers**

Observation and ProviderBatch terminal writers retain aggregation and late-write protection only. They do not call the tracking trigger internally.

- [x] **Step 5: Keep dispatch compensation in the public trigger**

The trigger retains the existing tracking dispatch failure persistence and `50303` response. Retrying it never re-runs collection or analysis.

- [x] **Step 6: Run focused tests and verify GREEN**

Run the command from Step 2 with `--basetemp .pytest-tmp\dual-route-green`.

Expected: PASS for passive terminal handlers, collection-only finalization/dispatch, and full-run no-side-effect rejection.

---

### Task 11: Make Citation Readiness and Fact Eligibility Mode-Aware

**Files:**
- Modify: `backend/app/geo_monitoring/services/run_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Modify: `backend/app/worker/actors/work_tracking.py`
- Modify: `backend/app/worker/actors/analysis.py`
- Modify: `backend/tests/geo_monitoring/test_run_citation_tracking_stage.py`
- Modify: `backend/tests/geo_monitoring/test_run_citation_tracking_concurrency.py`
- Modify: `backend/tests/worker/test_run_citation_tracking_actor.py`
- Modify: `backend/tests/worker/test_analysis_actor.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Produces `tracking_readiness(run: MonitorRun) -> TrackingReadiness` as the single upstream gate used by auto dispatch, explicit trigger, Actor claim, and completion publication.
- Produces `_eligible_observation_fact_conditions()` with the same mode split for Run snapshots and project live queries.
- Keeps `compute_run_citation_snapshot()` and the Actor implementation shared.

- [ ] **Step 1: Write failing readiness, query, Actor, and API tests**

Cover the truth table explicitly:

| Mode | Finalized | Analysis | Integrity | Expected |
| --- | --- | --- | --- | --- |
| `full` | yes | completed | passed | enqueue |
| `full` | yes | partial_success | passed | enqueue |
| `full` | yes | failed | any | skipped/analysis_failed |
| `full` | yes | completed | failed | skipped/fact_integrity_failed |
| `collection_only` | yes | skipped | null | enqueue |
| either | no | any | any | remain pending |

Add integration assertions that a finalized manual Run contributes to project citation summary/detail, while an unfinalized manual Run and an integrity-failed full Run do not. Assert both modes call the same patched `compute_run_citation_snapshot()` exactly once.

- [ ] **Step 2: Run tests and verify RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_run_citation_tracking_stage.py `
  backend\tests\geo_monitoring\test_run_citation_tracking_concurrency.py `
  backend\tests\worker\test_run_citation_tracking_actor.py `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py `
  --basetemp .pytest-tmp\mode-gate-red
```

Expected: manual collection-only cases FAIL at the current analysis/integrity gate.

- [ ] **Step 3: Implement one readiness policy**

Use an explicit return value, not scattered boolean checks:

```python
@dataclass(frozen=True)
class TrackingReadiness:
    ready: bool
    terminal_skip_reason: str | None = None
    data_basis: Literal["analysis", "collection"] | None = None


def tracking_readiness(run: MonitorRun) -> TrackingReadiness:
    if run.workflow_finalized_at is None:
        return TrackingReadiness(False)
    if run.workflow_mode == "collection_only":
        return TrackingReadiness(True, data_basis="collection")
    if run.analysis_status == "failed":
        return TrackingReadiness(False, "analysis_failed")
    if run.fact_integrity_status == "failed":
        return TrackingReadiness(False, "fact_integrity_failed")
    return TrackingReadiness(
        run.analysis_status in {"completed", "partial_success"}
        and run.fact_integrity_status == "passed",
        data_basis="analysis",
    )
```

Retain shared checks for deleted/cancelled Run, feature flag, valid answers, status, and dispatch token around this policy. Record `trigger_source` and `data_basis` in `result_json.citation_tracking` without allowing computed counts to overwrite lifecycle metadata.

- [ ] **Step 4: Implement the matching SQL mode predicate once**

Replace the unconditional analysis/integrity clauses in `_eligible_observation_fact_conditions()` with:

```python
or_(
    and_(
        MonitorRun.workflow_mode == "full",
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
    ),
    and_(
        MonitorRun.workflow_mode == "collection_only",
        MonitorRun.workflow_finalized_at.is_not(None),
        MonitorRun.analysis_status == "skipped",
        MonitorRun.fact_integrity_status.is_(None),
    ),
)
```

Keep all existing project/tenant, nondeleted, fact schema, Observation success/valid, and `is_citation=true` conditions. Reuse this predicate in both Run snapshot and date-range live queries; do not add a parallel collection-only query implementation.

- [ ] **Step 5: Recheck readiness at claim and completion**

The Actor must claim only a ready Run. Before publishing counts, lock the Run and call the same readiness policy again so cancellation, deletion, or mode-specific upstream invalidation cannot publish stale output. Integrity revocation applies only when `workflow_mode="full"`.

- [ ] **Step 6: Run focused tests and verify GREEN**

Run the command from Step 2 with `--basetemp .pytest-tmp\mode-gate-green`.

Expected: all dual-mode, Actor, concurrency, analysis-chain, and API tests PASS.

---

### Task 12: Lock Public Recovery Semantics, Documentation, and Verification

**Files:**
- Modify: `backend/app/geo_monitoring/api/analysis.py`
- Modify: `backend/app/geo_monitoring/api/runs.py`
- Modify: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/run_citation_tracking.py`
- Modify: `backend/app/geo_monitoring/services/project_overview.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_run_finalization_api.py`
- Modify: `backend/tests/geo_monitoring/test_project_overview_api.py`
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Modify: `docs/change-notes/run-workflow-finalization-citation-tracking.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/分析任务生命周期说明.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`

**Interfaces:**
- `/analyze` rejects `collection_only` with HTTP 409 / `40910`.
- `/finalize` is idempotent recovery and reports `workflow_mode` plus whether the mode-specific next stage was queued.
- Citation tracking GET/POST reports `workflow_mode`; `trigger_source` and `data_basis` remain internal audit metadata. Failed retry never reruns collection or analysis.
- Project overview badge continues to derive from `citation_tracking_status` for both modes.

- [ ] **Step 1: Write failing public-contract tests**

Add exact assertions for both API prefixes:

```python
assert analyze_collection_only.status_code == 409
assert analyze_collection_only.json()["code"] == 40910

assert trigger_response.json()["data"]["workflow_mode"] == "collection_only"
```

Assert a failed manual tracking retry sends only `track_run_citations` and leaves collection/analysis counters and statuses unchanged. Assert overview states `waiting -> running -> completed/failed` work identically for both workflow modes.

- [ ] **Step 2: Run API/overview tests and verify RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_analysis_api.py `
  backend\tests\geo_monitoring\test_run_finalization_api.py `
  backend\tests\geo_monitoring\test_project_overview_api.py `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py `
  --basetemp .pytest-tmp\dual-contract-red
```

- [ ] **Step 3: Implement the minimal API and serializer changes**

Use the shared readiness policy and `build_tracking_payload()`; do not reproduce mode logic inside routers. Keep tenant hiding, project/Run mismatch, deleted Run, cancelled Run, feature-disabled, pending/running/completed/skipped, and `50303` dispatch-error contracts unchanged except for the documented mode-aware gate.

- [ ] **Step 4: Update lifecycle and integration documentation**

Document these exact external-orchestration sequences:

```text
full: collect → project finalize → analyze → integrity passed → project calls track trigger
collection_only: collect → project calls track trigger → trigger finalizes → track
```

State that project owners decide the integration call site; pages do not infer it. `POST /runs/{run_id}/finalize` serves full workflow finalization, while `POST /projects/{project_id}/citation-tracking/runs/{run_id}/trigger` is the sole tracking dispatch entry. Explain that “分析” is the project's existing answer-analysis pipeline, not analysis of tracked works, and that manual tracking uses already-persisted normalized Citation URLs. Record migration, API field, lifecycle, deployment, and frontend badge impact in the change-note. Do not edit the two monitoring total documents on this feature branch.

- [ ] **Step 5: Run documentation checks**

```powershell
rg -n "workflow_mode|collection_only|full|不需要.*接口|事实完整性" `
  docs\superpowers\specs\2026-08-11-monitor-run-workflow-finalization-citation-tracking-design.md `
  docs\change-notes\run-workflow-finalization-citation-tracking.md `
  docs\geo-monitor\采集任务生命周期说明.md `
  docs\geo-monitor\分析任务生命周期说明.md `
  docs\geo-monitor\作品引用追踪前端对接接口文档.md
git diff --check
```

- [ ] **Step 6: Run the complete risk-matched verification**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_runs.py `
  backend\tests\geo_monitoring\test_run_finalization_api.py `
  backend\tests\geo_monitoring\test_run_finalization_concurrency.py `
  backend\tests\geo_monitoring\test_run_citation_tracking_stage.py `
  backend\tests\geo_monitoring\test_run_citation_tracking_concurrency.py `
  backend\tests\worker\test_run_citation_tracking_actor.py `
  backend\tests\worker\test_analysis_actor.py `
  backend\tests\geo_monitoring\test_analysis_api.py `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py `
  backend\tests\geo_monitoring\test_project_overview_api.py `
  backend\tests\geo_monitoring\test_collection_contract.py `
  backend\tests\geo_monitoring\test_molizhishu_callback.py `
  backend\tests\geo_monitoring\test_molizhishu_provider_batch.py `
  backend\tests\scheduler\test_schedules_service.py `
  --basetemp .pytest-tmp\dual-workflow-focused
backend\.venv\Scripts\python.exe -m pytest -q backend\tests `
  --basetemp .pytest-tmp\dual-workflow-full
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: focused and complete backend suites PASS, Alembic has one head, offline SQL renders successfully, and diff check is clean. Report exact counts and any environment skips; do not stage or commit without separate authorization.

---

## Spec Coverage Matrix

| Confirmed requirement | Implemented by |
| --- | --- |
| Immutable `full/collection_only` mode independent of trigger type | Task 9 |
| Full Run enters analysis through the existing explicit finalize workflow | Task 10 |
| Manual Run enters tracking through the external trigger after collection finalization | Tasks 10, 11 |
| Terminal collection handling never chooses a downstream call site | Task 10 |
| `full` requires analysis completed/partial_success plus integrity passed | Task 11 |
| Both modes reuse one Actor, matcher, inventory snapshot, and lifecycle state machine | Task 11 |
| Project live citation queries include finalized manual facts but reject invalid full facts | Task 11 |
| Shared Run-first persistence barrier and finalized-fact immutability | Baseline Tasks 3, 4; revision Task 10 |
| PostgreSQL two-session concurrency proof | Baseline Tasks 4, 8; revision Tasks 10, 11 |
| Public recovery trigger/status remains mode-aware and idempotent | Baseline Task 6; revision Task 12 |
| Manual tracking retry does not rerun collection or analysis | Task 12 |
| Reuse MonitorRun; no task/result fact table | Baseline Tasks 1, 2, 5; revision Task 11 |
| Same-project create/reactivate/retry serialization | Baseline Task 7; revision Tasks 10–12 |
| Full reanalysis resets tracking; integrity revocation affects only full | Tasks 11, 12 |
| Report generation is not a tracking prerequisite | Global Constraints; Task 12 |
| No new project timeout, heartbeat, backoff, or Scheduler dependency | Global Constraints; Tasks 10–12 |
| Migration, change-note, lifecycle docs, frontend contract, and tests | Tasks 9, 12 |

## Pre-revision baseline evidence: cancellation barrier correction (2026-08-12)

The Run-first barrier initially rejected a cancelled Run before `claim_observation()` could execute its existing pending/running Observation cancellation transition. The correction permits only the claim path to lock a cancelled, non-finalized Run and its Observation, persist `Observation.status=cancelled`, and return without creating an Attempt or calling a Provider. All success/failure persistence, ProviderBatch, callback, deleted-Run, and finalized-Run paths retain the fail-closed barrier.

The existing failing regression provided the Red proof; the isolated Green result was `1 passed`, followed by `70 passed, 5 skipped` across collection actor, finalize API/concurrency, Molizhishu callback, and Molizhishu collection tests. The repository-wide backend result at that baseline was `3027 passed, 262 skipped, 0 failed`. These counts predate Tasks 9–12 and must not be presented as verification of the dual-workflow revision.
