# Rank Competitiveness Score Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a coverage-adjusted brand rank score that counts missing ranks as zero contribution, preserves conditional average rank, and exposes one consistent calculation across analysis snapshots, competitor analysis, dashboard trends, and reports.

**Architecture:** A new pure function returns a structured `RankCompetitivenessMetric` containing rank-value sum (exponential decay `p ** (rank - 1)`), observation count, valid-answer denominator, coverage rate, score, and the `decay_factor` used. Platform analysis serializes this structure into existing JSON and generic metric snapshots; downstream services pool its numerator and denominator instead of averaging platform scores. Existing `average_rank` remains backward compatible and is relabeled only in user-facing documentation and report copy.

**Tech Stack:** Python 3.11+, FastAPI, SQLAlchemy 2.0, Pydantic, `Decimal`, pytest, Jinja2, existing report renderers, CodeGraph.

> **Update (2026-07-20):** The per-answer contribution formula was changed from the original reciprocal-rank approach to exponential decay `u(r) = p ** (r - 1)`, with decay factor `p` provided by config `RANK_COMPETITIVENESS_DECAY_FACTOR` (default `Decimal("0.65")`, valid range `0.5 < p < 1`, precedence Nacos > process env > .env > default; requires process restart). The rank-value numerator field was renamed to `rank_value_sum` (the `_AggBrandRow` bucket field likewise), `RankCompetitivenessMetric` now also stores `decay_factor`, and `compute_rank_competitiveness(answers, brand_id, *, decay_factor)` takes `decay_factor` as a required keyword argument threaded through the analysis chain. Each snapshot saves the `decay_factor` used; data with different `p` must not be silently merged. The authoritative record is `docs/change-notes/rank-competitiveness-score.md`.

## Global Constraints

- Source design: `docs/superpowers/specs/2026-07-17-rank-competitiveness-score-design.md`.
- `rank_score = sum(p ** (rank - 1) for valid ranked answers) / valid_answer_count`, where `p` comes from `settings.RANK_COMPETITIVENESS_DECAY_FACTOR` (range `0.5 < p < 1`, default `Decimal("0.65")`, precedence Nacos > process env > .env > default; requires process restart); an unranked valid answer contributes `0`.
- `average_rank` remains the conditional average over ranked answers and keeps its current API field names.
- No valid answers means `rank_score=null`; valid answers with no ranks means `rank_score=0.000000`.
- Local runs use relative `first_position`; Molizhishu runs use `effective_rank` and never fall back to local position.
- `rank_score` and structured JSON use six decimal places; coverage rates use four decimal places.
- `geo_metric_snapshot.numerator` remains `Numeric(18,4)`; no Alembic migration is allowed for this feature.
- Raw `mention_count` does not enter the formula; it is only a display value and late tie-breaker.
- API changes are additive: keep `boards.average_rank`, add `boards.rank_competitiveness`.
- Historical snapshots without the structured metric are recomputed from retained answers as one whole scope; never mix approximate legacy rows with new rows.
- All backend commands use `backend\.venv\Scripts\python.exe` explicitly.
- Use Red-Green TDD for each behavior change.
- Do not create, switch, commit, push, or merge branches unless the user explicitly authorizes it. Each task ends with a diff checkpoint instead of an automatic commit.

---

## File Structure

### Core Metric Ownership

- `backend/app/geo_monitoring/analysis/dto.py`: owns `RankCompetitivenessMetric` and adds it to analysis outputs.
- `backend/app/geo_monitoring/analysis/brands.py`: owns the pure rank-score calculation and brand-row integration.
- `backend/app/geo_monitoring/analysis/metrics.py`: adds the target-brand metric to platform output.

### Persistence And Aggregation

- `backend/app/geo_monitoring/agents/nodes.py`: persists platform-level and brand-level `brand_rank_score` snapshots.
- `backend/app/geo_monitoring/services/competitor_analysis.py`: pools scores, recomputes legacy runs, and builds the new board.
- `backend/app/geo_monitoring/services/dashboard.py`: adds overview fields and Decimal-safe overall trends.
- `backend/app/geo_monitoring/schemas.py`: declares additive competitor and dashboard response fields.

### Reports And Documentation

- `backend/app/geo_monitoring/reports/template_builder.py`: pools score structures for report rows.
- `backend/app/geo_monitoring/reports/pdf_renderer.py`: renders the new columns in fallback PDF.
- `backend/app/geo_monitoring/templates/report/structured_report.html.j2`: renders structured HTML and Chromium PDF.
- `backend/app/geo_monitoring/templates/report/report.md.j2`: renders Markdown.
- `docs/change-notes/rank-competitiveness-score.md`: records the contract and integration impact.

### Test Ownership

- `backend/tests/geo_monitoring/analysis/test_brands.py`: pure metric semantics.
- `backend/tests/geo_monitoring/analysis/test_metrics.py`: platform output integration.
- `backend/tests/geo_monitoring/agents/test_graph.py`: snapshot persistence and idempotency.
- `backend/tests/geo_monitoring/test_competitor_analysis_api.py`: cross-platform pooling, ordering, compatibility, and legacy fallback.
- `backend/tests/geo_monitoring/test_dashboard_api.py`: overview and trend behavior.
- `backend/tests/geo_monitoring/reports/test_report_rank_labels.py`: report labels and values.
- `backend/tests/geo_monitoring/reports/test_report_tables.py`: structured HTML/PDF table coverage.

---

### Task 1: Add The Pure Rank Competitiveness Metric

**Files:**
- Modify: `backend/app/geo_monitoring/analysis/dto.py:47-133`
- Modify: `backend/app/geo_monitoring/analysis/brands.py:1-278`
- Test: `backend/tests/geo_monitoring/analysis/test_brands.py`

**Interfaces:**
- Consumes: `filter_valid_answers(answers)`, `resolve_brand_rank(answer, brand_id)`, `_SCORE_QUANT`, `compute_rate(int, int)`, and `decay_factor: Decimal` from `settings.RANK_COMPETITIVENESS_DECAY_FACTOR` (threaded through `compute_brand_metrics_rows`).
- Produces: `RankCompetitivenessMetric`, `compute_rank_competitiveness(answers, brand_id, *, decay_factor)`, and `BrandMetricsRow.rank_competitiveness`.

- [ ] **Step 1: Add failing pure-function tests**

Add the import and the following tests to `backend/tests/geo_monitoring/analysis/test_brands.py`:

```python
from app.geo_monitoring.analysis.brands import compute_rank_competitiveness


def test_rank_competitiveness_penalizes_missing_ranks():
    sparse = [
        make_answer(
            answer_id=1,
            brand_mentions=(mention(TARGET_BRAND_ID, first_position=0),),
        ),
        *(make_answer(answer_id=index, brand_mentions=()) for index in range(2, 11)),
    ]
    broad = [
        *(
            make_answer(
                answer_id=index,
                brand_mentions=(
                    mention(COMPETITOR_A_ID, first_position=0),
                    mention(TARGET_BRAND_ID, first_position=10),
                ),
            )
            for index in range(11, 20)
        ),
        make_answer(answer_id=20, brand_mentions=()),
    ]

    sparse_metric = compute_rank_competitiveness(
        sparse, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )
    broad_metric = compute_rank_competitiveness(
        broad, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert sparse_metric.rank_value_sum == Decimal("1.000000")
    assert sparse_metric.observation_count == 1
    assert sparse_metric.denominator == 10
    assert sparse_metric.coverage_rate == Decimal("0.1000")
    assert sparse_metric.score == Decimal("0.100000")
    assert broad_metric.rank_value_sum == Decimal("5.850000")
    assert broad_metric.observation_count == 9
    assert broad_metric.denominator == 10
    assert broad_metric.coverage_rate == Decimal("0.9000")
    assert broad_metric.score == Decimal("0.585000")


def test_rank_competitiveness_distinguishes_zero_from_no_denominator():
    no_ranks = [make_answer(answer_id=1, brand_mentions=())]
    no_valid_answers = [
        make_answer(answer_id=2, task_status="failed", brand_mentions=())
    ]

    zero = compute_rank_competitiveness(
        no_ranks, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )
    missing = compute_rank_competitiveness(
        no_valid_answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert zero.score == Decimal("0.000000")
    assert zero.coverage_rate == Decimal("0.0000")
    assert zero.denominator == 1
    assert missing.score is None
    assert missing.coverage_rate is None
    assert missing.denominator == 0


def test_rank_competitiveness_uses_molizhishu_effective_rank_without_local_fallback():
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=2),
            ),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=None,
                ),
            ),
        ),
    ]

    metric = compute_rank_competitiveness(
        answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert metric.rank_value_sum == Decimal("0.650000")
    assert metric.observation_count == 1
    assert metric.denominator == 2
    assert metric.coverage_rate == Decimal("0.5000")
    assert metric.score == Decimal("0.325000")
```

- [ ] **Step 2: Run the tests and confirm the Red state**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_brands.py -k "rank_competitiveness"
```

Expected: collection fails because `compute_rank_competitiveness` does not exist.

- [ ] **Step 3: Add the DTO and minimal pure function**

Add to `backend/app/geo_monitoring/analysis/dto.py` before `BrandMetricsRow`:

```python
@dataclass(frozen=True)
class RankCompetitivenessMetric:
    rank_value_sum: Decimal
    observation_count: int
    denominator: int
    coverage_rate: Decimal | None
    score: Decimal | None
    decay_factor: Decimal
```

Add `rank_competitiveness: RankCompetitivenessMetric` after `average_mention_rank` in `BrandMetricsRow`.

Add to `backend/app/geo_monitoring/analysis/brands.py` and include `RankCompetitivenessMetric` in the DTO import:

```python
def compute_rank_competitiveness(
    answers: list[AnswerInput],
    brand_id: int,
    *,
    decay_factor: Decimal,
) -> RankCompetitivenessMetric:
    valid_answers = filter_valid_answers(answers)
    rank_value_sum = Decimal("0")
    observation_count = 0

    for answer in valid_answers:
        rank = _rank_in_answer(answer, brand_id)
        if rank is None or rank <= 0:
            continue
        rank_value_sum += decay_factor ** (rank - 1)
        observation_count += 1

    denominator = len(valid_answers)
    quantized_sum = rank_value_sum.quantize(
        _SCORE_QUANT,
        rounding=ROUND_HALF_UP,
    )
    coverage_rate = compute_rate(observation_count, denominator)
    score = None
    if denominator > 0:
        score = (rank_value_sum / Decimal(denominator)).quantize(
            _SCORE_QUANT,
            rounding=ROUND_HALF_UP,
        )

    return RankCompetitivenessMetric(
        rank_value_sum=quantized_sum,
        observation_count=observation_count,
        denominator=denominator,
        coverage_rate=coverage_rate,
        score=score,
        decay_factor=decay_factor,
    )
```

In `compute_brand_metrics_rows`, calculate the metric beside `average_rank` and pass it into `BrandMetricsRow`. The helper now accepts `decay_factor: Decimal` (required keyword) and forwards it to `compute_rank_competitiveness`:

```python
average_rank = compute_average_mention_rank(answers, brand.brand_id)
rank_competitiveness = compute_rank_competitiveness(
    answers, brand.brand_id, decay_factor=decay_factor
)

# inside BrandMetricsRow(...)
average_mention_rank=average_rank,
rank_competitiveness=rank_competitiveness,
```

- [ ] **Step 4: Run the focused and existing brand tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_brands.py
```

Expected: all tests pass; existing average-rank assertions remain unchanged.

- [ ] **Step 5: Inspect the task diff**

Run:

```powershell
git diff --check
git diff -- backend/app/geo_monitoring/analysis/dto.py backend/app/geo_monitoring/analysis/brands.py backend/tests/geo_monitoring/analysis/test_brands.py
```

Expected: only DTO, pure metric, row integration, and focused tests are present. If commits are later authorized, suggested message: `feat(geo): add rank competitiveness metric`.

---

### Task 2: Propagate The Metric Through Platform Analysis And Snapshots

**Files:**
- Modify: `backend/app/geo_monitoring/analysis/dto.py:112-133`
- Modify: `backend/app/geo_monitoring/analysis/metrics.py:236-397`
- Modify: `backend/app/geo_monitoring/agents/nodes.py:1120-1285`
- Test: `backend/tests/geo_monitoring/analysis/test_metrics.py`
- Verify: `backend/tests/geo_monitoring/agents/test_graph.py`

**Interfaces:**
- Consumes: `compute_rank_competitiveness`, `RankCompetitivenessMetric`, `PlatformMetricsOutput.brand_metrics`.
- Produces: `PlatformMetricsOutput.rank_competitiveness`, `summary_json.metrics.rank_competitiveness`, and `MetricSnapshot(metric_code="brand_rank_score")` at platform and brand dimensions.

- [ ] **Step 1: Add failing platform-output and snapshot tests**

Add a focused test in `backend/tests/geo_monitoring/analysis/test_metrics.py` with this exact two-answer setup:

```python
answers = [
    make_answer(
        answer_id=1,
        platform_code="qwen",
        brand_mentions=(mention(TARGET_BRAND_ID, first_position=0),),
    ),
    make_answer(
        answer_id=2,
        platform_code="qwen",
        brand_mentions=(),
    ),
]
metrics = compute_platform_metrics(
    answers,
    platform_code="qwen",
    target_brand_id=TARGET_BRAND_ID,
    target_brand_name="Target",
    brands=(
        BrandProfile(TARGET_BRAND_ID, "Target", "target"),
        BrandProfile(COMPETITOR_A_ID, "CompA", "competitor"),
    ),
    decay_factor=Decimal("0.65"),
)

assert metrics.rank_competitiveness.score == Decimal("0.250000")
assert metrics.rank_competitiveness.observation_count == 1
assert metrics.rank_competitiveness.denominator == 2
target_row = next(
    row for row in metrics.brand_metrics if row.brand_id == TARGET_BRAND_ID
)
assert target_row.rank_competitiveness == metrics.rank_competitiveness
```

Extend `test_analyze_persists_extended_metric_snapshots` in `backend/tests/geo_monitoring/test_dashboard_api.py` with these assertions after its existing `snapshots` query:

```python
rank_rows = [
    row
    for row in snapshots
    if row.metric_code == "brand_rank_score"
]
assert rank_rows
platform_row = next(row for row in rank_rows if row.brand_id is None)
assert platform_row.denominator is not None
assert platform_row.denominator > 0
assert platform_row.metric_value is not None
assert platform_row.metric_json["observation_count"] >= 0
assert platform_row.metric_json["score"] == str(platform_row.metric_value)
assert any(
    row.brand_id == analyzed_run["target_brand_id"]
    for row in rank_rows
)
```

- [ ] **Step 2: Run both focused tests and confirm the Red state**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py -k "persists_extended_metric_snapshots"
```

Expected: failures show the missing `PlatformMetricsOutput.rank_competitiveness` and missing `brand_rank_score` snapshots.

- [ ] **Step 3: Add target-brand platform propagation**

Add `rank_competitiveness: RankCompetitivenessMetric` after `average_mention_rank` in `PlatformMetricsOutput`.

Update `compute_target_extended_metrics` to accept `decay_factor: Decimal` as a required keyword argument and forward it to `compute_rank_competitiveness`. Update `compute_platform_metrics` to accept the same `decay_factor` keyword and thread it into both `compute_brand_metrics_rows` and `compute_target_extended_metrics`:

```python
from app.geo_monitoring.analysis.brands import (
    compute_average_mention_rank,
    compute_brand_mention_count,
    compute_rank_competitiveness,
    compute_sentiment_rates,
    compute_share_of_voice,
)

return {
    "average_mention_rank": compute_average_mention_rank(answers, target_brand_id),
    "rank_competitiveness": compute_rank_competitiveness(
        answers, target_brand_id, decay_factor=decay_factor
    ),
    "share_of_voice": sov_by_brand.get(target_brand_id),
    "brand_mention_total_count": compute_brand_mention_count(
        answers,
        target_brand_id,
    ),
    "brand_top10_mention_rate": compute_brand_rank_rate(
        answers,
        target_brand_id=target_brand_id,
        max_rank=10,
    ),
    "positive_rate": sentiment_rates["positive_rate"],
    "neutral_rate": sentiment_rates["neutral_rate"],
    "negative_rate": sentiment_rates["negative_rate"],
}
```

Pass the value from `extended` into `PlatformMetricsOutput`:

```python
average_mention_rank=extended["average_mention_rank"],
rank_competitiveness=extended["rank_competitiveness"],
share_of_voice=extended["share_of_voice"],
```

- [ ] **Step 4: Persist platform and brand snapshots**

Add a small local helper inside `_upsert_metric_snapshots` to keep both dimensions identical:

```python
def save_rank_score(
    metric: RankCompetitivenessMetric,
    *,
    brand_id: int | None,
) -> None:
    payload = {
        "project_id": project_id,
        "run_id": run_id,
        "platform_code": metrics.platform_code,
        "prompt_id": None,
        "brand_id": brand_id,
        "metric_code": "brand_rank_score",
        "numerator": metric.rank_value_sum,
        "denominator": Decimal(metric.denominator),
        "metric_value": metric.score,
        "metric_json": serialize_state({"metric": metric})["metric"],
        "prompt_set_version": prompt_set_version,
        "is_comparable": True,
        "completeness_rate": _decimal(metrics.brand_visibility.rate),
    }
    _save_metric_snapshot(
        db,
        project_id=project_id,
        run_id=run_id,
        platform_code=metrics.platform_code,
        prompt_id=None,
        metric_code="brand_rank_score",
        payload=payload,
        brand_id=brand_id,
    )


save_rank_score(metrics.rank_competitiveness, brand_id=None)
for row in metrics.brand_metrics:
    save_rank_score(row.rank_competitiveness, brand_id=row.brand_id)
```

Import `RankCompetitivenessMetric` in `nodes.py`. Keep the existing scalar and rate snapshot loops unchanged; do not add `brand_rank_score` to either generic loop because its Decimal numerator and structured JSON require the dedicated path. The `numerator` is `metric.rank_value_sum` (the decay-weighted sum), and because `serialize_state` reflects the full dataclass, `metric_json` now includes the persisted `decay_factor` alongside `rank_value_sum`, `observation_count`, `denominator`, `coverage_rate`, and `score`. Callers in `nodes.py` read `settings.RANK_COMPETITIVENESS_DECAY_FACTOR` and thread it into `compute_platform_metrics` so each `PlatformAnalysis.summary_json` records the decay factor used.

- [ ] **Step 5: Run integration tests and inspect persisted precision**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py -k "snapshot or deterministic"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py -k "persists_extended_metric_snapshots"
```

Expected: all selected tests pass. Confirm `metric_value` has six decimal places, `numerator` is safely persisted by `Numeric(18,4)`, and reruns do not create duplicate dimensions.

- [ ] **Step 6: Inspect the task diff**

Run `git diff --check` and inspect only the five task files. Suggested authorized commit message: `feat(geo): persist brand rank score snapshots`.

---

### Task 3: Add Cross-Platform Competitor Aggregation And API Fields

**Files:**
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py:31-616`
- Modify: `backend/app/geo_monitoring/schemas.py:1503-1538`
- Test: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`

**Interfaces:**
- Consumes: `brand_metrics[].rank_competitiveness`, `compute_brand_metrics_rows`, `_load_answers`, and existing rank-source selection.
- Produces: row fields `rank_score`, `rank_observation_count`, `rank_coverage_rate`; KPI fields with the same names; and `boards.rank_competitiveness`.

- [ ] **Step 1: Extend the test seed helper and add failing API tests**

Extend `_brand_metric`:

```python
def _brand_metric(
    brand_id: int,
    name: str,
    *,
    category: str,
    rank: str | None,
    mention_count: int = 1,
    conversation_count: int = 1,
    mention_denominator: int = 1,
    rank_sum: str | None = None,
    rank_observation_count: int = 0,
    rank_denominator: int = 1,
    decay_factor: str = "0.65",
) -> dict[str, Any]:
    rank_score = None
    rank_coverage_rate = None
    if rank_sum is not None and rank_denominator > 0:
        rank_score = str(
            (Decimal(rank_sum) / Decimal(rank_denominator)).quantize(
                Decimal("0.000001")
            )
        )
        rank_coverage_rate = str(
            (
                Decimal(rank_observation_count) / Decimal(rank_denominator)
            ).quantize(Decimal("0.0001"))
        )
    return {
        "brand_id": brand_id,
        "brand_name": name,
        "brand_category": category,
        "mention_count": mention_count,
        "mention_conversation_count": conversation_count,
        "mention_rate": {
            "numerator": conversation_count,
            "denominator": mention_denominator,
            "rate": str(
                (Decimal(conversation_count) / Decimal(mention_denominator)).quantize(
                    Decimal("0.0001")
                )
            ),
        },
        "average_mention_rank": rank,
        "rank_competitiveness": {
            "rank_value_sum": rank_sum,
            "observation_count": rank_observation_count,
            "denominator": rank_denominator,
            "coverage_rate": rank_coverage_rate,
            "score": rank_score,
            "decay_factor": decay_factor,
        }
        if rank_sum is not None
        else None,
    }
```

Replace `_seed_board_run`'s existing `brand_metrics` list and `PlatformAnalysis` construction with the following block so each brand spec reaches the helper and the seeded analysis uses the true valid-answer denominator:

```python
valid_answer_count = max(
    (
        int(
            spec.get(
                "mention_denominator",
                spec.get("rank_denominator", 1),
            )
            or 1
        )
        for spec in brands
    ),
    default=1,
)
brand_metrics = [
    _brand_metric(
        brand_ids[spec["name"]],
        spec["name"],
        category=spec["type"],
        rank=spec.get("rank"),
        mention_count=int(spec.get("mention_count", 1)),
        conversation_count=int(spec.get("conversation_count", 1)),
        mention_denominator=int(spec.get("mention_denominator", valid_answer_count)),
        rank_sum=spec.get("rank_sum"),
        rank_observation_count=int(spec.get("rank_observation_count", 0)),
        rank_denominator=int(spec.get("rank_denominator", valid_answer_count)),
    )
    for spec in brands
]

run.valid_answer_count = valid_answer_count
db.add(
    PlatformAnalysis(
        run_id=run.id,
        platform_code=platform_code,
        valid_answer_count=valid_answer_count,
        summary_json={"metrics": {"brand_metrics": brand_metrics}},
    )
)
```

Add an API test with 10 valid answers worth of snapshots:

```python
def test_competitor_analysis_rank_competitiveness_prefers_broad_second_place(
    client,
    session_factory,
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": "1.0",
                "mention_count": 1,
                "conversation_count": 1,
                "rank_sum": "1.000000",
                "rank_observation_count": 1,
                "rank_denominator": 10,
                "mention_denominator": 10,
            },
            {
                "name": "竞品A",
                "type": "competitor",
                "rank": "2.0",
                "mention_count": 9,
                "conversation_count": 9,
                "rank_sum": "5.850000",
                "rank_observation_count": 9,
                "rank_denominator": 10,
                "mention_denominator": 10,
            },
        ],
    )

    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    ).json()["data"]

    board = data["boards"]["rank_competitiveness"]
    assert [(row["brand_name"], row["rank_score"]) for row in board] == [
        ("竞品A", "0.585000"),
        ("目标品牌", "0.100000"),
    ]
    assert board[0]["rank_observation_count"] == 9
    assert board[0]["rank_coverage_rate"] == "0.9000"
    assert data["kpis"]["average_rank"] == "1.0"
    assert data["kpis"]["rank_score"] == "0.100000"
```

Add these concrete compatibility cases in the same test file:

```python
def test_competitor_analysis_rank_score_zero_sorts_before_unavailable(
    client,
    session_factory,
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": None,
                "mention_count": 0,
                "conversation_count": 0,
                "rank_sum": "0.000000",
                "rank_observation_count": 0,
                "rank_denominator": 10,
                "mention_denominator": 10,
            },
            {
                "name": "竞品A",
                "type": "competitor",
                "rank": None,
                "mention_count": 1,
                "conversation_count": 1,
                "rank_sum": None,
                "rank_observation_count": 0,
                "rank_denominator": 0,
                "mention_denominator": 10,
            },
        ],
    )

    board = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    ).json()["data"]["boards"]["rank_competitiveness"]

    assert [(row["brand_name"], row["rank_score"]) for row in board] == [
        ("目标品牌", "0.000000"),
        ("竞品A", None),
    ]


def test_competitor_analysis_rank_score_pools_platform_numerators(
    client,
    session_factory,
):
    seeded = _seed_board_run(
        session_factory,
        brands=[
            {
                "name": "目标品牌",
                "type": "target",
                "rank": "1.0",
                "mention_count": 1,
                "conversation_count": 1,
                "rank_sum": "1.000000",
                "rank_observation_count": 1,
                "rank_denominator": 10,
                "mention_denominator": 10,
            }
        ],
        platform_code="qwen",
    )
    target_id = seeded["brand_ids"]["目标品牌"]
    with session_factory() as db:
        db.add(
            PlatformAnalysis(
                run_id=seeded["run_id"],
                platform_code="deepseek",
                valid_answer_count=10,
                summary_json={
                    "metrics": {
                        "brand_metrics": [
                            _brand_metric(
                                target_id,
                                "目标品牌",
                                category="target",
                                rank="2.0",
                                mention_count=9,
                                conversation_count=9,
                                mention_denominator=10,
                                rank_sum="5.850000",
                                rank_observation_count=9,
                                rank_denominator=10,
                            )
                        ]
                    }
                },
            )
        )
        db.commit()

    data = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/competitor-analysis"
    ).json()["data"]

    target = next(
        row
        for row in data["boards"]["rank_competitiveness"]
        if row["is_target"]
    )
    assert target["rank_score"] == "0.342500"
    assert target["rank_observation_count"] == 10
    assert target["rank_coverage_rate"] == "0.5000"
```

Extend the existing Molizhishu legacy fixture test with exact fallback assertions:

```python
assert board[0]["rank_score"] == "1.000000"
assert board[1]["rank_score"] == "0.650000"
assert board[0]["rank_coverage_rate"] == "1.0000"
assert "未知品牌" not in {row["brand_name"] for row in board}
```

For the existing time-filter API test, seed two platforms under the same run (e.g. `qwen` with one rank-1 answer and `deepseek` with one rank-2 answer) inside the selected time window so the scope pools both answers. Assert `rank_score == "0.825000"` (numerator `1.0 + 0.65 = 1.65`, denominator `2`), `rank_observation_count == 2`, and `rank_coverage_rate == "1.0000"` for the selected two-answer scope. For the existing platform-filter API test, keep the single-platform assertion shape but adjust expected values to match the seeded rank and the new `p ** (rank - 1)` contribution. Extend the existing v0/v1 compatibility test with:

```python
assert v0["boards"]["rank_competitiveness"] == v1["boards"][
    "rank_competitiveness"
]
assert v0["kpis"]["rank_score"] == v1["kpis"]["rank_score"]
```

- [ ] **Step 2: Run the new API tests and confirm the Red state**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py -k "rank_competitiveness"
```

Expected: failures show missing fields and missing `boards.rank_competitiveness`.

- [ ] **Step 3: Extend the aggregation bucket and merge paths**

Add fields to `_AggBrandRow`:

```python
rank_value_sum: Decimal = Decimal("0")
rank_observation_count: int = 0
rank_denominator: int = 0
rank_metric_available: bool = False
rank_decay_factor: Decimal | None = None
```

Add a helper and call it from `_merge_brand_metric_row`. The helper reads `rank_value_sum` and guards `decay_factor` consistency so snapshots produced under different decay factors are not silently pooled together:

```python
def _merge_rank_competitiveness(
    bucket: _AggBrandRow,
    metric: dict[str, Any] | None,
) -> None:
    if not isinstance(metric, dict):
        return
    denominator = int(metric.get("denominator") or 0)
    rank_value_sum_raw = metric.get("rank_value_sum")
    decay_factor_raw = metric.get("decay_factor")
    if denominator < 0 or rank_value_sum_raw in (None, ""):
        return
    try:
        decay_factor = (
            Decimal(str(decay_factor_raw))
            if decay_factor_raw not in (None, "")
            else None
        )
    except (InvalidOperation, ValueError):
        decay_factor = None
    if (
        bucket.rank_decay_factor is not None
        and decay_factor is not None
        and bucket.rank_decay_factor != decay_factor
    ):
        return
    bucket.rank_value_sum += Decimal(str(rank_value_sum_raw))
    bucket.rank_observation_count += int(metric.get("observation_count") or 0)
    bucket.rank_denominator += denominator
    if bucket.rank_decay_factor is None and decay_factor is not None:
        bucket.rank_decay_factor = decay_factor
    bucket.rank_metric_available = True


def _merge_brand_metric_row(bucket: _AggBrandRow, row: dict[str, Any]) -> None:
    bucket.brand_name = row.get("brand_name") or bucket.brand_name
    bucket.mention_count += int(row.get("mention_count") or 0)
    mention_rate = row.get("mention_rate") or {}
    bucket.mention_numerator += int(mention_rate.get("numerator") or 0)
    bucket.mention_denominator += int(mention_rate.get("denominator") or 0)
    average_rank = row.get("average_mention_rank")
    conversation_count = int(row.get("mention_conversation_count") or 0)
    if average_rank is not None and conversation_count > 0:
        rank_value = Decimal(str(average_rank))
        bucket.rank_weighted_sum += rank_value * conversation_count
        bucket.rank_weight += conversation_count
    _merge_rank_competitiveness(bucket, row.get("rank_competitiveness"))
```

Copy and merge all five new fields (including `rank_decay_factor`) in `_copy_agg_row` and `_merge_agg_rows`. In `_aggregate_from_answers`, copy `row.rank_competitiveness` into the bucket (including its `decay_factor`) and set `rank_metric_available=True` even when the denominator is zero.

- [ ] **Step 4: Add historical-snapshot fallback without mixed aggregation**

Add:

```python
def _analysis_rows_have_rank_competitiveness(
    analysis_rows: list[PlatformAnalysis],
    *,
    allowed_brand_ids: frozenset[int],
) -> bool:
    if not analysis_rows:
        return False
    for analysis_row in analysis_rows:
        metrics = ((analysis_row.summary_json or {}).get("metrics") or {})
        brand_rows = [
            row
            for row in metrics.get("brand_metrics") or []
            if int(row.get("brand_id") or 0) in allowed_brand_ids
        ]
        if not brand_rows:
            return False
        if any(not isinstance(row.get("rank_competitiveness"), dict) for row in brand_rows):
            return False
    return True
```

Replace the recompute decision in `get_competitor_analysis` with:

```python
use_time_filter = start_at is not None or end_at is not None
has_new_snapshot_metric = _analysis_rows_have_rank_competitiveness(
    analysis_rows,
    allowed_brand_ids=allowed_brand_ids,
)
must_recompute_answers = use_time_filter or not has_new_snapshot_metric

if must_recompute_answers:
    filtered_answers = _load_answers(
        db,
        run_id=run.id,
        platform_codes=platform_codes,
        start_at=start_at,
        end_at=end_at,
    )
    if filtered_answers:
        buckets = _aggregate_from_answers(
            filtered_answers,
            brands=scoped_brands,
            collection_source=run.collection_source,
        )
    elif not use_time_filter:
        buckets = _aggregate_platform_analyses(
            analysis_rows,
            target_brand=target_brand,
            allowed_brand_ids=allowed_brand_ids,
        )
else:
    buckets = _aggregate_platform_analyses(
        analysis_rows,
        target_brand=target_brand,
        allowed_brand_ids=allowed_brand_ids,
    )
```

For a time-filtered scope with no answers, retain the current empty-payload behavior. For a legacy unfiltered run with no retained answers, use legacy buckets and emit null score fields.

- [ ] **Step 5: Serialize fields and build the new board**

In `_board_payload`:

```python
rank_score = None
rank_coverage_rate = None
if bucket.rank_metric_available and bucket.rank_denominator > 0:
    rank_score = _decimal_str(
        bucket.rank_value_sum / Decimal(bucket.rank_denominator),
        quant=Decimal("0.000001"),
    )
    rank_coverage_rate = _decimal_str(
        Decimal(bucket.rank_observation_count) / Decimal(bucket.rank_denominator),
        quant=_RATE_QUANT,
    )

return {
    "brand_id": bucket.brand_id,
    "brand_name": bucket.brand_name,
    "mention_rate": _rate_str(
        bucket.mention_numerator,
        bucket.mention_denominator,
    ),
    "mention_count": bucket.mention_count,
    "average_rank": average_rank,
    "share_of_voice": _decimal_str(bucket.share_of_voice),
    "is_target": bucket.brand_id == target_brand_id,
    "rank_score": rank_score,
    "rank_observation_count": bucket.rank_observation_count,
    "rank_coverage_rate": rank_coverage_rate,
}
```

In `_build_boards`:

```python
rank_competitiveness_board = sorted(
    rows,
    key=lambda item: (
        item["rank_score"] is None,
        -(Decimal(item["rank_score"] or "0")),
        -(Decimal(item["rank_coverage_rate"] or "0")),
        -(Decimal(item["mention_rate"] or "0")),
        -item["rank_observation_count"],
        -item["mention_count"],
        item["average_rank"] is None,
        Decimal(item["average_rank"] or "0"),
        item["brand_id"],
    ),
)

return {
    "mention_rate": mention_rate_board,
    "average_rank": average_rank_board,
    "rank_competitiveness": rank_competitiveness_board,
    "mention_count": mention_count_board,
}
```

Add the three target fields to normal and empty KPI payloads. Add `rank_competitiveness: []` to empty boards.

- [ ] **Step 6: Extend Pydantic schemas**

Add optional fields to `CompetitorAnalysisKpiRead` and `CompetitorAnalysisBoardRowRead`:

```python
rank_score: str | None = None
rank_observation_count: int = 0
rank_coverage_rate: str | None = None
```

Add to `CompetitorAnalysisBoardsRead`:

```python
rank_competitiveness: list[CompetitorAnalysisBoardRowRead] = Field(
    default_factory=list
)
```

- [ ] **Step 7: Run the full competitor API suite and inspect the diff**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
git diff --check
```

Expected: all existing average-rank tests and all new rank-score tests pass. Suggested authorized commit message: `feat(geo): add rank competitiveness board`.

---

### Task 4: Add Dashboard Overview And Decimal-Safe Trends

**Files:**
- Modify: `backend/app/geo_monitoring/services/dashboard.py:1-1300`
- Modify: `backend/app/geo_monitoring/schemas.py:1541-1563`
- Test: `backend/tests/geo_monitoring/test_dashboard_api.py`

**Interfaces:**
- Consumes: competitor KPI fields, `compute_rank_competitiveness`, and `MetricSnapshot(metric_code="brand_rank_score")`.
- Produces: overview KPI fields, preview board, filtered-answer rank score, and `brand_rank_score` trend aggregation.

- [ ] **Step 1: Add failing overview and trend tests**

Extend `test_dashboard_overview_extended_kpis_match_competitor_analysis_multi_platform`:

```python
assert overview["kpis"]["rank_score"] == competitor["kpis"]["rank_score"]
assert overview["kpis"]["rank_observation_count"] == competitor["kpis"][
    "rank_observation_count"
]
assert overview["kpis"]["rank_coverage_rate"] == competitor["kpis"][
    "rank_coverage_rate"
]
assert overview["competitor_preview"]["boards"]["rank_competitiveness"] == competitor[
    "boards"
]["rank_competitiveness"]
```

Add an overall trend test using `_add_trend_snapshot`:

```python
def test_project_trends_overall_aggregates_decimal_rank_score(
    client,
    session_factory,
):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        project_id = seeded["project_id"]
        run_id = seeded["run_id"]
        brand_id = seeded["target_brand_id"]
        for platform_code, numerator, metric_value in (
            ("qwen", Decimal("1.0000"), Decimal("0.100000")),
            ("deepseek", Decimal("5.8500"), Decimal("0.585000")),
        ):
            _add_trend_snapshot(
                db,
                project_id=project_id,
                run_id=run_id,
                metric_code="brand_rank_score",
                platform_code=platform_code,
                brand_id=brand_id,
                numerator=numerator,
                denominator=Decimal("10"),
                metric_value=metric_value,
            )
        db.commit()

    item = client.get(
        f"/api/geo-monitoring/projects/{project_id}/trends",
        params={
            "metric_code": "brand_rank_score",
            "brand_id": brand_id,
            "platform_scope": "overall",
        },
    ).json()["data"]["items"][0]

    assert item["numerator"] == "6.8500"
    assert item["denominator"] == "20.0000"
    assert item["metric_value"] == "0.342500"
```

- [ ] **Step 2: Run focused dashboard tests and confirm the Red state**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py -k "rank_score or rank_competitiveness"
```

Expected: overview fields are missing and overall trends either truncate the Decimal numerator or return the wrong precision.

- [ ] **Step 3: Add overview fields and time-filter computation**

Import `compute_rank_competitiveness`. In `_summary_from_filtered_answers`, pass the configured decay factor down so the filtered-scope score matches persisted snapshots:

```python
rank_metric = compute_rank_competitiveness(
    answer_inputs,
    target_brand_id,
    decay_factor=settings.RANK_COMPETITIVENESS_DECAY_FACTOR,
)

return {
    "scope": "all",
    "valid_answer_count": visibility.denominator,
    "brand_mention_count": visibility.numerator,
    "brand_mention_rate": _decimal_str(visibility.rate),
    "brand_top1_mention_count": top1.numerator,
    "brand_top1_mention_rate": _decimal_str(top1.rate),
    "brand_top3_mention_count": top3.numerator,
    "brand_top3_mention_rate": _decimal_str(top3.rate),
    "brand_top10_mention_count": top10.numerator,
    "brand_top10_mention_rate": _decimal_str(top10.rate),
    "average_rank": _decimal_str(average_rank, quant=Decimal("0.1"))
    if average_rank is not None
    else None,
    "share_of_voice": _decimal_str(sov, quant=Decimal("0.0001")),
    "brand_mention_total_count": compute_brand_mention_count(
        answer_inputs,
        target_brand_id,
    ),
    "positive_rate": _decimal_str(sentiment_rates["positive_rate"].rate),
    "neutral_rate": _decimal_str(sentiment_rates["neutral_rate"].rate),
    "negative_rate": _decimal_str(sentiment_rates["negative_rate"].rate),
    "rank_score": _decimal_str(rank_metric.score, quant=Decimal("0.000001")),
    "rank_observation_count": rank_metric.observation_count,
    "rank_coverage_rate": _decimal_str(
        rank_metric.coverage_rate,
        quant=Decimal("0.0001"),
    ),
}
```

Add the same three keys to `_empty_kpis_payload`, `_extract_extended_kpis_from_competitor_data`, and `_summary_to_kpis_payload`. Use explicit `is not None` selection for `rank_score` so the valid string value `"0.000000"` is never replaced by a fallback.

Extend `_competitor_preview_payload`:

```python
"rank_competitiveness": list(boards.get("rank_competitiveness") or [])[:5],
```

Keep existing preview arrays unchanged; apply the same existing preview limit policy to the new board.

- [ ] **Step 4: Make overall trend division Decimal-safe**

Import `ROUND_HALF_UP` and add:

```python
_OVERALL_DECIMAL_RATIO_METRICS = frozenset({"brand_rank_score"})
```

Replace the metric-value branch in `_build_overall_trend_page`:

```python
if is_count_metric:
    metric_value: Decimal | None = numerator
elif denominator > 0 and metric_code in _OVERALL_DECIMAL_RATIO_METRICS:
    metric_value = (numerator / denominator).quantize(
        Decimal("0.000001"),
        rounding=ROUND_HALF_UP,
    )
elif denominator > 0:
    metric_value = compute_rate(int(numerator), int(denominator))
else:
    metric_value = None
```

This special branch is required because the existing rate branch converts the rank-value numerator to `int`, which would silently discard fractional rank contributions. Additionally, `_aggregate_metric_snapshots` must reject mixed-`decay_factor` `brand_rank_score` snapshots for the same brand: when the assembled rows carry inconsistent `decay_factor` values, return business error `40064` instead of producing a silently merged trend point. Each overall trend item carries the shared `decay_factor` of its contributing snapshots so callers can tell how the pooled value was computed.

- [ ] **Step 5: Extend dashboard schemas**

Add to `DashboardOverviewKpiRead`:

```python
rank_score: str | None = None
rank_observation_count: int = 0
rank_coverage_rate: str | None = None
```

`DashboardOverviewCompetitorPreviewRead` automatically receives the new board through the extended `CompetitorAnalysisBoardsRead`.

- [ ] **Step 6: Run the dashboard suite and inspect the diff**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
git diff --check
```

Expected: all overview, filtering, per-platform trend, overall trend, pagination, and legacy metric tests pass. Suggested authorized commit message: `feat(geo): expose rank score in dashboard trends`.

---

### Task 5: Update Reports Without Reintroducing Platform-Average Bias

**Files:**
- Modify: `backend/app/geo_monitoring/reports/template_builder.py:159-227,583-600`
- Modify: `backend/app/geo_monitoring/reports/pdf_renderer.py:296-325`
- Modify: `backend/app/geo_monitoring/templates/report/structured_report.html.j2:254-273`
- Modify: `backend/app/geo_monitoring/templates/report/report.md.j2`
- Test: `backend/tests/geo_monitoring/reports/test_report_rank_labels.py`
- Test: `backend/tests/geo_monitoring/reports/test_report_tables.py`

**Interfaces:**
- Consumes: `platform.summary_json.metrics.brand_metrics[].rank_competitiveness`.
- Produces: pooled report fields `rank_score_label`, `rank_coverage_label`, `rank_observation_count`, and the copy “被提及时平均排名”.

- [ ] **Step 1: Add failing report builder and renderer tests**

Add platform fixtures with the following two target-brand rows:

```python
platforms = [
    {
        "summary_json": {
            "metrics": {
                "brand_metrics": [
                    {
                        "brand_name": "目标品牌",
                        "mention_count": 1,
                        "mention_conversation_count": 1,
                        "mention_rate": {"numerator": 1, "denominator": 10},
                        "average_mention_rank": "1.0",
                        "rank_competitiveness": {
                            "rank_value_sum": "1.000000",
                            "observation_count": 1,
                            "denominator": 10,
                            "coverage_rate": "0.1000",
                            "score": "0.100000",
                            "decay_factor": "0.65",
                        },
                    }
                ]
            }
        }
    },
    {
        "summary_json": {
            "metrics": {
                "brand_metrics": [
                    {
                        "brand_name": "目标品牌",
                        "mention_count": 9,
                        "mention_conversation_count": 9,
                        "mention_rate": {"numerator": 9, "denominator": 10},
                        "average_mention_rank": "2.0",
                        "rank_competitiveness": {
                            "rank_value_sum": "5.850000",
                            "observation_count": 9,
                            "denominator": 10,
                            "coverage_rate": "0.9000",
                            "score": "0.585000",
                            "decay_factor": "0.65",
                        },
                    }
                ]
            }
        }
    },
]
```

Assert the pooled report row has `rank_score_label == "34.2"`, `rank_coverage_label == "50.0%"`, `rank_observation_count == 10`, and weighted `avg_rank_label == "1.9"`. The pooled score is `(1.0 + 5.85) / 20 = 0.3425`; multiplied by 100 and quantized with the report's default `quantize(Decimal("0.1"))` (ROUND_HALF_EVEN), `34.25` rounds to `34.2`. Assert HTML, PDF table data, and Markdown contain “排名竞争力” and “被提及时平均排名”.

- [ ] **Step 2: Run focused report tests and confirm the Red state**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_report_rank_labels.py backend\tests\geo_monitoring\reports\test_report_tables.py
```

Expected: new fields and labels are absent; the existing report average rank is a simple platform average rather than an observation-weighted value.

- [ ] **Step 3: Pool structured rank metrics in the template builder**

Replace the report bucket's `ranks` list with exact accumulators:

```python
{
    "brand_name": name,
    "mention_num": 0,
    "mention_den": 0,
    "mention_count": 0,
    "rank_weighted_sum": Decimal("0"),
    "rank_weight": 0,
    "rank_value_sum": Decimal("0"),
    "rank_observation_count": 0,
    "rank_denominator": 0,
    "rank_metric_available": False,
    "sovs": [],
    "scores": [],
}
```

For each row:

```python
rank_metric = row.get("rank_competitiveness")
if isinstance(rank_metric, dict):
    bucket["rank_value_sum"] += _to_decimal(
        rank_metric.get("rank_value_sum") or 0
    )
    bucket["rank_observation_count"] += int(
        rank_metric.get("observation_count") or 0
    )
    bucket["rank_denominator"] += int(rank_metric.get("denominator") or 0)
    bucket["rank_metric_available"] = True

average_rank = row.get("average_mention_rank")
rank_weight = int(
    (rank_metric or {}).get("observation_count")
    or row.get("mention_conversation_count")
    or 0
)
if average_rank not in (None, "") and rank_weight > 0:
    bucket["rank_weighted_sum"] += _to_decimal(average_rank) * rank_weight
    bucket["rank_weight"] += rank_weight
```

When building rows:

```python
avg_rank = (
    bucket["rank_weighted_sum"] / Decimal(bucket["rank_weight"])
    if bucket["rank_weight"]
    else None
)
rank_score = (
    bucket["rank_value_sum"] / Decimal(bucket["rank_denominator"])
    if bucket["rank_metric_available"] and bucket["rank_denominator"] > 0
    else None
)
rank_coverage = (
    Decimal(bucket["rank_observation_count"])
    / Decimal(bucket["rank_denominator"])
    if bucket["rank_metric_available"] and bucket["rank_denominator"] > 0
    else None
)
```

Expose `rank_score`, `rank_score_label`, `rank_coverage_rate`, `rank_coverage_label`, and `rank_observation_count`. Sort the report's comprehensive brand order by score descending, then use the same tie-breakers as the API where available.

- [ ] **Step 4: Update HTML, Markdown, and PDF labels**

Use these table headings consistently:

```text
品牌 | 排名竞争力 | 排名覆盖率 | 排名观测数 | 被提及时平均排名 | 品牌提及率 | 声量份额
```

In `structured_report.html.j2`, render `row.rank_score_label`, `row.rank_coverage_label`, `row.rank_observation_count`, and `row.avg_rank_label`. Mirror the same order in `_render_brand_ranking` in `pdf_renderer.py` and in `report.md.j2`.

For platform scoreboard copy that still shows `avg_rank_label`, change only the visible label from “平均排名” to “被提及时平均排名”; do not invent a platform rank score outside data already present in the report context.

- [ ] **Step 5: Run report tests including all three formats**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
```

Expected: report builder, HTML, Chromium/PDF fallback data, and Markdown tests pass with the new columns and corrected pooled values.

- [ ] **Step 6: Inspect the task diff**

Run `git diff --check` and inspect only report files/tests. Suggested authorized commit message: `feat(reports): show pooled rank competitiveness`.

---

### Task 6: Document The Additive Contract And Integration Impact

**Files:**
- Create: `docs/change-notes/rank-competitiveness-score.md`
- Verify: `docs/API接口文档.md`
- Verify: `docs/原型功能_API映射整合精简版.md`
- Verify: `docs/superpowers/specs/2026-07-17-rank-competitiveness-score-design.md`

**Interfaces:**
- Consumes: final API field names and test evidence from Tasks 1-5.
- Produces: one integration-ready change note; no direct total-document edits on this feature branch.

- [ ] **Step 1: Write the change note with the final contract**

Create `docs/change-notes/rank-competitiveness-score.md` with these sections and concrete content:

```markdown
# 排名竞争力得分

## 背景

`average_rank` 保留“被提及时平均排名”语义；新增覆盖率校正的 `rank_score`，避免低覆盖品牌仅凭少量高位排名占据综合榜首。

## 计算口径

对每条有效回答，有正整数排名 `r` 时按指数衰减贡献 `p ** (r - 1)`（`p` 来自 `RANK_COMPETITIVENESS_DECAY_FACTOR`，默认 `Decimal("0.65")`，有效范围 `0.5 < p < 1`，优先级 Nacos > 进程环境变量 > .env > 默认值，修改后需重启进程），无排名时贡献 `0`；`rank_score` 为贡献总和除以全部有效回答数。无有效回答返回 `null`，有有效回答但无排名返回 `0.000000`。本地来源使用相对 `first_position`，模力指数使用 `effective_rank` 且不回退本地排名。每条快照保存其使用的 `decay_factor`，不同 `p` 的数据不进行隐式合并。

## API 变化

- `competitor-analysis.kpis` 新增 `rank_score`、`rank_observation_count`、`rank_coverage_rate`。
- `boards.*[]` 新增同名字段。
- `boards` 新增 `rank_competitiveness`，按得分降序排列。
- 原 `average_rank` 字段和 `boards.average_rank` 保留，展示名改为“被提及时平均排名”。
- `dashboard/overview` KPI 与竞品预览同步新增字段。
- `/trends` 支持 `metric_code=brand_rank_score`。

## 持久化与兼容

复用 `geo_metric_snapshot`，不新增数据库结构。历史快照缺少新指标时整组按答案重算；答案不可用时返回 `null`，不使用近似值。

## 原型影响

竞品分析默认综合榜改用 `boards.rank_competitiveness`；平均排名榜保留为条件排名诊断视图。数据大盘预览和三种报告格式同步新指标。

## 测试

记录以下命令的实际通过结果：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_brands.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

## 其他影响

无 Alembic migration；不影响采集生命周期、README、`.env.example`、Docker 或部署配置。
```

- [ ] **Step 2: Check documentation boundaries and terminology**

Run:

```powershell
rg -n "平均排名|average_rank|brand_rank_score|rank_competitiveness" docs/change-notes/rank-competitiveness-score.md docs/superpowers/specs/2026-07-17-rank-competitiveness-score-design.md
git diff --check
```

Expected: no ambiguous statement calls `average_rank` a comprehensive rank; the feature branch has not modified the two total documents.

- [ ] **Step 3: Inspect the documentation diff**

Run:

```powershell
git status --short
git diff -- docs/change-notes/rank-competitiveness-score.md docs/superpowers/specs/2026-07-17-rank-competitiveness-score-design.md
```

Suggested authorized commit message: `docs(geo): document rank competitiveness contract`.

---

### Task 7: Run Full Verification And Synchronize CodeGraph

**Files:**
- Verify all files changed in Tasks 1-6.
- Do not modify unrelated files.

**Interfaces:**
- Consumes: all completed task deliverables.
- Produces: regression evidence, clean diff checks, and a current CodeGraph index.

- [ ] **Step 1: Run focused suites in failure-localizing order**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_brands.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\agents\test_graph.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
```

Expected: every command exits `0`.

- [ ] **Step 2: Run the monitor-domain regression suite**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp
```

Expected: all GEO monitoring tests pass without real network, provider, broker, or LLM calls.

- [ ] **Step 3: Run static repository checks**

Run:

```powershell
git diff --check
git status --short
git diff --stat
$forbidden = @('T' + 'BD', 'T' + 'ODO', '待' + '定')
Select-String -Path docs\superpowers\plans\2026-07-17-rank-competitiveness-score.md,docs\superpowers\specs\2026-07-17-rank-competitiveness-score-design.md,docs\change-notes\rank-competitiveness-score.md -Pattern $forbidden
```

Expected: no whitespace errors, placeholders, unrelated changes, credentials, or generated artifacts.

- [ ] **Step 4: Synchronize and verify CodeGraph**

Run:

```powershell
codegraph status
codegraph sync
codegraph status
```

Expected: final status reports the modified source files indexed and no pending stale source state. A CodeGraph failure is reported separately and does not invalidate passing pytest evidence.

- [ ] **Step 5: Perform acceptance checks against the design**

Confirm all of the following from test output or a controlled API fixture:

```text
Sparse brand: 1 ranked-first answer / 10 valid answers => rank_score 0.100000
Broad brand: 9 ranked-second answers / 10 valid answers => rank_score 0.585000
Broad brand appears first in boards.rank_competitiveness
Sparse brand still has average_rank 1.0
No valid answers => null score
Valid but never ranked => zero score
Molizhishu missing effective_rank => zero contribution, no local fallback
Overall trends pool Decimal numerator/denominator without int truncation
Each snapshot records the decay_factor used; mixed-pooling is rejected, not silently merged
```

- [ ] **Step 6: Final diff review checkpoint**

Review the complete diff for scope, API compatibility, deterministic calculations, query count, and documentation. Do not stage or commit unless the user separately authorizes it.
