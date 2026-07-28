# Brand Sentiment Analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or implement inline with TDD. Steps use checkbox syntax.

**Goal:** Implement backend brand sentiment phrase extraction on new runs, persist extraction/phrase rows and metric snapshots, and expose trend / word-cloud / drill-down APIs — without frontend or report export.

**Architecture:** Add ORM tables + Agent LLM task `extract_brand_sentiment_phrases`. New LangGraph node after insights extracts phrases for Prompt-text brand hits, writes rows without affecting run status. Query APIs use `resolve_history_scope` (daily-latest) and phrase/extraction tables.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, Pydantic, LangGraph, pytest, FakeLLMClient.

## Global Constraints

- Only positive/negative phrases; empty items → success.
- Prompt-text match on target brand name or enabled aliases.
- LLM failure → extraction `failed` only; no change to run analysis_status.
- No historical backfill; no report export; no frontend/.
- Do not overwrite deterministic brand metrics (`positive_rate` etc.).
- New metric codes: `brand_sentiment_positive_rate`, `brand_sentiment_negative_rate`.
- Feature branch must add `docs/change-notes/brand-sentiment-analysis.md`; do not edit master API docs.

## File Map

- Create: `backend/alembic/versions/20260727_0026-geo_monitoring_0026_brand_sentiment.py`
- Modify: `backend/app/geo_monitoring/models.py` — ORM classes
- Modify: `backend/app/geo_monitoring/agents/schemas.py` — LLM output schemas + OUTPUT_SCHEMAS
- Modify: `backend/app/geo_monitoring/agents/prompts.py` — prompt template
- Create: `backend/app/geo_monitoring/services/brand_sentiment.py` — match, extract persist, metrics, queries
- Modify: `backend/app/geo_monitoring/agents/nodes.py` / `graph.py` — new node
- Create: `backend/app/geo_monitoring/api/brand_sentiment.py`
- Modify: `backend/app/geo_monitoring/api/__init__.py`
- Modify: `backend/app/geo_monitoring/schemas.py` — API response schemas
- Create: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
- Create: `docs/change-notes/brand-sentiment-analysis.md`

### Task 1: Migration + ORM + matching helper (TDD)

- [ ] Write failing tests for prompt match + model uniqueness
- [ ] Add migration 0026 + ORM models
- [ ] Implement `match_prompt_brand` helper

### Task 2: LLM schema/prompt + extraction pipeline (TDD)

- [ ] Write failing tests for extraction success/empty/failed/skip/dedupe
- [ ] Add schemas + prompt + FakeLLMClient support
- [ ] Wire graph node; write metric snapshots

### Task 3: APIs (TDD)

- [ ] Write failing API tests for trend / phrases / answers / filters
- [ ] Implement service queries + router
- [ ] Add change-note; run pytest + alembic + git diff --check

**Note:** User forbade auto-commit; skip git commit steps.
