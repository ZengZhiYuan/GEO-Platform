# Brand Sentiment contains_brand Snapshot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make brand-sentiment extraction consume the Run-frozen `contains_brand` classification, keep Prompt classifications synchronized after target-brand configuration changes, and isolate trend queries by the current target brand.

**Architecture:** `geo_prompt.contains_brand` remains the configuration-layer source of truth and is recomputed through the shared `match_brand_text` matcher. `QueryTask.request_json.contains_brand` remains the immutable Run-level fact; extraction reads that fact already loaded into `AnswerInput`, never re-matches Prompt text. Existing extraction and phrase tables remain unchanged; query-level `brand_id` filtering provides target-brand isolation.

**Tech Stack:** Python 3, FastAPI, SQLAlchemy 2.0, Pydantic, Alembic-managed PostgreSQL/SQLite schema, pytest, LangGraph.

## Global Constraints

- Do not add a database migration, a column, a constraint, or an index for this change.
- Do not alter existing QueryTask snapshots or backfill historical runs.
- A missing or non-strict-boolean QueryTask snapshot must still fail through `read_contains_brand_snapshot`; no fallback to Prompt text matching is allowed.
- Preserve API paths and response schemas. Add only a feature-branch change-note; do not edit `docs/API接口文档.md` or `docs/原型功能_API映射整合精简版.md`.
- Use `backend/.venv/Scripts/python.exe` for pytest and UTF-8 PowerShell output.
- Do not create a branch, commit, push, or open a PR unless the user explicitly authorizes it.

---

## File map

| File | Change |
| --- | --- |
| `backend/app/geo_monitoring/services/prompts.py` | Expose shared current-classification and project-refresh helpers. |
| `backend/app/geo_monitoring/services/brands.py` | Refresh Prompt classifications when a target brand or its aliases change. |
| `backend/app/geo_monitoring/services/monitor_setup.py` | Reuse the shared classification helper while creating Prompt rows. |
| `backend/app/geo_monitoring/services/brand_sentiment.py` | Gate extraction on frozen `contains_brand`; remove runtime Prompt matching; filter all read models by current target `brand_id`. |
| `backend/app/geo_monitoring/agents/prompts.py` | Remove the obsolete `matched_alias` template variable. |
| `backend/tests/geo_monitoring/test_prompts.py` | Specify current Prompt classification refresh behavior. |
| `backend/tests/geo_monitoring/test_brands.py` | Specify target-brand and target-alias mutation hooks. |
| `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` | Repair the fixture to model valid Run snapshots and specify frozen extraction behavior and brand isolation. |
| `docs/change-notes/brand-sentiment-contains-brand-snapshot.md` | Record the implementation’s calculation-boundary change and verification. |

## Task 1: Synchronize the configuration-layer classification

**Files:**

- Modify: `backend/app/geo_monitoring/services/prompts.py:41-80`
- Modify: `backend/app/geo_monitoring/services/brands.py:116-231`
- Modify: `backend/app/geo_monitoring/services/monitor_setup.py:383-440`
- Test: `backend/tests/geo_monitoring/test_prompts.py`
- Test: `backend/tests/geo_monitoring/test_brands.py`

**Interfaces:**

- Produces `compute_prompt_contains_brand(db: Session, *, project_id: int, prompt_text: str) -> bool`.
- Produces `refresh_project_prompt_contains_brand(db: Session, *, project_id: int) -> int`; it flushes callers’ pending mutations, updates non-deleted Prompt rows for the project, returns the changed-row count, and never commits.
- Consumes `match_brand_text`, the active target brand, and enabled/non-deleted aliases.

- [ ] **Step 1: Write failing Prompt refresh tests**

Add tests that create a target brand and a draft Prompt whose text is `杭州千古情值得去吗`.

```python
def test_target_alias_mutation_refreshes_existing_prompt_contains_brand(session_factory):
    # no alias -> false; create enabled target alias "千古情" -> true;
    # disable or soft-delete the alias -> false again
    ...

def test_competitor_alias_mutation_does_not_refresh_target_prompt_scope(session_factory):
    # adding a competitor alias must not change the target Prompt classification
    ...
```

Also cover changing an active target’s `brand_name`, changing the target’s status away from active, and creating a target brand for a project that previously had no target.

- [ ] **Step 2: Run the new tests and verify they fail**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_prompts.py backend\tests\geo_monitoring\test_brands.py
```

Expected: failures proving that standalone target-brand and alias mutation paths leave existing `geo_prompt.contains_brand` stale.

- [ ] **Step 3: Implement shared classification helpers in the Prompt service**

Replace the private-only classification entry point with a public helper and add a project refresh helper. Keep the matcher semantics exactly aligned with `match_brand_text`.

```python
def compute_prompt_contains_brand(
    db: Session, *, project_id: int, prompt_text: str
) -> bool:
    target = _get_target_brand(db, project_id)
    if target is None:
        return False
    return match_brand_text(
        prompt_text,
        canonical_name=target.brand_name,
        aliases=_load_enabled_aliases(db, target.id),
    ).matched


def refresh_project_prompt_contains_brand(
    db: Session, *, project_id: int
) -> int:
    # Query non-deleted Prompt rows through PromptSet.project_id.
    # Compute with one current target/alias context; set changed fields only.
    # Do not call commit().
    ...
```

Update `create_prompt`, `update_prompt`, and monitor-setup Prompt construction to use `compute_prompt_contains_brand` rather than maintaining duplicate matching implementations.

- [ ] **Step 4: Wire only target-affecting brand mutations to the refresh helper**

In `services/brands.py`, flush model changes before refreshing and before the existing commit helper. Trigger refresh when:

```python
old_is_target or new_is_target
```

for a brand update, creation, or deletion; and when an alias belongs to the active target brand for alias create, update, enable/disable, or deletion. Do not refresh for competitor-only mutations.

- [ ] **Step 5: Run the focused tests and verify they pass**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_prompts.py backend\tests\geo_monitoring\test_brands.py
```

Expected: all focused tests pass, including existing tests that assert `contains_brand` is server-owned.

## Task 2: Make brand-sentiment extraction use only the frozen Run fact

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:53-80,376-669`
- Modify: `backend/app/geo_monitoring/agents/prompts.py:230-255`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py:170-304,308-795`

**Interfaces:**

- Consumes the strict `bool` already serialized in each answer dictionary as `item["contains_brand"]`.
- Retains `extract_brand_sentiment_for_run(..., brand_name, aliases, ...)` for LLM prompt context, but no longer uses them to decide eligibility.
- Produces `BrandSentimentExtraction(status="skipped", matched_alias=None, error_message="query_task_contains_brand_false")` without an LLM request when the frozen flag is false.

- [ ] **Step 1: Repair the test fixture’s Run contract and write two frozen-scope tests**

Update `_seed_sentiment_run` so every synthetic `QueryTask` includes a strict snapshot:

```python
request_json={"contains_brand": contains_brand_snapshot}
```

where `contains_brand_snapshot` is an explicit fixture argument defaulting to `True` for existing brand-sentiment cases.

Add these tests:

```python
def test_false_run_snapshot_skips_without_runtime_prompt_matching(...):
    # Prompt text contains the target; snapshot is False.
    # Assert no sentiment LLM request, one skipped extraction, and the stable reason code.
    ...

def test_true_run_snapshot_survives_later_target_alias_change(...):
    # Create the Run while the snapshot is True, then disable/remove the alias.
    # Assert extraction still invokes the LLM and succeeds.
    ...
```

Keep a direct test that missing `request_json.contains_brand` fails at `load_run_data`; it validates the intentional no-fallback policy.

- [ ] **Step 2: Run only the new behavior tests and verify they fail for the intended reason**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "false_run_snapshot or true_run_snapshot"
```

Expected: the false-snapshot case currently calls the LLM because `match_prompt_brand` sees the target text; the true-snapshot-after-alias-change case currently skips because the runtime matcher sees the changed alias set.

- [ ] **Step 3: Replace runtime matching with the frozen boolean gate**

Delete `match_prompt_brand` and its tests. In `extract_brand_sentiment_for_run`, keep Prompt lookup for LLM context but replace the matching branch with:

```python
if item["contains_brand"] is not True:
    _upsert_extraction(
        ...,
        status="skipped",
        matched_alias=None,
        error_message="query_task_contains_brand_false",
    )
    _replace_phrases_for_answer(..., items=[], model_provider=None, model_name=None)
    skipped_count += 1
    continue
```

Do not use `bool(...)`, do not call `match_brand_text`, and do not fall back to `Prompt.contains_brand`. The analysis graph has already validated the snapshot’s strict type before this service is reached.

Remove `matched_alias` from the LLM request variables and from the `extract_brand_sentiment_phrases` template text. Preserve `brand_name`, `aliases`, `prompt_type`, `platform_code`, `prompt_text`, and `answer_text` so short-phrase extraction remains grounded in the same content.

- [ ] **Step 4: Run the full brand-sentiment module test and verify it passes**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
```

Expected: all tests pass. In particular, existing daily-latest trend, empty-items denominator, LLM-failure isolation, invalid-evidence, and rerun-clears-phrases assertions remain green.

## Task 3: Isolate all brand-sentiment read models by target brand

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:705-1110`
- Test: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`

**Interfaces:**

- Consumes the current active target `Brand.id` for `project_id`.
- Applies `BrandSentimentExtraction.brand_id == target_brand_id` and `BrandSentimentPhrase.brand_id == target_brand_id` before Python-side grouping.
- Produces unchanged API response shapes; a project with no active target returns empty `items` and its normal `data_scope`.

- [ ] **Step 1: Write failing target-brand-isolation tests**

Seed normal target-brand extraction and phrase rows, then additionally seed rows for a competitor `brand_id` on the same project, Run, platform, and answer. Assert the three read models ignore the competitor rows:

```python
def test_brand_sentiment_trend_filters_to_current_target_brand(client, session_factory):
    # Trend numerator and denominator reflect only the target brand records.
    ...

def test_brand_sentiment_phrase_read_models_filter_to_current_target_brand(client, session_factory):
    # /phrases and /phrases/{phrase}/answers expose no competitor sentiment rows.
    ...
```

- [ ] **Step 2: Run the isolation tests and verify they fail**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "filters_to_current_target_brand"
```

Expected: current project-and-Run-only queries include the manually seeded competitor rows.

- [ ] **Step 3: Add target-brand conditions to every read query**

Resolve the active target once per service call using the project, `brand_type == "target"`, `status == "active"`, and `is_deleted is False`. Add the resulting identifier to extraction and phrase SQLAlchemy conditions before optional platform, Prompt, sentiment, and keyword filters.

Apply this consistently in:

```python
get_brand_sentiment_trend(...)
list_brand_sentiment_phrases(...)
list_brand_sentiment_phrase_answers(...)
```

When no active target exists, return the existing empty result envelope with `scope_payload(scope)`; do not query all brands and do not raise a new API error.

- [ ] **Step 4: Run focused and module regressions**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
```

Expected: the new isolation tests and all existing brand-sentiment tests pass.

## Task 4: Record contract impact and perform completion checks

**Files:**

- Create: `docs/change-notes/brand-sentiment-contains-brand-snapshot.md`
- Verify: `backend/app/geo_monitoring/services/prompts.py`
- Verify: `backend/app/geo_monitoring/services/brands.py`
- Verify: `backend/app/geo_monitoring/services/brand_sentiment.py`

**Interfaces:**

- Documents unchanged external API, the new frozen-snapshot calculation boundary, no migration, no backfill, and no report/frontend impact.

- [ ] **Step 1: Write the change-note**

Document all of the following concrete facts:

- extraction eligibility changed from analysis-time Prompt matching to Run-frozen `QueryTask.request_json.contains_brand`;
- `geo_prompt.contains_brand` refreshes after target-brand configuration changes;
- old QueryTask snapshots remain immutable and missing snapshots still require historical repair;
- `geo_brand_sentiment_extraction` has no migration or schema change;
- trend, phrases, and drill-down now filter the active target `brand_id`;
- exact pytest commands and results;
- no API, lifecycle, README, deployment, frontend, or report export changes.

- [ ] **Step 2: Run verification**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_prompts.py backend\tests\geo_monitoring\test_brands.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
git diff --check
codegraph status
codegraph sync
codegraph status
```

Expected: pytest exits 0; `git diff --check` has no output; the second CodeGraph status reports the index is synchronized. If CodeGraph synchronization fails, report it separately without discarding passing test evidence.

- [ ] **Step 3: Review scope before handoff**

Confirm there is no Alembic revision, no copied `contains_brand` column in `geo_brand_sentiment_extraction`, no direct edits to the two integrated master documents, no accidental Prompt-text matching fallback, and no unrelated working-tree changes.

## Plan self-review

- Spec coverage: Task 1 implements current configuration synchronization; Task 2 implements immutable Run-level extraction scope and compatibility; Task 3 implements target-brand read isolation; Task 4 covers change-note and verification.
- Placeholder scan: no unfilled placeholders or undefined handoff behavior remain.
- Type consistency: all tasks use `contains_brand: bool` from the existing QueryTask JSON, the proposed Prompt-service helper names, and the existing extraction/read-service entry points.
