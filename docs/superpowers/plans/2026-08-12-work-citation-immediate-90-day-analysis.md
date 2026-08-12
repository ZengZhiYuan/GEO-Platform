# Work Citation Immediate 90-Day Analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Return a deterministic citation summary for each newly tracked work, calculated from the project's most recent 90 natural days of eligible monitoring facts, while keeping page reads controlled by their existing date filters.

**Architecture:** Reuse the existing set-based `_load_work_analytics()` read path inside the atomic create transaction. Resolve a fixed 90-natural-day project-timezone window for create/import responses, add `is_cited` to the shared summary contract, and leave page filters, collection, LLM, link-check, and Run tracking lifecycles unchanged.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, pytest, freezegun.

## Global Constraints

- The create/import response window is exactly 90 project-local natural days: local today minus 89 days at 00:00 through local tomorrow at 00:00, left-closed/right-open.
- Page summary/list/detail/citation endpoints keep their existing 7-day default and caller-provided 7/30/90/custom date filters.
- Only existing facts passing the shared Observation/Run eligibility and `fact_integrity_status=passed` gate may contribute.
- Do not enqueue AI collection, analysis, LLM, provider, or Run-level tracking work.
- Keep the existing optional post-commit link-check dispatch unchanged.
- Keep batch creation atomic; an immediate-summary failure rolls back works and aliases.
- Do not add a database table, column, migration, configuration flag, or frontend implementation.
- Preserve unrelated and overlapping user changes in the dirty worktree.
- Add a monitoring change-note and update the dedicated frontend handoff document; do not edit the monitoring master API/prototype documents on this feature branch.
- Do not stage or commit without separate user authorization.

---

## File Structure

- `backend/app/geo_monitoring/work_citation_schemas.py`: owns the public `WorkCitationSummary` and created-item response shape.
- `backend/app/geo_monitoring/services/work_citation_tracking.py`: owns project-timezone windows, shared eligibility matching, set-based summaries, atomic creation, and post-commit link-check dispatch.
- `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`: owns API, fact-gate, time-window, batching, import, and regression coverage.
- `docs/change-notes/work-citation-immediate-90-day-analysis.md`: records the monitoring-side additive contract change and operational impact.
- `docs/geo-monitor/作品引用追踪前端对接接口文档.md`: remains the frontend integration truth source for the dual response/display scope.

---

### Task 1: Lock the Summary Contract and 90-Day Window in Failing Tests

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Reference: `backend/app/geo_monitoring/work_citation_schemas.py`
- Reference: `backend/app/geo_monitoring/services/work_citation_tracking.py`

**Interfaces:**
- Consumes: `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`, `_seed_citation_facts()`, and the shared fact gate.
- Produces: executable expectations for `items[].citation_summary`, `citation_summary.is_cited`, and the fixed project-local 90-day window.

- [ ] **Step 1: Read the test quality rules before editing tests**

Read `C:\Users\PC\.codex\plugins\cache\openai-curated-remote\superpowers\6.2.0\skills\test-driven-development\writing-good-tests.md` completely. For every new test, record the production mutation it catches in the test docstring or a nearby comment.

- [ ] **Step 2: Make the citation fact helper usable before a work exists**

Change the helper signature to accept an optional work and caller-controlled timestamps without altering existing callers:

```python
def _seed_citation_facts(
    session_factory,
    *,
    project_id: int,
    work_id: int | None,
    url: str,
    with_match_hash: bool = True,
    collected_times: tuple[datetime, datetime] = (
        datetime(2026, 8, 5, 9, 30, 0),
        datetime(2026, 8, 6, 10, 15, 0),
    ),
    run_overrides: dict | None = None,
) -> None:
```

Build the Run values in a dictionary, apply `run_overrides or {}`, and only update `TrackedWork` metadata when `work_id is not None`. Existing calls that pass an integer must preserve their current behavior.

- [ ] **Step 3: Add the failing create-response summary test**

Freeze time and seed eligible facts before creating the work:

```python
from freezegun import freeze_time


@freeze_time("2026-08-12 04:00:00")
def test_batch_add_returns_recent_90_day_citation_summary(
    client, session_factory, project_id
) -> None:
    cited_url = "https://example.com/articles/create-response-cited"
    _seed_citation_facts(
        session_factory,
        project_id=project_id,
        work_id=None,
        url=cited_url,
        collected_times=(
            datetime(2026, 8, 5, 9, 30, 0),
            datetime(2026, 8, 6, 10, 15, 0),
        ),
    )
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "已引用作品", "url": cited_url},
                {
                    "title": "未引用作品",
                    "url": "https://example.com/articles/create-response-uncited",
                },
            ]
        },
    )
    items = {item["title"]: item for item in response.json()["data"]["items"]}
    assert items["已引用作品"]["citation_summary"]["is_cited"] is True
    assert items["已引用作品"]["citation_summary"]["citation_count"] == 2
    assert items["已引用作品"]["citation_summary"]["citing_prompt_count"] == 2
    assert len(items["已引用作品"]["citation_summary"]["platforms"]) == 2
    assert len(items["已引用作品"]["citation_summary"]["citing_prompts_preview"]) == 1
    assert items["未引用作品"]["citation_summary"] == {
        "is_cited": False,
        "citation_count": 0,
        "citing_prompt_count": 0,
        "first_cited_at": None,
        "last_cited_at": None,
        "platforms": [],
        "citing_prompts_preview": [],
        "remaining_prompt_count": 0,
    }
```

The mutation caught is a create response that omits the deterministic summary or computes one work at a time.

- [ ] **Step 4: Add the failing dual-scope boundary test**

Freeze the same instant. Seed one observation exactly at the project-local 90-day lower boundary (`2026-05-15 00:00:00` for an Asia/Shanghai project on 2026-08-12) and the duplicate observation one second before it. Assert the create response counts only the boundary event and reports `is_cited=true`; then call `GET /works` without dates and assert its default near-7-day summary reports `is_cited=false` and zero citations.

The mutation caught is using the page's 7-day default for create responses, treating the lower bound as exclusive, or admitting facts older than 90 natural days.

- [ ] **Step 5: Add a failing fact-integrity gate test**

Seed matching facts with `run_overrides={"fact_integrity_status": "failed"}` before adding the work. Assert the create response contains the zero summary and `is_cited=false`.

The mutation caught is bypassing the shared eligible-fact gate on the new create path.

- [ ] **Step 6: Verify RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "batch_add_returns_recent_90_day or dual_scope_boundary or create_summary_requires_fact_integrity" --basetemp .pytest-tmp\work-citation-create-red
```

Expected: the tests FAIL because created items do not contain `citation_summary`/`is_cited` and creation does not yet run the set-based summary.

---

### Task 2: Implement the Shared Contract and Atomic Set-Based Create Analysis

**Files:**
- Modify: `backend/app/geo_monitoring/work_citation_schemas.py`
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: `_eligible_event_select()`, `_load_work_analytics()`, project timezone, and the created `TrackedWork` batch.
- Produces: `_resolve_default_period(project: MonitorProject, *, days: int) -> tuple[datetime, datetime]`, shared `WorkCitationSummary.is_cited`, and `TrackedWorkCreatedItem.citation_summary`.

- [ ] **Step 1: Add the additive response schema**

Implement the schema fields exactly once and reuse the shared type:

```python
class WorkCitationSummary(BaseModel):
    is_cited: bool
    citation_count: int
    citing_prompt_count: int
    first_cited_at: str | None = None
    last_cited_at: str | None = None
    platforms: list[WorkPlatformSummary]
    citing_prompts_preview: list[CitingPromptPreview]
    remaining_prompt_count: int


class TrackedWorkCreatedItem(TrackedWorkRead):
    row_no: int
    work_id: int
    citation_summary: WorkCitationSummary
```

- [ ] **Step 2: Extract one project-local default-window helper**

Keep `_resolve_period()` validation intact and have its no-parameter branch reuse:

```python
def _resolve_default_period(
    project: MonitorProject,
    *,
    days: int,
) -> tuple[datetime, datetime]:
    try:
        project_tz = ZoneInfo(project.timezone)
    except Exception as exc:
        raise BusinessException("项目时区配置无效", code=50044) from exc
    today = datetime.now(project_tz).date()
    start_at = datetime.combine(
        today - timedelta(days=days - 1), time.min, project_tz
    )
    end_at = datetime.combine(today + timedelta(days=1), time.min, project_tz)
    return to_store(start_at), to_store(end_at)
```

Call `_resolve_default_period(project, days=7)` from the existing no-date read path and `_resolve_default_period(project, days=90)` from creation. Do not expose `days` as an API parameter.

- [ ] **Step 3: Derive `is_cited` in the shared set-based summary**

Initialize every requested work with `"is_cited": False`. When an aggregate row exists, update it with `"is_cited": int(row.citation_count) > 0`. Do not derive this field from Provider or LLM payloads.

- [ ] **Step 4: Compute the created batch summary before commit**

Retain the project returned by `_get_project()`, flush all works and aliases, calculate one summary map for the entire batch, build response items, then commit:

```python
project = _get_project(db, project_id)
# existing validation and inserts
db.flush()
period_start, period_end = _resolve_default_period(project, days=90)
summaries = _load_work_analytics(
    db,
    created,
    project_id=project_id,
    start_at=period_start,
    end_at=period_end,
    platform_codes=None,
)
created_items = [
    {
        **_serialize_work_base(work),
        "row_no": row_no,
        "work_id": work.id,
        "citation_summary": summaries[work.id],
    }
    for row_no, work in enumerate(created, start=1)
]
db.commit()
```

Keep the existing `IntegrityError` mapping. Add a following `except Exception: db.rollback(); raise` so a summary failure cannot leave a committed partial batch. Keep link-check dispatch after the successful commit and return `created_items` without recomputing analytics.

- [ ] **Step 5: Verify GREEN and existing filtered reads**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "batch_add_returns_recent_90_day or dual_scope_boundary or create_summary_requires_fact_integrity or summary_list_detail_and_citations_use_observation_facts" --basetemp .pytest-tmp\work-citation-create-green
```

Expected: all selected tests PASS; the list/detail test also proves `is_cited` is populated from the shared filtered summary.

---

### Task 3: Prove Atomicity, Batch Behavior, Import Parity, and No New Dispatch

**Files:**
- Modify: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`
- Reference: `backend/app/geo_monitoring/services/work_citation_files.py`
- Reference: `backend/app/worker/actors/work_tracking.py`

**Interfaces:**
- Consumes: `create_works()`, `_load_work_analytics()`, import's existing delegation to `create_works()`, and the optional `check_tracked_work_link` Actor.
- Produces: regression evidence for rollback, one batch analytics call, import response parity, v0/v1 parity, and unchanged dispatch boundaries.

- [ ] **Step 1: Write the failing rollback test**

Monkeypatch `_load_work_analytics` to raise `RuntimeError("controlled summary failure")`, call `create_works()` in a fresh session with one `TrackedWorkCreateInput`, and assert the exception. Open a second session and assert no active `TrackedWork` or `TrackedWorkUrlAlias` for that URL exists.

The mutation caught is committing the works before the required response summary succeeds.

- [ ] **Step 2: Write the failing batch-call-count test**

Wrap the real `_load_work_analytics`, record the IDs passed on each call, POST a 25-item batch, and assert it was called exactly once with all 25 created work IDs. Also assert all 25 response items contain the zero `citation_summary`.

The mutation caught is an N+1 per-work summary loop.

- [ ] **Step 3: Extend import and compatible-prefix coverage**

Update the existing real XLS/XLSX import test to assert `items[0].citation_summary.is_cited` and all zero-summary fields. Add or extend a parametrized prefix test over `/api/geo-monitoring` and `/api/v1/geo-monitoring` to assert the same created-item contract.

- [ ] **Step 4: Extend the existing no-inline-fetch dispatch test**

Keep `fetch_work_page` patched to fail if called. Patch `check_tracked_work_link.send` to record the one permitted dispatch, and patch `track_run_citations.send`, `analyze_run.send`, `collect_observation.send`, and `collect_provider_batch.send` to raise if called. Assert the POST succeeds, includes `citation_summary`, and records only the link-check work IDs.

The mutation caught is expanding immediate deterministic matching into collection, LLM analysis, external HTTP, or Run-level tracking.

- [ ] **Step 5: Run the focused regression file**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py --basetemp .pytest-tmp\work-citation-create-api
```

Expected: all tests in the file PASS.

---

### Task 4: Document the Dual Scope and Verify the Monitoring Boundary

**Files:**
- Create: `docs/change-notes/work-citation-immediate-90-day-analysis.md`
- Modify: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Reference: `docs/superpowers/specs/2026-08-12-work-citation-immediate-90-day-analysis-design.md`

**Interfaces:**
- Documents: additive `citation_summary`/`is_cited`, fixed create/import 90-day scope, filtered page scope, no migration/config/deployment impact, and frontend refresh behavior.

- [ ] **Step 1: Add the monitoring change-note**

Record these exact facts:

- batch create and import add `items[].citation_summary`;
- `is_cited` is exactly `citation_count > 0`;
- create/import use project-local today minus 89 days through local tomorrow;
- summary/list/detail/citations keep caller-selected dates and their 7-day default;
- a create response may be cited while a near-7-day page row is not cited;
- no AI collection, LLM, provider call, new Actor, migration, config, or deployment change;
- list the actual RED/GREEN/final commands and results after execution.

- [ ] **Step 2: Update the frontend handoff truth source**

Update the batch/import response tables and TypeScript types with `citation_summary` and `is_cited`. Change the post-create guidance to: show the recent-90-day result if desired, close the dialog, then refresh `/summary` and `/works` with the currently selected 7/30/90/custom filter. Preserve all unrelated pending documentation edits.

- [ ] **Step 3: Run risk-matched final verification**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\worker\test_run_citation_tracking_actor.py backend\tests\geo_monitoring\test_work_link_checker.py --basetemp .pytest-tmp\work-citation-create-final
backend\.venv\Scripts\ruff.exe check backend\app\geo_monitoring\work_citation_schemas.py backend\app\geo_monitoring\services\work_citation_tracking.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m compileall -q backend\app\geo_monitoring\work_citation_schemas.py backend\app\geo_monitoring\services\work_citation_tracking.py
git diff --check
```

Expected: pytest, Ruff, compileall, and diff check all exit 0.

- [ ] **Step 4: Review final scope and repository state**

Run `git status --short` and inspect the targeted diff. Confirm no frontend, migration, configuration, scheduler, provider, LLM, credential, unrelated refactor, or encoding change was introduced. The repository has no `.codegraph/`, so record that index synchronization was skipped rather than initializing one.
