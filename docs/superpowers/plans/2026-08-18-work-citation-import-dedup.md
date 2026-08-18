# Work Citation Import Deduplication Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** Make XLS/XLSX work-citation imports deduplicate file and project URLs, return skipped duplicate details, remove the article-title length limit, and consistently expose safe import failure reasons.

**Architecture:** Keep the existing file safety parser, URL normalization, work persistence, link-check dispatch, and projection dispatch as single sources of truth. The file parser will preserve physical row metadata; a new import-only orchestration function will partition duplicate candidates before delegating the remaining records to the existing atomic create_works path. Manual batch creation retains its current conflict behavior.

**Tech Stack:** FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, PostgreSQL/SQLite, pytest, openpyxl, xlrd/xlwt.

**Spec:** docs/superpowers/specs/2026-08-18-work-citation-import-dedup-design.md

## Global Constraints

- Only POST /works/import changes duplicate handling; POST /works/batch must still return HTTP 409 and code 40944 for a duplicate project URL.
- URL equality must reuse build_citation_url_match_key and compare version, sha256, and normalized_url; it is project-scoped and includes non-deleted URL aliases.
- Keep all existing XLS/XLSX format, formula, external-link, encryption, compressed-size, file-size, sheet-count, and row-count protections.
- Duplicate rows are successful skips; malformed rows or non-duplicate business validation errors remain atomic failures with code 42215.
- Every expected import failure must include data.errors[].field, data.errors[].reason, and data.errors[].message; include row_no for row-level errors. Never expose raw database exceptions.
- Remove only the application and database title limit. Title remains trimmed and non-empty. URL remains limited by the existing 2048-character URL-matching contract.
- Do not add tables or indexes. Retain existing active URL unique indexes as the concurrency backstop.
- Use the project virtual environment executable only: .\backend\.venv\Scripts\python.exe. This worktree currently has no backend virtual environment, so execution must first provision or attach that required environment; do not substitute system Python.
- This feature branch updates the focused front-end handoff document and a monitoring change-note, not docs/API接口文档.md or docs/原型功能_API映射整合精简版.md.
- No frontend source changes are required; consumers must be able to read the expanded success payload.

---

## File Structure

| File | Responsibility |
| --- | --- |
| backend/app/geo_monitoring/work_citation_schemas.py | Title input constraint, internal parsed-row type, and typed import result/skipped-item response models. |
| backend/app/geo_monitoring/models.py | Persist TrackedWork.title without a VARCHAR length ceiling. |
| backend/alembic/versions/20260818_0046-geo_monitoring_0046_work_citation_import_dedup.py | Convert geo_tracked_work.title from VARCHAR(255) to TEXT with a guarded downgrade. |
| backend/app/geo_monitoring/services/work_citation_files.py | Preserve file row numbers, standardize parser failure reasons, and invoke import orchestration. |
| backend/app/geo_monitoring/services/work_citation_tracking.py | Partition import candidates, look up active aliases, retry concurrent conflicts, and reuse create_works for actual persistence. |
| backend/tests/geo_monitoring/test_work_citation_tracking_api.py | API, parser, schema, alias, concurrency, and no-write regression coverage. |
| docs/geo-monitor/作品引用追踪前端对接接口文档.md | Public import constraints, success fields, duplicate handling, and failure-reason contract. |
| docs/change-notes/work-citation-import-dedup.md | Feature-branch record of contract, data migration, UI impact, and verification. |

### Task 1: Remove the title length ceiling and migrate the column

**Files:**

- Modify: backend/app/geo_monitoring/work_citation_schemas.py: TrackedWorkCreateInput
- Modify: backend/app/geo_monitoring/models.py: TrackedWork.title
- Create: backend/alembic/versions/20260818_0046-geo_monitoring_0046_work_citation_import_dedup.py
- Modify: backend/tests/geo_monitoring/test_work_citation_tracking_api.py

**Interfaces:**

- Consumes: TrackedWorkCreateInput(title: str, url: str), TrackedWork.title, current Alembic head 20260816_0045.
- Produces: title accepts every non-empty Python string; the ORM and production schema store title as TEXT; OpenAPI omits title.maxLength.

- [ ] **Step 1: Add failing API and OpenAPI contract tests**

Add the following tests adjacent to the existing batch-create tests:

~~~python
def test_batch_create_accepts_title_longer_than_255_characters(client, project_id) -> None:
    title = "长标题" * 130
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={"items": [{"title": title, "url": "https://example.com/long-title"}]},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0, body
    assert body["data"]["items"][0]["title"] == title


def test_work_citation_openapi_does_not_publish_a_title_max_length(client) -> None:
    schema = client.get("/openapi.json").json()["components"]["schemas"][
        "TrackedWorkCreateInput"
    ]

    assert schema["properties"]["title"]["minLength"] == 1
    assert "maxLength" not in schema["properties"]["title"]
~~~

- [ ] **Step 2: Run the two tests and verify the first test fails because Pydantic enforces 255 characters**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "longer_than_255 or does_not_publish_a_title_max_length"
~~~

Expected: FAIL; the create request is rejected with the current title max_length validation and the OpenAPI schema exposes maxLength 255.

- [ ] **Step 3: Remove the runtime and ORM limits**

In TrackedWorkCreateInput, replace the title declaration with:

~~~python
title: str = Field(min_length=1)
~~~

Keep the existing shared strip_required_fields validator unchanged, so whitespace-only titles still fail. In TrackedWork, replace String(255) with Text:

~~~python
title: Mapped[str] = mapped_column(Text, nullable=False)
~~~

Do not alter the URL, domain, source-name, or query-filter length limits.

- [ ] **Step 4: Add the Alembic migration**

Create backend/alembic/versions/20260818_0046-geo_monitoring_0046_work_citation_import_dedup.py with revision 20260818_0046 and down_revision 20260816_0045. Use sa.Text() in upgrade. For SQLite, use batch_alter_table to change title; for PostgreSQL, use op.alter_column with existing_type=sa.String(length=255), type_=sa.Text(), and existing_nullable=False.

Before downgrade, execute:

~~~python
max_title_length = bind.execute(
    sa.text("SELECT COALESCE(MAX(length(title)), 0) FROM geo_tracked_work")
).scalar_one()
if max_title_length > 255:
    raise RuntimeError(
        "cannot downgrade geo_tracked_work.title while titles exceed 255 characters"
    )
~~~

Only then change TEXT back to VARCHAR(255), using the same SQLite/PostgreSQL branch. This prevents a schema downgrade from silently truncating data.

- [ ] **Step 5: Re-run the focused tests and validate the migration definition**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "longer_than_255 or does_not_publish_a_title_max_length"
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini heads
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini upgrade head --sql
~~~

Expected: both tests PASS; one head is 20260818_0046; generated upgrade SQL changes geo_tracked_work.title to TEXT without creating a new table.

- [ ] **Step 6: Commit the independently verified title change**

~~~powershell
git add backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/models.py backend/alembic/versions/20260818_0046-geo_monitoring_0046_work_citation_import_dedup.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat: remove work citation title length limit"
~~~

### Task 2: Preserve import row metadata and standardize parser failure reasons

**Files:**

- Modify: backend/app/geo_monitoring/work_citation_schemas.py
- Modify: backend/app/geo_monitoring/services/work_citation_files.py
- Modify: backend/tests/geo_monitoring/test_work_citation_tracking_api.py

**Interfaces:**

- Consumes: XLS/XLSX rows accepted by _validate_table, existing BusinessException response shape.
- Produces: TrackedWorkImportRow(row_no: int, title: str, url: str); parse_import_file(...) returns list[TrackedWorkImportRow]; every _import_error call writes reason.

- [ ] **Step 1: Add failing parser and error-payload tests**

Add these tests:

~~~python
def test_parse_import_file_preserves_physical_excel_row_numbers() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题"])
    sheet.append(["https://example.com/one", "第一篇"])
    sheet.append(["", ""])
    sheet.append(["https://example.com/two", "第二篇"])
    output = BytesIO()
    workbook.save(output)

    rows = work_citation_files.parse_import_file(
        output.getvalue(), filename="rows.xlsx"
    )

    assert [(row.row_no, row.title, row.url) for row in rows] == [
        (2, "第一篇", "https://example.com/one"),
        (4, "第二篇", "https://example.com/two"),
    ]


def test_import_parser_error_exposes_reason(client, project_id) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题"])
    sheet["A2"] = "https://example.com/formula"
    sheet["B2"] = "=CONCAT(\"不允许\", \"公式\")"
    output = BytesIO()
    workbook.save(output)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "formula.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    error = response.json()["data"]["errors"][0]
    assert error["field"] == "file"
    assert error["reason"] == "formula_not_allowed"
    assert error["message"] == "不允许公式单元格"
~~~

- [ ] **Step 2: Run the tests and verify they fail against the current parser**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "preserves_physical_excel_row_numbers or parser_error_exposes_reason"
~~~

Expected: FAIL because parsed items do not have row_no and parser errors omit reason.

- [ ] **Step 3: Introduce the parsed-row type and retain original row numbers**

In work_citation_schemas.py, import dataclass and add:

~~~python
@dataclass(frozen=True, slots=True)
class TrackedWorkImportRow:
    row_no: int
    title: str
    url: str
~~~

In work_citation_files.py, make _validate_table, _parse_xlsx, _parse_xls, and parse_import_file return list[TrackedWorkImportRow]. Construct rows as:

~~~python
items.append(TrackedWorkImportRow(row_no=row_no, title=title, url=url))
~~~

Keep the existing 1000 non-empty row limit, blank-row skipping, required raw URL check, and source-cell safety checks. Defer title-model construction and URL normalization to import orchestration so a later duplicate row can be skipped before its title is validated.

- [ ] **Step 4: Make expected parser errors machine-readable**

Change _import_error to require a reason argument and build:

~~~python
error = {"field": field, "reason": reason, "message": message}
~~~

Use these exact reason values at every existing parser error site:

| Condition | reason |
| --- | --- |
| Empty upload | empty_file |
| File too large | file_too_large |
| Unsupported extension/signature | unsupported_file_format |
| Corrupt XLS/XLSX | invalid_workbook |
| Encrypted XLSX | encrypted_workbook |
| External links | external_links_not_allowed |
| Macros or embedded objects | embedded_content_not_allowed |
| Formula cells | formula_not_allowed |
| Merged cells | merged_cells_not_allowed |
| Sheet count, visible-sheet, row, column, archive member, uncompressed-size, compression-ratio limits | workbook_limit_exceeded |
| Missing or wrong headers | invalid_header |
| Extra business columns | unexpected_column_data |
| Empty URL | required_url |
| Empty title on a retained row | required_title |
| No data rows | empty_import |

Keep the existing Chinese messages unchanged except where a message must distinguish a retained-row title error. All expected parser errors use code 42215 and the top-level message “作品导入校验失败”.

- [ ] **Step 5: Re-run parser/error tests and existing template/file-safety regression tests**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "preserves_physical_excel_row_numbers or parser_error_exposes_reason or import_template or import_xls_rejects_formula_records or rejects_archive"
~~~

Expected: PASS; every asserted parser failure includes field, reason, and message.

- [ ] **Step 6: Commit the parser-contract change**

~~~powershell
git add backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_files.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat: preserve import rows and error reasons"
~~~

### Task 3: Skip duplicate URLs during import and return typed upload results

**Files:**

- Modify: backend/app/geo_monitoring/work_citation_schemas.py
- Modify: backend/app/geo_monitoring/services/work_citation_files.py
- Modify: backend/app/geo_monitoring/services/work_citation_tracking.py
- Modify: backend/tests/geo_monitoring/test_work_citation_tracking_api.py

**Interfaces:**

- Consumes: list[TrackedWorkImportRow], build_citation_url_match_key, TrackedWorkUrlAlias, create_works, and the active alias unique index.
- Produces: create_import_works(db: Session, project_id: int, rows: list[TrackedWorkImportRow]) -> dict; TrackedWorkImportResult fields unique_row_count, skipped_count, skipped_items; duplicate reasons duplicate_in_file and duplicate_in_project.

- [ ] **Step 1: Add failing end-to-end duplicate tests**

Add a small test helper:

~~~python
def _upload_import_xlsx(client, project_id: int, rows: list[tuple[str, str]]):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题"])
    for url, title in rows:
        sheet.append([url, title])
    output = BytesIO()
    workbook.save(output)
    return client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "works.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
~~~

Add these assertions:

~~~python
def test_import_skips_file_and_project_duplicate_urls(client, project_id) -> None:
    existing = _create_work(client, project_id, url="https://example.com/already")

    response = _upload_import_xlsx(
        client,
        project_id,
        [
            ("https://EXAMPLE.com/new#fragment", "首次保留"),
            ("https://example.com/new", "文件内重复"),
            ("https://example.com/already", "库内重复"),
            ("https://example.com/created", "新建作品"),
        ],
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["parsed_row_count"] == 4
    assert data["unique_row_count"] == 3
    assert data["created_count"] == 2
    assert data["skipped_count"] == 2
    assert data["skipped_items"] == [
        {
            "row_no": 3,
            "title": "文件内重复",
            "url": "https://example.com/new",
            "reason": "duplicate_in_file",
            "message": "作品链接与文件第 2 行重复，已跳过",
            "duplicate_of_row_no": 2,
            "existing_work_id": None,
        },
        {
            "row_no": 4,
            "title": "库内重复",
            "url": "https://example.com/already",
            "reason": "duplicate_in_project",
            "message": "作品链接已在当前项目追踪，未重复创建",
            "duplicate_of_row_no": None,
            "existing_work_id": existing["id"],
        },
    ]


def test_import_with_only_project_duplicates_succeeds_without_creating_work(
    client, project_id
) -> None:
    _create_work(client, project_id, url="https://example.com/existing-only")

    response = _upload_import_xlsx(
        client,
        project_id,
        [("https://example.com/existing-only", "已存在")],
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["created_count"] == 0
    assert data["items"] == []
    assert data["projection_pending_count"] == 0
    assert data["link_check_queued"] is False
    assert data["skipped_items"][0]["reason"] == "duplicate_in_project"
~~~

Also update the existing manual-batch duplicate test so it continues to assert HTTP 409, code 40944, and duplicate_in_project.

- [ ] **Step 2: Run duplicate tests and verify the import test currently fails with 40944**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "skips_file_and_project_duplicate_urls or only_project_duplicates or batch_add_list_duplicate"
~~~

Expected: FAIL for the two import tests because the current service rejects duplicate URLs; the manual-batch regression remains PASS.

- [ ] **Step 3: Add typed response fields**

In work_citation_schemas.py, add:

~~~python
class TrackedWorkImportSkippedItem(BaseModel):
    row_no: int
    title: str
    url: str
    reason: str
    message: str
    duplicate_of_row_no: int | None = None
    existing_work_id: int | None = None


class TrackedWorkImportResult(TrackedWorkBatchResult):
    file_name: str
    parsed_row_count: int
    unique_row_count: int
    skipped_count: int
    skipped_items: list[TrackedWorkImportSkippedItem]
~~~

Retain all inherited fields and do not add skipped fields to TrackedWorkBatchResult.

- [ ] **Step 4: Implement import-only candidate partitioning**

In work_citation_tracking.py, import dataclass and declare the following private type and helper before create_import_works:

~~~python
@dataclass(frozen=True, slots=True)
class _ImportCreateCandidate:
    row: TrackedWorkImportRow
    item: TrackedWorkCreateInput
    key: CitationUrlMatchKey


def _remove_existing_import_candidates(
    db: Session,
    project_id: int,
    candidates: list[_ImportCreateCandidate],
) -> tuple[list[_ImportCreateCandidate], list[dict[str, object]]]:
    """Return candidates not represented by an active project URL alias and skips."""
~~~

The helper performs the single alias lookup described below and returns skipped-item dictionaries using the import response field names. Its first return value preserves source-row order.

Then add:

~~~python
def create_import_works(
    db: Session,
    project_id: int,
    rows: list[TrackedWorkImportRow],
) -> dict:
    """Create only non-duplicate import rows and report all duplicate skips."""
~~~

For each TrackedWorkImportRow in source-row order:

1. Build a CitationUrlMatchKey. If it is None, raise BusinessException with code 42215 and one error item containing row_no, field url, reason invalid_url, and message “作品链接无效”.
2. Use the tuple (key.version, key.sha256, key.normalized_url) as the in-file key.
3. On a repeated key, append a skipped item with duplicate_in_file, the first row number, and the exact message asserted by the test.
4. On the first key, construct TrackedWorkCreateInput(title=row.title, url=row.url), then create an _ImportCreateCandidate. Map Pydantic title validation failures to required_title with the physical row number.
5. Query TrackedWorkUrlAlias once for all remaining hashes, constrained by project_id and is_deleted=false, selecting url_match_version, url_match_hash, normalized_url, and work_id.
6. Move matching candidates to skipped_items with duplicate_in_project and existing_work_id; retain only non-matches.
7. Call create_works(db, project_id, remaining_items) for actual persistence. Merge its existing created_count, items, link_check_queued, and projection_pending_count with unique_row_count, skipped_count, and skipped_items.

Order skipped_items by original row_no, regardless of whether the reason is file or project duplicate. An all-skipped import must return the batch-result zero values without calling create_works, actor send, or projection dispatch.

Change work_citation_files.import_works so it passes parsed rows to create_import_works and then appends file_name and parsed_row_count. Do not duplicate create_works persistence code in the file service.

- [ ] **Step 5: Handle a concurrent unique-index conflict without losing non-conflicting rows**

Wrap the create_works call in a bounded retry loop:

~~~python
remaining = candidates
for _attempt in range(len(candidates) + 1):
    remaining, newly_skipped = _remove_existing_import_candidates(
        db, project_id, remaining
    )
    skipped_items.extend(newly_skipped)
    if not remaining:
        break
    try:
        created_result = create_works(db, project_id, [item.item for item in remaining])
        break
    except BusinessException as exc:
        if exc.code != 40944:
            raise
else:
    raise BusinessException(
        "导入保存失败，请稍后重试",
        code=500,
        status_code=500,
        data={
            "errors": [
                {
                    "field": "file",
                    "reason": "persist_failed",
                    "message": "导入保存失败，请稍后重试",
                }
            ]
        },
    )
~~~

Deduplicate skipped candidates by physical row number when merging retry results. The existing create_works rollback protects every unsuccessful retry, and the final successful create_works call remains atomic for its non-conflicting rows.

- [ ] **Step 6: Add the concurrency and invalid-row atomicity regression tests**

Use a second session to create the first candidate immediately before the first outer create_works call:

~~~python
def test_import_rechecks_concurrent_duplicate_and_creates_other_rows(
    db, session_factory, project_id, monkeypatch
) -> None:
    from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput

    original_create_works = work_citation_tracking.create_works
    injected = False

    def create_with_one_competitor(database, target_project_id, items):
        nonlocal injected
        if not injected:
            injected = True
            with session_factory() as competitor_db:
                original_create_works(
                    competitor_db,
                    target_project_id,
                    [TrackedWorkCreateInput(title="竞争写入", url=items[0].url)],
                )
        return original_create_works(database, target_project_id, items)

    monkeypatch.setattr(
        work_citation_tracking, "create_works", create_with_one_competitor
    )
    result = work_citation_files.import_works(
        db,
        project_id,
        content=_xlsx_bytes(
            [
                ("https://example.com/race-a", "A"),
                ("https://example.com/race-b", "B"),
            ]
        ),
        filename="race.xlsx",
    )

    assert result["created_count"] == 1
    assert result["skipped_items"][0]["reason"] == "duplicate_in_project"
    assert result["skipped_items"][0]["url"] == "https://example.com/race-a"
~~~

Define _xlsx_bytes in the same test module using the workbook construction in _upload_import_xlsx, returning output.getvalue(). Add an invalid non-duplicate URL upload test asserting 42215, invalid_url, physical row_no 2, and that the work list total is unchanged.

- [ ] **Step 7: Run the import regression suite and OpenAPI response checks**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py -k "import or batch_add_list_duplicate or citation_tracking_openapi"
~~~

Expected: PASS; manual batch conflict behavior is unchanged, duplicate imports succeed with skipped_items, malformed rows remain atomic failures, and the import result OpenAPI schema contains the new typed fields.

- [ ] **Step 8: Commit the import behavior change**

~~~powershell
git add backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/services/work_citation_files.py backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat: skip duplicate work citation imports"
~~~

### Task 4: Update the external contract record and run final verification

**Files:**

- Modify: docs/geo-monitor/作品引用追踪前端对接接口文档.md: sections 5.1, 6.3, and 6.4 plus TypeScript response types
- Create: docs/change-notes/work-citation-import-dedup.md
- Verify: backend/tests/geo_monitoring/test_work_citation_tracking_api.py

**Interfaces:**

- Consumes: the Task 1 title behavior and Task 3 import result/error schemas.
- Produces: an implementation-accurate front-end integration contract and change-note; no total-monitoring-document edits.

- [ ] **Step 1: Update the focused front-end handoff document**

Make these exact documentation changes:

1. In the common title constraints, replace “1～255 字符” with “去除首尾空白后非空；后端不设置字符数上限”.
2. In section 6.4, replace “任一行错误时整批回滚” with “重复 URL 为成功跳过；其余文件结构、URL 或保留行标题错误时整批回滚”.
3. Add unique_row_count, skipped_count, and skipped_items to the successful import data table.
4. Document skipped_items.row_no as the original Excel physical row number, duplicate_in_file and duplicate_in_project as the two success-side reasons, and the optional duplicate_of_row_no/existing_work_id fields.
5. Replace the error example with one containing field, reason, message, and row_no, and state that every expected import error includes reason.
6. Update TypeScript interfaces for TrackedWorkImportResult and TrackedWorkImportSkippedItem with the precise nullable fields from the Pydantic schema.
7. Explain that an all-skipped upload is code=0, created_count=0, and should be displayed as an upload-completed result rather than an error.

- [ ] **Step 2: Add the monitoring change-note**

Create docs/change-notes/work-citation-import-dedup.md with these sections:

~~~markdown
# 作品引用导入去重与标题限制调整

## 契约变化

## 数据库与迁移

## 前端影响

## 生命周期、配置与部署影响

## 验证
~~~

Under 契约变化, document the three new success fields, skipped-item schema, preserved 42215 error shape, and unchanged manual batch 40944 behavior. Under 数据库与迁移, record VARCHAR(255) to TEXT and guarded downgrade behavior. Under 前端影响, state the upload completion UI must show skipped reasons and that no page route changes. Under 生命周期、配置与部署影响, state no config, worker, task lifecycle, or deployment configuration changes. Under 验证, list the exact pytest and Alembic commands from Step 3.

- [ ] **Step 3: Run final behavior, migration, and documentation checks**

Run:

~~~powershell
& .\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini heads
& .\backend\.venv\Scripts\alembic.exe -c .\backend\alembic.ini upgrade head --sql
git diff --check
rg -n "1～255|max_length=255|String\(255\).*title" docs/geo-monitor/作品引用追踪前端对接接口文档.md backend/app/geo_monitoring/work_citation_schemas.py backend/app/geo_monitoring/models.py
~~~

Expected: the API suite passes; Alembic has one 20260818_0046 head and produces upgrade SQL; diff check is clean; the final ripgrep command returns no title-limit occurrences.

- [ ] **Step 4: Inspect the final diff and commit documentation**

Run:

~~~powershell
git status --short
git diff --check
git diff -- docs/geo-monitor/作品引用追踪前端对接接口文档.md docs/change-notes/work-citation-import-dedup.md
git add docs/geo-monitor/作品引用追踪前端对接接口文档.md docs/change-notes/work-citation-import-dedup.md
git commit -m "docs: document work citation import deduplication"
~~~

Confirm the diff contains no total-document edits, no credentials, and no unrelated changes.

## Plan Self-Review

- Spec coverage: Task 1 implements removal of both title limits and migration; Task 2 preserves rows and adds every expected parser failure reason; Task 3 implements file/project deduplication, typed success output, retained atomic validation, and concurrent conflict recovery; Task 4 updates the required focused contract and change-note.
- Placeholder scan: all planned files, function names, fields, error reasons, assertions, commands, migration revision, and commit messages are concrete.
- Type consistency: TrackedWorkImportRow is produced by parse_import_file and consumed by create_import_works; create_import_works is invoked by import_works; TrackedWorkImportSkippedItem is returned by TrackedWorkImportResult and documented for consumers.
