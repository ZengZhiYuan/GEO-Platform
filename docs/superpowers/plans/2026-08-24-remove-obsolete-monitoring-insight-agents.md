# Remove Obsolete Monitoring Insight Agents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the legacy analysis-stage `classify_recommendation`, `assess_risk`, and `generate_insights` LLM workflow while preserving monitoring facts, source classification, brand sentiment, and historical audit rows.

**Architecture:** The run-analysis graph will retain only fact normalization/source type classification, run-data loading, brand-sentiment extraction, and terminal status persistence. The old per-answer recommendation classifier and per-platform risk/insight writers will be removed. Historical `geo_platform_insight` and `geo_agent_execution` rows remain in the database for audit, but current API and report readers no longer consume platform-insight content.

**Tech Stack:** Python 3, FastAPI, SQLAlchemy 2.0, LangGraph, Pydantic, pytest.

**Spec:** `docs/superpowers/specs/2026-08-24-competitive-periodic-v2-report-llm-analysis-design.md`

## Global Constraints

- `geo_monitoring` must not depend on `geo_generate`.
- Metric Engine facts remain deterministic; no LLM may generate, overwrite, or modify their values.
- `classify_domain_source_types` and `extract_brand_sentiment_phrases` remain supported, separate LLM capabilities.
- Retain historical database rows; do not drop `geo_platform_insight`, delete `AgentExecution`, or create a destructive migration.
- Preserve `GET /runs/{run_id}/analysis` response shape: `improvement_json` and `summary_json` remain present and evaluate to `null`.
- Use `backend/.venv/Scripts/python.exe -m pytest` for all Python test commands.

---

### Task 1: Lock the new analysis-stage contract with failing tests

**Files:**
- Modify: `backend/tests/geo_monitoring/agents/test_graph.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py`

**Interfaces:**
- Consumes: `run_analysis(db, run_id, llm_client=...) -> dict[str, Any]`.
- Produces: tests which assert a newly analysed Run does not emit the retired task codes or create `PlatformInsight`, and a manually seeded legacy `PlatformInsight` is hidden from the analysis payload.

- [x] **Step 1: Replace the legacy task-call assertion with a test for their absence**

```python
def test_analysis_does_not_call_or_persist_retired_insight_tasks(session_factory):
    llm = FakeLLMClient()
    # Seed one completed, valid-answer Run and execute run_analysis.
    result = run_analysis(db, seeded["run_id"], llm_client=llm)
    retired = {"classify_recommendation", "assess_risk", "generate_insights"}
    assert result["analysis_status"] == "completed"
    assert retired.isdisjoint({call.template_key for call in llm.calls})
    assert db.execute(select(PlatformInsight).where(PlatformInsight.run_id == seeded["run_id"])).scalars().all() == []
```

- [x] **Step 2: Run the graph test to verify the current implementation fails**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/agents/test_graph.py -k retired_insight_tasks`

Expected: FAIL because the current graph calls the retired templates and persists a `PlatformInsight` row.

- [x] **Step 3: Change the API test to mask a legacy platform insight**

```python
data = client.get(f"/api/geo-monitoring/runs/{run_id}/analysis").json()["data"]
platform = data["platforms"][0]
assert platform["improvement_json"] is None
assert platform["summary_json"] is None
```

- [x] **Step 4: Run the API test to verify the current reader fails**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_analysis_api.py -k observation_metrics_and_insight`

Expected: FAIL because the current reader exposes the seeded legacy insight.

### Task 2: Remove the retired LangGraph nodes, prompts, schemas, and writes

**Files:**
- Modify: `backend/app/geo_monitoring/agents/graph.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py`
- Modify: `backend/app/geo_monitoring/agents/schemas.py`
- Modify: `backend/app/geo_monitoring/agents/prompts.py`
- Modify: `backend/tests/geo_monitoring/agents/test_graph.py`
- Modify: `backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`

**Interfaces:**
- Consumes: `AnalysisState` after `load_run_data` and the existing `extract_brand_sentiment` result.
- Produces: graph path `load_run_data -> extract_brand_sentiment -> persist_results` for valid answers; `load_run_data -> persist_results` for skipped Runs; no `PlatformInsight` writes for new Runs.

- [x] **Step 1: Delete only the obsolete contracts**

Remove `RecommendationIntent`, `RecommendationIntentOutput`, `RiskLevel`, `RiskAssessmentOutput`, `InsightPriority`, `ImprovementSuggestion`, `InsightSummaryOutput`, and their three `OUTPUT_SCHEMAS` / `PROMPT_TEMPLATES` registrations. Keep schemas and prompts used by source classification, brand sentiment, and GEO generation configuration.

- [x] **Step 2: Simplify the graph and state**

```python
def _route_after_load(state: AnalysisState) -> str:
    return "persist_results" if state.get("analysis_status") == "skipped" else "extract_brand_sentiment"

graph.add_edge("extract_brand_sentiment", "persist_results")
```

Remove state fields and graph nodes exclusively used by recommendation classification, transient platform metrics, and platform insights.

- [x] **Step 3: Remove obsolete node helpers and persistence writes**

Delete `classify_answers`, `generate_insights`, `calculate_metrics`, their DTO deserialization/serialization helpers, and `PlatformInsight` upsert calls. `persist_results` must calculate terminal status from retained source-classifier degradation only, continue persisting execution records, and continue recording brand-sentiment runtime counts.

- [x] **Step 4: Update legacy expectations to the retained LLM operations**

Remove fake responses, imports, and assertions for the retired types. Assert the runtime duration set contains `load_run_data`, `extract_brand_sentiment`, and `persist_results`; retain tests for source type classification and brand-sentiment extraction.

- [x] **Step 5: Run graph and degradation tests**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/agents/test_graph.py backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`

Expected: PASS; no test imports or invokes a deleted output schema, and source-type / sentiment degradation semantics remain covered.

### Task 3: Stop exposing legacy PlatformInsight content while preserving API compatibility

**Files:**
- Modify: `backend/app/geo_monitoring/services/observation_readers.py`
- Modify: `backend/app/geo_monitoring/reports/observation_context.py`
- Modify: `backend/app/geo_monitoring/reports/renderer.py`
- Modify: `backend/app/geo_monitoring/reports/template_builder.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_kpis.py`

**Interfaces:**
- Consumes: Metric Engine facts and historical `PlatformInsight` rows.
- Produces: unchanged analysis API field names with `improvement_json=None` and `summary_json=None`; report contexts and templates that no longer render legacy platform insights. Deterministic report fallback recommendations remain unchanged because they are not produced by the retired tasks.

- [x] **Step 1: Make the analysis reader independent of `PlatformInsight`**

```python
def _insight_fields() -> dict[str, Any]:
    return {"improvement_json": None, "summary_json": None, "status": None}
```

Remove the `PlatformInsight` query from `build_overview_metrics_payload`; platform status must remain the deterministic analysis/collection status rather than LLM insight status.

- [x] **Step 2: Remove old report-context and template consumption**

Remove `PlatformInsight` import/query helpers, platform summary strings, LLM suggestion cards, and risk display. Keep deterministic KPI, citation/source, tracked-work, report-level source-optimization context, and existing deterministic fallback recommendation cards intact.

- [x] **Step 3: Run API and report regression tests**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_analysis_api.py backend/tests/geo_monitoring/reports/test_report_kpis.py`

Expected: PASS; seeded legacy rows are not exposed and deterministic report KPI tests still pass.

### Task 4: Record the feature boundary and verify the complete change

**Files:**
- Modify: `docs/superpowers/specs/2026-08-24-competitive-periodic-v2-report-llm-analysis-design.md`
- Create: `docs/change-notes/remove-obsolete-monitoring-insight-agents.md`

**Interfaces:**
- Consumes: the final graph and reader behavior from Tasks 2–3.
- Produces: an explicit record that report-worker LLM source optimization replaces the retired analysis-stage insight chain, with migration and compatibility behavior documented.

- [x] **Step 1: Add a design decision titled `D5：废止分析阶段旧洞察任务`**

Document that `classify_recommendation`, `assess_risk`, `generate_insights`, and their transient `calculate_metrics` consumer path are removed; explain that deterministic Metric Engine facts remain unchanged and report-stage source optimization uses frozen chapter 1/2 facts.

- [x] **Step 2: Document retained capability and compatibility rules**

State that `classify_domain_source_types` and `extract_brand_sentiment_phrases` remain; legacy platform-insight and AgentExecution data is retained without a destructive migration; future analysis payloads and reports do not display the legacy insight content.

- [x] **Step 3: Add the monitoring change-note**

Record affected API compatibility fields, analysis lifecycle change, database retention decision, configuration impact, and exact validation commands.

- [x] **Step 4: Run focused full verification**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/agents/test_graph.py backend/tests/geo_monitoring/agents/test_analysis_llm_degradation.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py backend/tests/geo_monitoring/test_analysis_api.py backend/tests/geo_monitoring/reports/test_report_kpis.py`

Run: `git diff --check`

Expected: all selected tests pass and `git diff --check` reports no whitespace errors.

## Self-Review

- Spec coverage: Tasks 1–2 remove the three legacy LLM tasks and their non-fact metric dependency; Task 3 stops API/report display while retaining historical database rows; Task 4 records the report-worker replacement boundary and validates the result.
- Placeholder scan: no task uses deferred implementation language; every behavior change has its focused command and expected outcome.
- Type consistency: the retained graph uses existing `extract_brand_sentiment(state, db, llm_client)` and `persist_results(state, db)` interfaces; no new public Python type or database column is introduced.
