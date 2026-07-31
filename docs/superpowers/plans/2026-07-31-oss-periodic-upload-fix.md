# OSS Periodic Upload Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ensure periodic PDF reports upload with a `.pdf` filename and make OSS business-code failures diagnosable without exposing credentials or full upstream responses.

**Architecture:** Keep report creation and OSS transport unchanged. Extend only the periodic filename builder so the display/upload name is a bounded `.pdf` filename, and emit a redacted structured log when a successful HTTP response contains a non-200 OSS business code. The persisted report error remains the existing terse, safe error string.

**Tech Stack:** Python 3.11, SQLAlchemy, httpx, pytest, project structured logging.

## Global Constraints

- Keep `GeoReport.file_name` at most 255 characters, including `.pdf`.
- Do not log or persist passwords, access tokens, Authorization values, encrypt-key values, request bodies, or full upstream response bodies.
- Keep successful upload, confirm, retry, and API response contracts unchanged.
- Do not commit, push, or alter runtime Nacos/Docker configuration without explicit user instruction.

---

### Task 1: Prove the two missing behaviors with focused tests

**Files:**

- Modify: `backend/tests/geo_monitoring/reports/test_oss_client.py`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`

**Interfaces:**

- Consumes: `periodic_file_name(report_type, period_start, period_end, brand_name)`.
- Consumes: `OSSClient.upload(file_name, content, content_type)` and `OSSUnrecoverableError`.
- Produces: regression tests for a periodic PDF extension and a redacted OSS business-error log.

- [ ] **Step 1: Write the failing filename test**

```python
def test_periodic_file_name_returns_pdf_extension_within_database_limit():
    name = periodic_file_name(
        "weekly", datetime(2026, 7, 27), datetime(2026, 8, 3), brand_name="品牌"
    )
    assert name == "品牌 2026 年第 31 周综合监测分析报告.pdf"
    assert len(periodic_file_name("weekly", datetime(2026, 7, 27), datetime(2026, 8, 3), brand_name="品" * 300)) == 255
```

- [ ] **Step 2: Run the filename test and verify it fails**

Run: `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_periodic_batch_actor.py::test_periodic_file_name_formats_by_report_type`

Expected: FAIL because the current value has no `.pdf` extension.

- [ ] **Step 3: Write the failing OSS business-error diagnostic test**

```python
def test_business_code_logs_redacted_upstream_message_and_trace_id(caplog):
    response = {"code": 500, "msg": "upstream Bearer SECRET-TOKEN failed"}
    # Mock transport returns response with X-Request-ID: req-123.
    with pytest.raises(OSSUnrecoverableError, match="oss step=upload business_code=500"):
        client.upload(file_name="report.pdf", content=b"x", content_type="application/pdf")
    assert "req-123" in caplog.text
    assert "SECRET-TOKEN" not in caplog.text
```

- [ ] **Step 4: Run the diagnostic test and verify it fails**

Run: `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_oss_client.py::test_business_code_logs_redacted_upstream_message_and_trace_id`

Expected: FAIL because the current client discards the business response message and trace ID.

### Task 2: Implement the smallest safe behavior change

**Files:**

- Modify: `backend/app/geo_monitoring/reports/periodic_service.py:44-81`
- Modify: `backend/app/geo_monitoring/reports/oss_client.py:234-242`
- Modify: `backend/tests/geo_monitoring/reports/test_oss_client.py`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_batch_actor.py`

**Interfaces:**

- Produces: `periodic_file_name(...) -> str` ending in `.pdf` and still capped at 255 characters; re-dispatched historical failed periodic PDF rows are normalized to the same extension before queueing.
- Produces: a warning log for non-200 OSS business responses containing only the step, business code, redacted message summary, and optional request trace ID.

- [ ] **Step 1: Reserve the `.pdf` suffix in periodic filename construction**

```python
suffix = f" {iso_year} 年第 {iso_week} 周综合监测分析报告.pdf"
return _fit_file_name(brand, suffix)
```

Apply the same `.pdf` suffix rule to monthly, quarterly, and yearly names.

- [ ] **Step 1a: Repair legacy failed periodic PDF rows before re-dispatch**

```python
repaired_name = _ensure_pdf_extension(existing.file_name)
if repaired_name != existing.file_name:
    existing.file_name = repaired_name
    db.commit()
```

Run this only after excluding completed and fresh-generating reports, and before `dispatch_report`, so the worker observes the committed name.

- [ ] **Step 2: Log an allowlisted, redacted upstream business-error summary**

```python
logger.warning(
    "oss step=%s business_error code=%s message=%s trace_id=%s",
    step,
    body.get("code"),
    redact_sensitive_text(str(body.get("msg") or body.get("message") or ""))[:160],
    _response_trace_id(resp.headers),
)
raise OSSUnrecoverableError(f"oss step={step} business_code={body.get('code')}")
```

Read only known trace headers (`x-request-id`, `x-trace-id`, `trace-id`) and leave the exception/persisted report error unchanged.

- [ ] **Step 3: Run both focused tests and verify they pass**

Run: `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_periodic_batch_actor.py backend\\tests\\geo_monitoring\\reports\\test_oss_client.py`

Expected: PASS.

### Task 3: Record the contract impact and verify the fix

**Files:**

- Create: `docs/change-notes/oss-periodic-upload-fix.md`

**Interfaces:**

- Produces: a feature-branch change note documenting the filename correction, safe diagnostics, test evidence, and deployment impact.

- [ ] **Step 1: Add the change note**

Document that new periodic PDF reports store/upload a `.pdf` filename; an existing failed periodic PDF row is normalized to the same name when it is retried after rebuilding/restarting `worker-report`.

- [ ] **Step 2: Run targeted regression and static checks**

Run: `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_periodic_batch_actor.py backend\\tests\\geo_monitoring\\reports\\test_oss_client.py backend\\tests\\geo_monitoring\\reports\\test_report_generation_oss.py`

Run: `git diff --check`

Expected: all tests pass and `git diff --check` is silent.

- [ ] **Step 3: Synchronize the existing CodeGraph index after source edits**

Run: `codegraph status`, then `codegraph sync`, then `codegraph status`.

Expected: successful sync; report a sync failure separately from test results.
