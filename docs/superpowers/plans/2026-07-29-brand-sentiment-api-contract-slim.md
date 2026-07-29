# Brand Sentiment API Contract Slim Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Converge brand-sentiment read APIs so `trend` returns one all-platform row per day with only date/rates, and `phrases` adds `answer_ids` plus pagination, while removing `prompt_type` from both.

**Architecture:** Keep live aggregation on `BrandSentimentExtraction` / `BrandSentimentPhrase` with `resolve_history_scope` (daily-latest). Change grouping keys and response shaping only in `brand_sentiment` service + API query params. No schema/migration/extraction changes. `answers/{id}` is out of scope (already returns `page_screenshot_url`).

**Tech Stack:** FastAPI, SQLAlchemy 2.0, pytest, existing `compute_rate` / `_rate_str`, project UTF-8 PowerShell + `backend\.venv`.

**Spec:** `docs/superpowers/specs/2026-07-29-brand-sentiment-api-contract-slim-design.md`

## Global Constraints

- Do not edit `docs/API接口文档.md` or `docs/原型功能_API映射整合精简版.md` on this feature branch; record contract deltas in change-note only.
- Do not change extraction pipeline, models, migrations, or `/phrases/{normalized_phrase}/answers`.
- Keep `platform_codes` and `prompt_ids` filters on both endpoints.
- Remove `prompt_type` query params from both `trend` and `phrases` API + service signatures.
- Rates remain decimal strings via `_rate_str` / `compute_rate`; denominator 0 → `null`.
- All pytest via `backend\.venv\Scripts\python.exe -m pytest`.
- Commit only when a task’s tests are green for that deliverable; do not commit secrets or `.codegraph/` / `__pycache__`.

## File Structure

| File | Responsibility |
| --- | --- |
| `backend/app/geo_monitoring/api/brand_sentiment.py` | Query params for trend/phrases; phrases pagination wiring |
| `backend/app/geo_monitoring/services/brand_sentiment.py` | `get_brand_sentiment_trend` date-level aggregate; `list_brand_sentiment_phrases` `answer_ids` + page slice |
| `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` | Contract tests for trend/phrases + adjust assertions that still expect old trend fields |
| `docs/change-notes/brand-sentiment-api-contract-slim.md` | Feature-branch contract note |

---

### Task 1: Slim `trend` to per-day all-platform rates

**Files:**
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` (`test_trend_api_daily_latest_and_platform_split`, `test_brand_sentiment_trend_filters_to_current_target_brand`, and any assertion still reading `evaluable_answer_count` / `positive_answer_count` from trend API — currently around the LLM-failure trend check near lines 664–676)
- Modify: `backend/app/geo_monitoring/api/brand_sentiment.py` (`get_brand_sentiment_trend` handler)
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py` (`get_brand_sentiment_trend`)

**Interfaces:**
- Consumes: existing `resolve_history_scope`, `_get_active_target_brand`, `_rate_str`, extraction/phrase rows filtered by `brand_id`
- Produces: `get_brand_sentiment_trend(...) -> {"items": list[{"date","positive_rate","negative_rate"}], "data_scope": dict}` with no `prompt_type` parameter

- [ ] **Step 1: Rewrite failing trend contract tests**

Replace `test_trend_api_daily_latest_and_platform_split` assertions so one calendar day yields exactly one item (platforms merged), and item keys are only the slim fields:

```python
def test_trend_api_daily_latest_and_platform_aggregate(client, session_factory):
    day1 = datetime(2026, 7, 20, 10, 0, 0)
    day1_later = datetime(2026, 7, 20, 18, 0, 0)
    day2 = datetime(2026, 7, 21, 12, 0, 0)

    with session_factory() as db:
        first = _seed_sentiment_run(
            db,
            platforms=("qwen", "deepseek"),
            run_no="RUN-S-DAY1-A",
            completed_at=day1,
            alias_name=None,
        )
        project_id = first["project_id"]
        later = _seed_sentiment_run_reuse_project(
            db,
            project_id=project_id,
            brand_id=first["target_brand_id"],
            platforms=("qwen", "deepseek"),
            run_no="RUN-S-DAY1-B",
            completed_at=day1_later,
            prompt_text="宋城演艺口碑如何",
        )
        day2_seed = _seed_sentiment_run_reuse_project(
            db,
            project_id=project_id,
            brand_id=first["target_brand_id"],
            platforms=("qwen", "deepseek"),
            run_no="RUN-S-DAY2",
            completed_at=day2,
            prompt_text="宋城演艺值得去吗",
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="体验很好",
                normalized_phrase="体验很好",
                evidence_text="整体体验很好",
                confidence=0.9,
            )
        ]
    )
    with session_factory() as db:
        run_analysis(db, first["run_id"], llm_client=llm)
        run_analysis(db, later["run_id"], llm_client=llm)
        run_analysis(db, day2_seed["run_id"], llm_client=llm)

    response = client.get(
        "/api/geo-monitoring/brand-sentiment/trend",
        params={
            "project_id": project_id,
            "start_at": "2026-07-20T00:00:00",
            "end_at": "2026-07-21T23:59:59",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert "data_scope" in body["data"]
    items = body["data"]["items"]
    assert [item["date"] for item in items] == ["2026-07-20", "2026-07-21"]
    for item in items:
        assert set(item.keys()) == {"date", "positive_rate", "negative_rate"}
        assert item["positive_rate"] == "1.000000"
        assert item["negative_rate"] == "0.000000"
```

Update `test_brand_sentiment_trend_filters_to_current_target_brand` to assert rates instead of removed count fields:

```python
    assert len(items) == 1
    assert set(items[0].keys()) == {"date", "positive_rate", "negative_rate"}
    assert items[0]["positive_rate"] == "1.000000"
    assert items[0]["negative_rate"] == "0.000000"
```

Update the LLM-failure trend assertions (around the block that currently checks `positive_answer_count` / `evaluable_answer_count`) to:

```python
    assert items
    assert all(set(item.keys()) == {"date", "positive_rate", "negative_rate"} for item in items)
    assert all(item["positive_rate"] is None for item in items)
    assert all(item["negative_rate"] is None for item in items)
```

- [ ] **Step 2: Run tests to verify they fail**

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py::test_trend_api_daily_latest_and_platform_aggregate backend\tests\geo_monitoring\test_brand_sentiment_analysis.py::test_brand_sentiment_trend_filters_to_current_target_brand
```

Expected: FAIL (old function name if renamed, or assertions on `platform_code` / count fields / item cardinality).

If the old test name is kept temporarily, run that name instead until renamed.

- [ ] **Step 3: Remove `prompt_type` from trend API**

In `backend/app/geo_monitoring/api/brand_sentiment.py`, change the trend handler to:

```python
@router.get("/trend", summary="品牌正负向情绪占比趋势")
def get_brand_sentiment_trend(
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.get_brand_sentiment_trend(
        db,
        project_id=project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    return success(data)
```

- [ ] **Step 4: Implement date-level aggregated `get_brand_sentiment_trend`**

Replace the body of `get_brand_sentiment_trend` in `backend/app/geo_monitoring/services/brand_sentiment.py` with logic equivalent to:

```python
def get_brand_sentiment_trend(
    db: Session,
    *,
    project_id: int,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None = None,
    prompt_ids: list[int] | None = None,
) -> dict[str, Any]:
    require_active_project(db, project_id)
    scope = resolve_history_scope(
        db,
        project_id,
        start_at=start_at,
        end_at=end_at,
    )
    platforms_filter = _parse_platform_codes(platform_codes)
    prompt_id_filter = _parse_prompt_ids(prompt_ids)

    run_date_map = {run_id: day.isoformat() for run_id, day in scope.run_dates}
    run_ids = list(scope.run_ids)
    if not run_ids:
        return {"items": [], "data_scope": scope_payload(scope)}

    target_brand = _get_active_target_brand(db, project_id)
    if target_brand is None:
        return {"items": [], "data_scope": scope_payload(scope)}

    extraction_query = select(BrandSentimentExtraction).where(
        BrandSentimentExtraction.project_id == project_id,
        BrandSentimentExtraction.run_id.in_(run_ids),
        BrandSentimentExtraction.brand_id == target_brand.id,
        BrandSentimentExtraction.is_deleted.is_(False),
    )
    if platforms_filter:
        extraction_query = extraction_query.where(
            BrandSentimentExtraction.platform_code.in_(platforms_filter)
        )
    if prompt_id_filter:
        extraction_query = extraction_query.where(
            BrandSentimentExtraction.prompt_id.in_(prompt_id_filter)
        )
    extractions = list(db.execute(extraction_query).scalars().all())

    phrase_query = select(BrandSentimentPhrase).where(
        BrandSentimentPhrase.project_id == project_id,
        BrandSentimentPhrase.run_id.in_(run_ids),
        BrandSentimentPhrase.brand_id == target_brand.id,
        BrandSentimentPhrase.is_deleted.is_(False),
    )
    if platforms_filter:
        phrase_query = phrase_query.where(
            BrandSentimentPhrase.platform_code.in_(platforms_filter)
        )
    if prompt_id_filter:
        phrase_query = phrase_query.where(
            BrandSentimentPhrase.prompt_id.in_(prompt_id_filter)
        )
    phrases = list(db.execute(phrase_query).scalars().all())

    grouped: dict[str, dict[str, Any]] = {}
    for extraction in extractions:
        date_key = run_date_map.get(extraction.run_id)
        if date_key is None:
            continue
        if extraction.status == "skipped":
            continue
        bucket = grouped.setdefault(
            date_key,
            {
                "date": date_key,
                "success_answer_ids": set(),
                "positive_answer_ids": set(),
                "negative_answer_ids": set(),
            },
        )
        if extraction.status == "success":
            bucket["success_answer_ids"].add(extraction.answer_id)

    for phrase in phrases:
        date_key = run_date_map.get(phrase.run_id)
        if date_key is None:
            continue
        bucket = grouped.get(date_key)
        if bucket is None:
            continue
        if phrase.sentiment == "positive":
            bucket["positive_answer_ids"].add(phrase.answer_id)
        elif phrase.sentiment == "negative":
            bucket["negative_answer_ids"].add(phrase.answer_id)

    items: list[dict[str, Any]] = []
    for date_key in sorted(grouped.keys()):
        bucket = grouped[date_key]
        evaluable = len(bucket["success_answer_ids"])
        positive_count = len(bucket["positive_answer_ids"])
        negative_count = len(bucket["negative_answer_ids"])
        items.append(
            {
                "date": bucket["date"],
                "positive_rate": _rate_str(positive_count, evaluable),
                "negative_rate": _rate_str(negative_count, evaluable),
            }
        )

    return {"items": items, "data_scope": scope_payload(scope)}
```

Notes for the implementer:

- Delete the old platform/run grouping, platform empty-point padding, `prompt_type` filtering, and unused loads (`MonitorRun` / `AIPlatform` / timezone) from this function.
- Keep target-brand filtering (`brand_id == target_brand.id`).
- Failed-only days still appear (non-skipped extraction creates the date bucket) with `null` rates when `evaluable == 0`.

- [ ] **Step 5: Run trend-related tests to verify they pass**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "trend"
```

Expected: PASS for trend-focused tests; fix any leftover assertions on removed fields.

- [ ] **Step 6: Commit**

```powershell
git add backend/app/geo_monitoring/api/brand_sentiment.py backend/app/geo_monitoring/services/brand_sentiment.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py
git commit -m "feat(brand-sentiment): trend 按天聚合全平台正负占比"
```

---

### Task 2: Add `answer_ids` + pagination to `phrases`; drop `prompt_type`

**Files:**
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` (`test_phrases_and_answers_api`, optionally add a focused pagination case)
- Modify: `backend/app/geo_monitoring/api/brand_sentiment.py` (`list_brand_sentiment_phrases` handler)
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py` (`list_brand_sentiment_phrases`)

**Interfaces:**
- Consumes: existing phrase aggregation filters except `prompt_type`
- Produces: `list_brand_sentiment_phrases(..., page: int = 1, page_size: int = 20) -> {"items","total","page","page_size","data_scope"}` where each item includes sorted `answer_ids: list[int]`

- [ ] **Step 1: Extend phrases tests to require `answer_ids` and pagination**

Update `test_phrases_and_answers_api` phrases assertions:

```python
    phrases_resp = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={
            "project_id": seeded["project_id"],
            "sentiment": "positive",
            "keyword": "视觉",
            "page": 1,
            "page_size": 20,
        },
    )
    assert phrases_resp.status_code == 200
    payload = phrases_resp.json()["data"]
    assert payload["page"] == 1
    assert payload["page_size"] == 20
    assert payload["total"] == 1
    assert "data_scope" in payload
    phrases = payload["items"]
    assert len(phrases) == 1
    assert phrases[0]["normalized_phrase"] == "视觉冲击力强"
    assert phrases[0]["answer_count"] == 1
    assert phrases[0]["answer_ids"] == [seeded["answer_ids"][0]]
    assert phrases[0]["sentiment"] == "positive"
```

Add a new pagination test that seeds enough distinct normalized phrases (or call service with multiple phrase rows) — minimal approach using two sentiments already present and `page_size=1`:

```python
def test_phrases_api_pagination(client, session_factory):
    with session_factory() as db:
        seeded = _seed_sentiment_run(
            db,
            platforms=("qwen",),
            alias_name=None,
            completed_at=datetime(2026, 7, 26, 12, 0, 0),
        )

    llm = SentimentFakeLLM(
        default_items=[
            BrandSentimentPhraseLLMItem(
                sentiment="positive",
                raw_phrase="视觉冲击力极强",
                normalized_phrase="视觉冲击力强",
                evidence_text="这场演出的视觉冲击力极强",
                confidence=0.92,
            ),
            BrandSentimentPhraseLLMItem(
                sentiment="negative",
                raw_phrase="价格偏高",
                normalized_phrase="价格偏高",
                evidence_text="但价格偏高",
                confidence=0.88,
            ),
        ]
    )
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)

    page1 = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={"project_id": seeded["project_id"], "page": 1, "page_size": 1},
    ).json()["data"]
    page2 = client.get(
        "/api/geo-monitoring/brand-sentiment/phrases",
        params={"project_id": seeded["project_id"], "page": 2, "page_size": 1},
    ).json()["data"]

    assert page1["total"] == 2
    assert page2["total"] == 2
    assert len(page1["items"]) == 1
    assert len(page2["items"]) == 1
    assert page1["items"][0]["normalized_phrase"] != page2["items"][0]["normalized_phrase"]
    assert "answer_ids" in page1["items"][0]
```

- [ ] **Step 2: Run tests to verify they fail**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py::test_phrases_and_answers_api backend\tests\geo_monitoring\test_brand_sentiment_analysis.py::test_phrases_api_pagination
```

Expected: FAIL (`answer_ids` missing and/or `total`/`page` missing).

- [ ] **Step 3: Update phrases API handler**

```python
@router.get("/phrases", summary="品牌情绪词云数据")
def list_brand_sentiment_phrases(
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    sentiment: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.list_brand_sentiment_phrases(
        db,
        project_id=project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        sentiment=sentiment,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    return success(
        {
            "items": data["items"],
            "total": data["total"],
            "page": data["page"],
            "page_size": data["page_size"],
            "data_scope": data.get("data_scope"),
        }
    )
```

- [ ] **Step 4: Implement `answer_ids` + pagination in service**

Update `list_brand_sentiment_phrases` signature and return shape:

1. Remove `prompt_type` parameter and all `prompt_type_value` filtering / Prompt type lookups.
2. Add `page: int = 1`, `page_size: int = 20`.
3. When building each aggregated item, include:

```python
"answer_ids": sorted(bucket["answer_ids"]),
```

4. After sorting items by `(-answer_count, sentiment, normalized_phrase)`, paginate:

```python
total = len(items)
start = max(page - 1, 0) * page_size
page_items = items[start : start + page_size]
return {
    "items": page_items,
    "total": total,
    "page": page,
    "page_size": page_size,
    "data_scope": scope_payload(scope),
}
```

5. Empty `run_ids` early-return must also include pagination fields:

```python
return {
    "items": [],
    "total": 0,
    "page": page,
    "page_size": page_size,
    "data_scope": scope_payload(scope),
}
```

Keep existing `answer_count`, `raw_phrase_count`, `platform_breakdown`, `latest_seen_at`, target-brand filter, and sentiment/keyword filters.

- [ ] **Step 5: Run phrases + full brand-sentiment module tests**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
```

Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add backend/app/geo_monitoring/api/brand_sentiment.py backend/app/geo_monitoring/services/brand_sentiment.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py
git commit -m "feat(brand-sentiment): phrases 增加 answer_ids 与分页并移除 prompt_type"
```

---

### Task 3: Change-note + CodeGraph sync

**Files:**
- Create: `docs/change-notes/brand-sentiment-api-contract-slim.md`
- Sync: `.codegraph/` via CLI only (do not commit daemon/db artifacts unless repo already tracks them — typically do **not** commit `.codegraph/`)

**Interfaces:**
- Consumes: final API behavior from Tasks 1–2
- Produces: feature-branch contract note for later `test` integration into master API docs

- [ ] **Step 1: Write change-note**

Create `docs/change-notes/brand-sentiment-api-contract-slim.md`:

```markdown
# 品牌情绪读接口契约收敛

- 分支：`dev-feat/zzy-update_sentiment_logic`
- Spec：`docs/superpowers/specs/2026-07-29-brand-sentiment-api-contract-slim-design.md`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 契约变化

### `GET /api/geo-monitoring/brand-sentiment/trend`

- 删除入参 `prompt_type`
- 保留 `project_id`、`start_at`/`end_at`、`platform_codes`、`prompt_ids`
- 出参 `items[]` 按天聚合全平台，每天仅一条
- 每条字段仅：`date`、`positive_rate`、`negative_rate`（decimal 字符串；无分母 `null`）
- 保留 `data_scope`

### `GET /api/geo-monitoring/brand-sentiment/phrases`

- 删除入参 `prompt_type`
- 新增 `page`（默认 1）、`page_size`（默认 20，最大 100）
- 聚合项新增 `answer_ids: int[]`（去重排序，与 `answer_count` 一致）
- 出参增加 `total` / `page` / `page_size`，保留 `data_scope`

### `GET /api/geo-monitoring/answers/{answer_id}`

- 无改动（已返回 `page_screenshot_url`）

## 原型影响

- 品牌情绪趋势图改为单序列（不再分平台）
- 词云列表需按分页拉取；可用 `answer_ids` 跳转回答详情

## 测试

- `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`

## 生命周期 / README / 配置 / 部署

- 无影响
```

- [ ] **Step 2: Final verification**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
git diff --check
```

Expected: all tests PASS; no whitespace errors in staged docs/code.

- [ ] **Step 3: CodeGraph sync (source acceptance)**

```powershell
codegraph status
codegraph sync
codegraph status
```

If sync fails, report separately; do not revert green tests.

- [ ] **Step 4: Commit change-note**

```powershell
git add docs/change-notes/brand-sentiment-api-contract-slim.md
git commit -m "docs(brand-sentiment): 记录 trend/phrases 契约收敛 change-note"
```

---

## Self-Review Checklist

| Spec requirement | Task |
| --- | --- |
| trend drop `prompt_type` | Task 1 |
| trend one row/day all platforms | Task 1 |
| trend fields only date + rates + keep `data_scope` | Task 1 |
| keep `platform_codes` / `prompt_ids` | Task 1–2 |
| phrases drop `prompt_type` | Task 2 |
| phrases `answer_ids` + pagination | Task 2 |
| answers/{id} no change | Explicit non-goal; no task |
| change-note, no master API docs edit | Task 3 |

No TBD/placeholder steps remain. Signatures align across API → service → tests.
