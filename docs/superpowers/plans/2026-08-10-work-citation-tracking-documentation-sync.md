# Work Citation Tracking Documentation Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Synchronize every current monitoring-domain document for work citation tracking and provide a complete frontend integration guide without restoring the deleted geo-generate topic directory.

**Architecture:** `docs/API接口文档.md` remains the formal REST contract, while a new `docs/geo-monitor/作品引用追踪前端对接接口文档.md` owns detailed frontend examples and TypeScript types. Architecture, data-flow, ER, operations, prototype mapping, README, change-note, and integration log each receive only the facts that belong to their responsibility and link back to the two canonical contract documents.

**Tech Stack:** Markdown, Mermaid, FastAPI/OpenAPI, Pydantic schemas, TypeScript type declarations, PowerShell verification

**Current branch note:** The focused frontend guide, architecture, data-flow, ER, operations, README, and
change-note work is implemented here. Task 2 and the `_integration-log.md` portion of Task 4 are intentionally
deferred to the `test` integration stage under the repository documentation rules.

## Global Constraints

- Public routes are only `/api/geo-monitoring/projects/{project_id}/citation-tracking` and `/api/v1/geo-monitoring/projects/{project_id}/citation-tracking`.
- `/api/geo-generate/projects/{project_id}/citation-tracking` is removed and may appear only in explicit migration/deletion history.
- The current FastAPI routes, Pydantic schemas, service exceptions, tests, and generated OpenAPI are the factual source; deleted topic documents are not copied as current truth.
- Keep `docs/geo-generate/作品引用追踪/` deleted and do not recreate any file under it.
- Preserve current concurrent code and documentation edits; apply incremental patches instead of whole-file replacement.
- Do not modify business code, frontend code, database migrations, `.env`, or database state.
- Do not connect to local or remote databases and do not run real API or provider calls.
- Do not include credentials, real remote hosts, tokens, private URLs, or production data in examples.
- Do not stage, commit, merge, or push without explicit user authorization.

---

### Task 1: Create the canonical frontend integration guide

**Files:**
- Create: `docs/geo-monitor/作品引用追踪前端对接接口文档.md`
- Read: `backend/app/geo_monitoring/api/work_citation_tracking.py`
- Read: `backend/app/geo_monitoring/work_citation_schemas.py`
- Read: `backend/app/geo_monitoring/services/work_citation_tracking.py`
- Read: `backend/app/geo_monitoring/services/work_citation_files.py`
- Read: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: 9 FastAPI operations, `ResponseModel[T]`, `CitationTrackingPage[T]`, current error codes and file response behavior.
- Produces: a standalone frontend guide referenced by API, prototype, operations, README, and change-note documents.

- [x] **Step 1: Record common request rules**

Document the standard base path and compatibility path, `Authorization: Bearer <token>`, project ID rules, repeated `platform_codes`, ISO-8601 zoned timestamps, the left-closed/right-open interval, the default seven project-timezone calendar days, and the 366-day maximum.

- [x] **Step 2: Document the response and error envelopes**

Use these shapes:

```ts
export interface ApiResponse<T> {
  code: number;
  message: string;
  data: T;
}

export interface PageData<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}
```

Explain `401`, `40101`, `40400`, `40944`, `40945`, `422`, and `42215`, including the difference between HTTP status and business `code`.

- [x] **Step 3: Document all 9 operations with copyable examples**

For each operation, include method/path, query/body/form parameters, response example, UI usage, and empty/error behavior. Use neutral values such as project `1001`, work `2001`, `https://example.com/articles/geo-guide`, and `2026-08-01T00:00:00+08:00`.

- [x] **Step 4: Add complete TypeScript contract types**

Define the exact current fields from `work_citation_schemas.py` for summary, data scope, source performance, work/source/platform, citation summary, aliases, matched citations, mentioned brands, detail, import, delete, and pagination. Keep snake_case response fields unchanged; frontend mapping to camelCase is optional and must occur outside the wire types.

- [x] **Step 5: Add frontend orchestration and file handling guidance**

Document initial parallel loading of `/summary` and `/works`, filter resets to page 1, detail/citation drawer loading, `multipart/form-data` upload, `Content-Disposition` filename parsing, Blob download, duplicate/atomic-import error display, delete refresh, and link-status labels:

```ts
const linkStatusLabel = {
  checking: "待检查",
  normal: "正常",
  invalid: "无效",
  unknown: "待检查",
} as const;
```

- [x] **Step 6: Verify the guide against source names**

Run a schema-name comparison using `rg` against the new guide and `backend/app/geo_monitoring/work_citation_schemas.py`. Expected: every public response model and every route is represented; no old generate prefix is presented as callable.

### Task 2: Synchronize the formal API contract and prototype mapping

**Files:**
- Modify: `docs/API接口文档.md`
- Modify: `docs/原型功能_API映射整合精简版.md`

**Interfaces:**
- Consumes: Task 1 guide and current monitoring route/schema source.
- Produces: the formal monitoring API section and page-to-operation mapping.

- [ ] **Step 1: Add a top-level API navigation entry and section (deferred to `test`)**

Insert `作品引用追踪` before the appendices in `docs/API接口文档.md`, keeping existing numbering stable where practical. The section must list both public prefixes and all 9 operations.

- [ ] **Step 2: Document shared filters, deterministic scope, and enums (deferred to `test`)**

Record `start_at/end_at`, repeated `platform_codes`, `keyword`, `source_keyword`, `link_status`, `sort_by`, `sort_order`, `page`, and `page_size`. State the inventory-vs-filtered-metric distinction and exact URL/hash match behavior without duplicating implementation internals.

- [ ] **Step 3: Add concise request/response schemas and error codes (deferred to `test`)**

The formal API document includes one representative success envelope, one page envelope, batch body, import form field, binary responses, status values, and the five citation-specific business failures. Link to the frontend guide for exhaustive examples and TypeScript declarations.

- [ ] **Step 4: Add the prototype page mapping (deferred to `test`)**

Create a dedicated `作品引用追踪` page section in `docs/原型功能_API映射整合精简版.md` covering entry load, KPI cards, filters, works table, batch add, import/template/export, detail drawer, citation evidence, delete confirmation, loading/empty/error states, and field-to-component mapping.

- [ ] **Step 5: Update quick-reference tables and closing guidance (deferred to `test`)**

Add the page to page/API quick references and ensure the recommended frontend principles link to the new integration guide rather than restating all schemas.

### Task 3: Synchronize monitoring architecture, data flow, and ER documentation

**Files:**
- Modify: `docs/geo-monitor/设计文档.md`
- Modify: `docs/geo-monitor/数据流转说明.md`
- Modify: `docs/geo-monitor/ER图.md`

**Interfaces:**
- Consumes: current ORM table names, observation/citation facts, URL match keys, Worker/Scheduler boundaries.
- Produces: domain placement, downstream data flow, and logical entity relationships.

- [x] **Step 1: Add the citation-tracking design section**

Append a focused section to `设计文档.md` explaining monitoring-domain ownership, the module map, deterministic metrics, query-time logical matching, no reverse dependency on `geo_generate`, and links to the API/frontend documents.

- [x] **Step 2: Extend the data-flow overview and table inventory**

Add `geo_tracked_work` and `geo_tracked_work_url_alias` as monitoring inventory tables. Add a downstream flow:

```mermaid
flowchart LR
  Observation["合格 Observation"] --> Citation["ObservationCitation"]
  Citation --> MatchKey["URL 规范化与哈希键"]
  Work["TrackedWork + URL Alias"] --> MatchKey
  MatchKey --> Aggregate["作品概览 / 列表 / 详情 / 引用明细"]
  Aggregate --> Export["XLSX 导出"]
```

State that this flow reads persisted facts and does not create a new collection task.

- [x] **Step 3: Extend logical relationships in ER documentation**

Add `GEO_TRACKED_WORK` and `GEO_TRACKED_WORK_URL_ALIAS`, their project/work ownership, and a dotted/logical URL-match explanation to `GEO_OBSERVATION_CITATION`. Do not depict a physical foreign key where none exists.

- [x] **Step 4: Verify table and relation names**

Compare all added table/column names with `backend/app/geo_monitoring/models.py` and migrations `geo_monitoring_0041/0042`. Expected: no invented table, column, foreign key, or migration.

### Task 4: Synchronize operations, navigation, change-note, and integration records

**Files:**
- Modify: `docs/geo-monitor/AI应用监测平台操作手册.md`
- Modify: `README.md`
- Modify if required: `.env.example`
- Modify: `docs/change-notes/work-citation-tracking-monitoring-domain.md`
- Modify: `docs/change-notes/_integration-log.md`
- Verify existing changes: `docs/geo-generate/API接口文档.md`
- Verify existing changes: `docs/geo-generate/FEATURE_CHANGES.md`
- Verify existing changes: `docs/geo-generate/apifox/README.md`
- Verify existing changes: `docs/geo-generate/apifox/geo-generate.openapi.json`

**Interfaces:**
- Consumes: Tasks 1–3 and the existing monitoring-domain migration change-note.
- Produces: operator workflow, project navigation, documented integration result, and clean generation-domain boundary.

- [x] **Step 1: Add the operations workflow**

Document safe enablement (`Expand → 回填 → 验收 → Enable`), API/worker/scheduler startup, `work_tracking` queue, summary/list/detail verification, import/export, link-check states, and troubleshooting for `40400`, empty metrics, invalid links, `42215`, and `40945`.

- [x] **Step 2: Complete README navigation**

Link the formal API section, frontend integration guide, monitoring migration design, operations guide, and change-note. Ensure README does not point to the deleted geo-generate topic directory.

- [x] **Step 3: Review `.env.example` for completeness**

Compare existing `WORK_CITATION_TRACKING_*` variables with settings and the operations guide. Modify only missing/currently incorrect comments or variables; otherwise leave the file unchanged and record that verification in the change-note.

- [ ] **Step 4: Complete the integration log after merging to `test`**

Deferred integration action: add the total API/prototype result and one dated `_integration-log.md` entry after
the feature is merged to `test`. The feature branch change-note must state that this action remains pending.

- [x] **Step 5: Verify the generation-domain cleanup**

Confirm the deleted topic directory remains absent, generated geo-generate OpenAPI contains no citation-tracking path, and current geo-generate API/feature docs contain no active contract. Historical migration plans may mention the removed path only as history.

### Task 5: Run documentation acceptance checks

**Files:**
- Verify: every file from Tasks 1–4
- Verify: `docs/superpowers/specs/2026-08-10-work-citation-tracking-documentation-sync-design.md`
- Verify: `docs/superpowers/plans/2026-08-10-work-citation-tracking-documentation-sync.md`

**Interfaces:**
- Consumes: the completed documentation set.
- Produces: evidence that current docs agree with code and contain no broken links or sensitive data.

- [x] **Step 1: Verify route coverage**

Extract route decorators from `backend/app/geo_monitoring/api/work_citation_tracking.py` and confirm the
focused frontend guide contains all 9 method/path pairs and both monitoring prefixes. Formal API verification is
repeated during `test` integration.

- [x] **Step 2: Verify internal Markdown links**

Run a UTF-8 Python link checker over changed Markdown files, resolve relative links from each file, ignore `http(s)`/anchor links, and fail on missing local targets.

- [x] **Step 3: Scan contract remnants and secrets**

Run:

```powershell
rg -n "/api/geo-generate/.+citation-tracking" README.md docs
rg -n "docs/geo-generate/作品引用追踪" README.md docs
rg -n "(postgresql|redis)://[^<[:space:]]+@|Bearer [A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9]" README.md docs .env.example
```

Expected: old paths occur only in explicit migration/deletion history; the deleted topic path has no current navigation links; no real credential values are present.

- [x] **Step 4: Run formatting and scope checks**

Run:

```powershell
git diff --check -- docs README.md .env.example
git status --short
```

Expected: no whitespace errors, no conflict markers, no recreated `docs/geo-generate/作品引用追踪/`, and no business-code edits attributable to this documentation task.

- [x] **Step 5: Review the final documentation diff**

Read the complete diff for every edited documentation file, verify headings/tables/Mermaid render logically, confirm all facts match current code, and report any unrelated concurrent changes separately. Do not stage or commit.
