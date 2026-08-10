# Sentiment Phrase Confidence Environment Configuration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Lower the default brand-sentiment phrase confidence threshold to `0.40` and make it configurable through `MIN_SENTIMENT_PHRASE_CONFIDENCE`.

**Architecture:** Add the decimal setting to the existing `Settings` model so the normal Nacos > process environment > `.env` configuration precedence applies. Read that setting at each of the two existing short-phrase persistence gates, then document the restart requirement and add red-green regression coverage.

**Tech Stack:** Python 3.11, pydantic-settings, SQLAlchemy, pytest.

## Global Constraints

- Default value is exactly `Decimal("0.40")`; allowed configuration values are within the confidence interval `0..1`.
- The same setting must govern both the evidence-filtering path and the already-filtered persistence path.
- No API, database schema, migration, or historic data changes are in scope.
- `.env.example` contains only a non-sensitive default; changing the setting requires restarting API, analysis worker, and scheduler because Settings is cached at process startup.

---

### Task 1: Add the setting and apply it to both validation gates

**Files:**

- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
- Modify: `backend/app/core/config.py:322-338`
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:61,102-144,158-239`

**Interfaces:**

- Consumes: `Settings` from `app.core.config` and cached `get_settings()`.
- Produces: `Settings.MIN_SENTIMENT_PHRASE_CONFIDENCE: Decimal`, defaulting to `Decimal("0.40")` and read by both short-phrase confidence checks.

- [ ] **Step 1: Write the failing configuration test**

```python
def test_sentiment_phrase_confidence_threshold_default_and_override(tmp_path):
    default_settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    override_settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        MIN_SENTIMENT_PHRASE_CONFIDENCE="0.45",
    )

    assert default_settings.MIN_SENTIMENT_PHRASE_CONFIDENCE == Decimal("0.40")
    assert override_settings.MIN_SENTIMENT_PHRASE_CONFIDENCE == Decimal("0.45")
```

- [ ] **Step 2: Run the configuration test and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py::test_sentiment_phrase_confidence_threshold_default_and_override
```

Expected: fail because `Settings` has no `MIN_SENTIMENT_PHRASE_CONFIDENCE` attribute.

- [ ] **Step 3: Write the failing extraction regression test**

```python
def test_extract_observation_sentiments_accepts_configured_confidence_boundary(
    session_factory, monkeypatch
):
    monkeypatch.setenv("MIN_SENTIMENT_PHRASE_CONFIDENCE", "0.40")
    get_settings.cache_clear()
    # Seed one mentioned target brand, return one brand-directed phrase with
    # confidence=0.40, run extraction, and assert one stored phrase remains.
```

The fake LLM payload must use evidence that is an exact substring of the seeded answer and contains the target brand. Assert `extracted_count == 1`, `failed_count == 0`, and that the stored phrase has confidence `Decimal("0.40")`; clear `get_settings`' cache in `finally`.

- [ ] **Step 4: Run the extraction regression test and verify RED**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py::test_extract_observation_sentiments_accepts_configured_confidence_boundary
```

Expected: fail because the current hard-coded `0.50` threshold rejects the `0.40` phrase.

- [ ] **Step 5: Implement the minimal configuration and service changes**

```python
# app/core/config.py
MIN_SENTIMENT_PHRASE_CONFIDENCE: Decimal = Field(
    default=Decimal("0.40"), ge=Decimal("0"), le=Decimal("1")
)

# app/geo_monitoring/services/brand_sentiment.py
minimum_confidence = get_settings().MIN_SENTIMENT_PHRASE_CONFIDENCE
if confidence < minimum_confidence:
    continue
```

Read `minimum_confidence` once per function invocation in both `filter_valid_sentiment_phrase_payloads` and the already-filtered branch of `persist_observation_brand_sentiment_success`; remove the hard-coded module constant so there is one source of truth.

- [ ] **Step 6: Run both new tests and verify GREEN**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py::test_sentiment_phrase_confidence_threshold_default_and_override backend\tests\geo_monitoring\test_brand_sentiment_analysis.py::test_extract_observation_sentiments_accepts_configured_confidence_boundary
```

Expected: both tests pass.

### Task 2: Document the operational configuration

**Files:**

- Modify: `.env.example:132-137`
- Modify: `README.md:481-485`

**Interfaces:**

- Consumes: `MIN_SENTIMENT_PHRASE_CONFIDENCE` from Task 1.
- Produces: an environment template and deployment reference that state the default, range, semantics, and restart requirement.

- [ ] **Step 1: Add the non-sensitive `.env.example` entry**

```env
# 品牌情感短语本地校验的最低 LLM 置信度（0..1，默认 0.40）；修改后重启 API、worker 和 scheduler。
MIN_SENTIMENT_PHRASE_CONFIDENCE=0.40
```

- [ ] **Step 2: Add the README environment-variable table entry**

```markdown
| `MIN_SENTIMENT_PHRASE_CONFIDENCE` | 品牌情感短语本地校验的最低 LLM 置信度（默认 `0.40`，范围 `0..1`）；低于该值的短语不落库。可由 Nacos / 进程环境变量 / `.env` 配置，变更后重启 API、worker 和 scheduler。 |
```

- [ ] **Step 3: Verify documentation and change scope**

Run:

```powershell
git diff --check
git diff -- .env.example README.md backend/app/core/config.py backend/app/geo_monitoring/services/brand_sentiment.py backend/tests/test_config.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py
```

Expected: no whitespace errors; diff contains only the default/configuration, two validation gates, regression tests, and operational documentation.

## Verification

- [ ] Run the focused test module:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
```

- [ ] Run `git diff --check` and inspect `git status --short` for only the planned files.
- [ ] Do not commit, push, or create a pull request unless separately requested.

## 范围补充说明（2026-08-10，代码审核后）

审核发现工作树存在计划外的大范围文档改动，经人工确认保留在本分支改动中，特此记录：

- **范围**：`docs/geo-monitor/设计文档.md`（161 insertions / 129 deletions）由「指标计算纳入口径设计」重写为「指标计算与品牌情感设计」，覆盖监测域指标纳入口径、品牌情感分析与情感短语收集逻辑。
- **意图**：本分支（`dev-fix/zzy-modify_sentiment_phrase_task_logic_and_prompt`）承载情感短语任务逻辑与提示词改动，该重写是当前代码事实的文档同步；模块七（情感短语收集与词云）与 `backend/app/geo_monitoring/services/brand_sentiment.py` 当前实现一致。
- **确认**：保留本轮改动，不拆分为独立提交；后续集成与审核按此说明评估文档影响。
- **计划外文件清单**：`backend/tests/test_config.py`、`backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`、`backend/app/core/config.py`、`backend/app/geo_monitoring/services/brand_sentiment.py`、`.env.example`、`README.md` 之外的文档改动仅限本说明记录的设计文档重写。
