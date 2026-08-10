# Citation Tracking Scope Reduction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reduce confirmed redundancy in the citation-tracking change set without changing its API, database schema, deterministic citation rules, link-check capability, or deployment safety boundary.

**Architecture:** Keep the current `geo_generate → geo_monitoring` dependency direction and the `0038/0039` migration chain. Remove process-local instrumentation that has no production reader, centralize the citation-to-alias SQL predicate, and trim obsolete implementation history while preserving current contracts and verification evidence.

**Tech Stack:** Python 3.11+, FastAPI, SQLAlchemy 2.0, Alembic, pytest, Ruff, Markdown, Git.

## Global Constraints

- Preserve the existing API paths, response schemas, database tables, migrations, URL normalization rules, tenant isolation, feature flags, import/export behavior, and link-check subsystem.
- Do not rewrite `geo_monitoring_0037`; keep citation migrations as `geo_monitoring_0038` and `geo_monitoring_0039`.
- Use the repository `backend/.venv` for Python, pytest, Ruff, and Alembic commands.
- Do not operate on the public test database, run backfill `--apply`, enable the feature, or perform real outbound link checks.
- Update `docs/geo-generate/FEATURE_CHANGES.md` when the observable operations contract changes.
- Commit and push only after all scoped verification passes.

---

### Task 1: Remove process-local metrics without a production consumer

**Files:**
- Delete: `backend/app/geo_generate/services/work_tracking_metrics.py`
- Delete: `backend/tests/geo_generate/test_work_tracking_metrics.py`
- Modify: `backend/app/geo_generate/api/work_citation_tracking.py`
- Modify: `backend/app/geo_generate/services/work_citation_files.py`
- Modify: `backend/app/geo_generate/services/work_link_checker.py`
- Modify: citation-tracking SPEC, PLAN, DESIGN, user guide, and feature changes

**Interfaces:**
- Removes: `observe_query`, `record_link_check`, `record_import_rows`, `record_export_events`, `snapshot_work_tracking_metrics`, `reset_work_tracking_metrics`.
- Preserves: API return values, business exceptions, file bytes, link-check state transitions, and database-backed release observability.

- [ ] Remove imports and metric-only wrappers/calls while leaving business control flow unchanged.
- [ ] Delete the orphan module and its self-contained test.
- [ ] Search the repository and require zero remaining production references.
- [ ] Update current documentation to describe the database-backed release observability that remains.

### Task 2: Centralize deterministic citation URL matching

**Files:**
- Modify: `backend/app/geo_generate/services/work_citation_tracking.py`
- Test: `backend/tests/geo_generate/test_work_citation_tracking_api.py`
- Test: `backend/tests/geo_monitoring/test_work_citation_urls.py`

**Interfaces:**
- Produces: one private SQLAlchemy predicate builder accepting alias version, hash, and normalized URL expressions or literal values.
- Preserves: version/hash/full-URL matching and the legacy null-hash prefix plus full-URL comparison.

- [ ] Record the existing three call sites and their current regression coverage.
- [ ] Add the private predicate builder and replace all three duplicate predicates.
- [ ] Run URL and API tests to prove result sets remain unchanged.

### Task 3: Remove scoped review noise

**Files:**
- Modify: `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/PLAN.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

**Interfaces:**
- Preserves: existing committed release and test-stability fixes without rewriting local history.
- Removes: detailed history for frontend files explicitly excluded from this backend delivery.

- [ ] Replace the obsolete frontend implementation transcript with a concise historical boundary note.
- [ ] Keep SPEC/PLAN completeness and all internal Markdown links valid.

### Task 4: Verify, commit, and push

**Files:**
- Verify all modified files; do not introduce additional behavior changes.

**Interfaces:**
- Produces: a tested follow-up commit on `dev-feat/fqm-work_citation_tracking` and pushes it to `origin/dev-feat/fqm-work_citation_tracking`.

- [ ] Run citation URL, citation API, file import/export, link-check, scheduler, release-observability, migration baseline, and migration roundtrip tests.
- [ ] Run Ruff for every changed Python file, Alembic `heads`, documentation structure/link checks, conflict-marker search, and `git diff --check`.
- [ ] Review the final diff against `origin/dev-feat/fqm-work_citation_tracking` for unrelated or sensitive content.
- [ ] Commit with a scoped Chinese or Conventional Commit message and push the current branch to the named remote branch.
