# Report Issue Intra-Field Deduplication Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Permit normal thematic overlap among different content fields of one report source-optimization issue, while retaining duplicate prevention between different issues and between article directions.

**Architecture:** `validate_report_source_optimization_issue` will continue to build its duplicate baseline from already accepted issues. Article directions keep their own within-array deduplication. `problem`, `how_to_optimize`, and `recommendation` will each be checked only against the accepted-issue baseline, so checking an earlier field in the same LLM response cannot reject a later field.

**Tech Stack:** Python 3, Pydantic, pytest.

**Spec:** Current user request in this conversation: remove the non-essential same-issue prior-field duplicate validation after evaluation; preserve meaningful report-quality checks.

## Global Constraints

- Do not relax duplicate detection between previously accepted issues.
- Keep `article_plan` directions non-duplicated within one issue.
- Keep empty, placeholder, forbidden-term, absolute-promise, source-reference, platform, and advisory-tone validation unchanged.
- Add a monitoring change-note that records the behavioral change and focused test coverage.

## Review Focus

- `how_to_optimize` equal to the current issue's article direction: accept, because cross-field thematic overlap is permitted.
- `how_to_optimize` equal to a previously accepted issue's text: reject, because report-wide repetition remains prohibited.
- Two article directions equal after normalization: reject, because the model must return distinct publishing directions.
- A duplicate phrase differing only by punctuation or whitespace from an accepted issue: reject.
- Empty or placeholder text after the deduplication change: reject through the existing content-quality checks.

---

### Task 1: Narrow duplicate scope and pin the behavior

**Files:**
- Modify: `backend/app/geo_monitoring/reports/report_source_optimization.py:290-326`
- Modify: `backend/tests/geo_monitoring/reports/test_report_source_optimization.py:410-434`

**Interfaces:**
- Consumes: `validate_report_source_optimization_issue(issue_json, fact_snapshot, plan_item, accepted_issues)`.
- Produces: validated issue JSON that allows cross-field same-issue repetition but rejects repetition against `accepted_issues` and duplicate article directions.

- [ ] **Step 1: Write the failing test**

```python
def test_issue_validation_allows_same_issue_cross_field_text():
    issue = _valid_issue_output()
    issue["how_to_optimize"] = issue["article_plan"][0]

    validated = validate_report_source_optimization_issue(
        issue_json=issue,
        fact_snapshot=_valid_v2_facts(),
        plan_item={"source_key": "travel.example", "priority": "P0"},
        accepted_issues=[],
    )

    assert validated["how_to_optimize"] == issue["article_plan"][0]
```

- [ ] **Step 2: Run the focused test and verify it fails under the old rule**

Run: `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_report_source_optimization.py -k "same_issue_cross_field"`

Expected: FAIL with `ReportSourceOptimizationValidationError` containing `重复`.

- [ ] **Step 3: Implement the minimal scope split**

```python
# Keep a baseline from accepted issues. Use an article-local copy for article_plan,
# and a fresh baseline copy for each non-article field.
article_seen_full = set(seen_full)
article_seen_clauses = set(seen_clauses)
for index, item in enumerate(output.article_plan):
    _check_content_field(item, f"article_plan[{index}]", seen_full=article_seen_full, seen_clauses=article_seen_clauses)
for field, value in (("problem", output.problem), ("how_to_optimize", output.how_to_optimize), ("recommendation", output.recommendation)):
    _check_content_field(value, field, seen_full=set(seen_full), seen_clauses=set(seen_clauses))
```

- [ ] **Step 4: Update existing tests to assert the new boundary**

Replace the parameterized cross-field rejection test with acceptance coverage for `problem`, `how_to_optimize`, and `recommendation` matching an article direction. Keep the accepted-issue rejection and duplicate `article_plan` tests unchanged.

- [ ] **Step 5: Run the report source-optimization test module**

Run: `backend\\.venv\\Scripts\\python.exe -m pytest -q backend\\tests\\geo_monitoring\\reports\\test_report_source_optimization.py`

Expected: PASS.

### Task 2: Record the monitoring behavior change

**Files:**
- Create: `docs/change-notes/report-source-optimization-intra-issue-deduplication.md`

**Interfaces:**
- Consumes: final validation behavior from Task 1.
- Produces: focused contract/change record for later monitoring-document integration.

- [ ] **Step 1: Add the change note**

Document that same-issue field reuse no longer fails report generation; cross-issue reuse and duplicate article directions remain rejected. Record the focused pytest command from Task 1 and state that no API field or database migration changes.

- [ ] **Step 2: Verify documentation hygiene**

Run: `git diff --check`

Expected: PASS with no whitespace errors or malformed text.

- [ ] **Step 3: Review the final diff**

Run: `git diff -- backend/app/geo_monitoring/reports/report_source_optimization.py backend/tests/geo_monitoring/reports/test_report_source_optimization.py docs/change-notes/report-source-optimization-intra-issue-deduplication.md`

Expected: only the narrowed duplicate scope, matching tests, and behavior record.
