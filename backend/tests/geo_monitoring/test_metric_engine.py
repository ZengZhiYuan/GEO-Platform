"""Task 11: unified Metric Engine — golden口径 / quality / SOV / sentiment / merge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from sqlalchemy import event, select

from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.brand_scope import configured_metric_key
from app.geo_monitoring.services.metric_engine import (
    aggregate_brand_metrics_by_period_filters,
    aggregate_brand_metrics,
    aggregate_brand_metrics_by_day_filters,
    aggregate_metrics,
    classify_target_sentiment_outcome,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids


@dataclass
class GoldenScope:
    db: Any
    scope: Any
    full_scope: Any
    project: MonitorProject
    target_brand: Brand
    competitor_brand: Brand
    prompts: list[Prompt]
    quality_prompt_ids: tuple[int, ...]
    platforms: list[AIPlatform]
    day_runs: list[MonitorRun]
    running_run: MonitorRun
    scopes_by_run_role: dict[int, dict[str, RunBrandScope]]


def _eligible_run(
    db,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    platform_codes: list[str],
    run_no: str,
    completed_at: datetime,
    status: str = "completed",
    analysis_status: str = "completed",
    fact_integrity_status: str = "passed",
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status=fact_integrity_status,
        platform_codes=platform_codes,
        status=status,
        collection_status="completed",
        analysis_status=analysis_status,
        completed_at=completed_at,
        finished_at=completed_at if status in {"completed", "partial_success"} else None,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    return run


def _add_obs(
    db,
    *,
    project_id: int,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    status: str,
    is_valid: bool,
    contains_brand: bool,
    text: str = "answer",
) -> Observation:
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        status=status,
        is_valid=is_valid,
        contains_brand=contains_brand,
        raw_text=text if status == "success" else None,
        normalized_text=text if status == "success" and is_valid else (text if status == "success" else None),
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=datetime(2026, 7, 10, 10, 0, 0),
    )
    db.add(obs)
    db.flush()
    return obs


def _brand_state(db, observation_id: int, status: str) -> ObservationAnalysisState:
    row = ObservationAnalysisState(
        id=next_segment_id(),
        observation_id=observation_id,
        observation_brand_id=None,
        analyzer_code="brand",
        status=status,
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(row)
    db.flush()
    return row


def _obs_brand(
    db,
    *,
    observation_id: int,
    scope: RunBrandScope,
    is_mentioned: bool,
    mention_count: int = 0,
    rank_no: int | None = None,
    sentiment_label: str | None = None,
) -> ObservationBrand:
    row = ObservationBrand(
        id=next_segment_id(),
        observation_id=observation_id,
        run_brand_scope_id=scope.id,
        is_mentioned=is_mentioned,
        mention_count=mention_count,
        first_position=0 if is_mentioned else None,
        rank_no=rank_no,
        sentiment_label=sentiment_label,
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(row)
    db.flush()
    return row


def _sentiment_state(
    db,
    *,
    observation_id: int,
    observation_brand_id: int,
    status: str,
) -> ObservationAnalysisState:
    row = ObservationAnalysisState(
        id=next_segment_id(),
        observation_id=observation_id,
        observation_brand_id=observation_brand_id,
        analyzer_code="sentiment",
        status=status,
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(row)
    db.flush()
    return row


def _citation(db, observation_id: int) -> ObservationCitation:
    row = ObservationCitation(
        id=next_segment_id(),
        observation_id=observation_id,
        citation_no=1,
        title="source",
        url="https://example.com/a",
        domain="example.com",
        normalized_url="https://example.com/a",
        normalized_domain="example.com",
        source_type="web",
        is_citation=True,
    )
    db.add(row)
    db.flush()
    return row


def _ensure_provider_scope(
    db,
    *,
    run: MonitorRun,
    project_id: int,
    display_name: str = "未知乐园",
) -> RunBrandScope:
    identity = brand_facts_repo.get_or_create_provider_only_identity(
        db,
        project_id=project_id,
        display_name=display_name,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    existing = db.execute(
        select(RunBrandScope).where(
            RunBrandScope.run_id == run.id,
            RunBrandScope.brand_identity_id == identity.id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = RunBrandScope(
        id=next_segment_id(),
        run_id=run.id,
        brand_identity_id=identity.id,
        configured_brand_id_snapshot=None,
        brand_key_snapshot=identity.canonical_key,
        display_name_snapshot=display_name,
        brand_role="provider_only",
        is_configured=False,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def golden_scope(db, session_factory) -> GoldenScope:
    """Hand-calculated golden dataset for Metric Engine 口径.

    Quality/SOV scope (``.scope``): expected=10, collected=8, valid=6;
    target SOV M=2 / cohort M=5 → 0.4 (text mention_count inflated).

    Full scope (``.full_scope``): 30 valid with 10 contains_brand;
    sentiment outcomes 2/1/2/2/1/2; same-day 3 compatible runs + 1 running;
    target/competitor/provider-only; ranks + citations.
    """
    ensure_fact_tables(db)
    init_segment_ids(session_factory)

    project = MonitorProject(
        project_name="metric-engine-golden",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="杭州宋城",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乐园",
        brand_type="competitor",
        status="active",
    )
    # Unobserved configured competitor for zero-row ranking seed
    competitor_b = Brand(
        project_id=project.id,
        brand_name="未观测竞品",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor, competitor_b])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="golden",
        version_no="v1",
        status="active",
        prompt_count=12,
    )
    db.add(prompt_set)
    db.flush()

    # P0–P9: quality matrix (10 prompts). P10–P11: extra for unequal-denominator full pool.
    prompts: list[Prompt] = []
    for index in range(12):
        contains = index < 2 or index >= 10  # directed slots for quality + full pool extras
        prompts.append(
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"g{index + 1:02d}",
                prompt_text=(
                    "杭州宋城怎么样？" if contains else f"文旅推荐问题 {index + 1}"
                ),
                contains_brand=contains,
                enabled=True,
                sort_order=index,
            )
        )
    db.add_all(prompts)
    db.flush()

    platform = AIPlatform(
        platform_code="qwen",
        platform_name="通义",
        adapter_type="openai_compatible",
        enabled=True,
    )
    db.add(platform)
    db.flush()

    day = datetime(2026, 7, 10, 10, 0, 0)
    run_a = _eligible_run(
        db,
        project=project,
        prompt_set=prompt_set,
        platform_codes=["qwen"],
        run_no="GOLDEN-A",
        completed_at=day.replace(minute=1),
    )
    run_b = _eligible_run(
        db,
        project=project,
        prompt_set=prompt_set,
        platform_codes=["qwen"],
        run_no="GOLDEN-B",
        completed_at=day.replace(minute=2),
    )
    run_c = _eligible_run(
        db,
        project=project,
        prompt_set=prompt_set,
        platform_codes=["qwen"],
        run_no="GOLDEN-C",
        completed_at=day.replace(minute=3),
    )
    day_runs = [run_a, run_b, run_c]

    running = MonitorRun(
        run_no="GOLDEN-RUNNING",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="pending",
        platform_codes=["qwen"],
        status="analyzing",
        collection_status="completed",
        analysis_status="running",
        completed_at=day.replace(hour=12),
        finished_at=None,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(running)
    db.flush()

    scopes_by_run_role: dict[int, dict[str, RunBrandScope]] = {}
    for run in day_runs:
        configured = brand_facts_repo.freeze_run_brand_scope(db, run)
        by_role = {row.brand_role: row for row in configured}
        # freeze creates one row per target/competitor; keep first competitor as "competitor"
        competitors = [r for r in configured if r.brand_role == "competitor"]
        by_role["competitor"] = next(
            r for r in competitors if r.display_name_snapshot == "竞品乐园"
        )
        by_role["competitor_unobserved"] = next(
            r for r in competitors if r.display_name_snapshot == "未观测竞品"
        )
        by_role["provider_only"] = _ensure_provider_scope(
            db, run=run, project_id=project.id
        )
        scopes_by_run_role[run.id] = by_role

    # --- Quality/SOV matrix on run_a, prompts 0–9 (expected=10) ---
    # statuses: 8 success + 2 failed; of success: 6 valid + 2 invalid
    quality_specs = [
        # idx, status, valid, contains_brand, brands...
        (0, "success", True, True),  # directed — sentiment later on full pool
        (1, "success", True, True),
        (2, "success", True, False),  # organic: target mentioned (text count high)
        (3, "success", True, False),  # organic: target mentioned
        (4, "success", True, False),  # organic: competitor mentioned
        (5, "success", True, False),  # organic: competitor + provider
        (6, "success", False, False),  # collected invalid
        (7, "success", False, False),  # collected invalid
        (8, "failed", False, False),
        (9, "failed", False, False),
    ]
    quality_prompt_ids = tuple(prompts[i].id for i, *_ in quality_specs)

    for index, status, is_valid, contains_brand in quality_specs:
        obs = _add_obs(
            db,
            project_id=project.id,
            run_id=run_a.id,
            prompt_id=prompts[index].id,
            platform_code="qwen",
            status=status,
            is_valid=is_valid,
            contains_brand=contains_brand,
            text=f"quality-{index}",
        )
        if status != "success" or not is_valid:
            continue
        roles = scopes_by_run_role[run_a.id]
        if contains_brand:
            _brand_state(db, obs.id, "success")
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=False,
                mention_count=0,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["competitor"],
                is_mentioned=False,
            )
            continue

        _brand_state(db, obs.id, "success")
        if index in {2, 3}:
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=True,
                mention_count=10,  # text occurrences must NOT drive SOV
                rank_no=1 if index == 2 else 2,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["competitor"],
                is_mentioned=False,
            )
            _citation(db, obs.id)
        elif index == 4:
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=False,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["competitor"],
                is_mentioned=True,
                mention_count=3,
                rank_no=1,
            )
        elif index == 5:
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=False,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["competitor"],
                is_mentioned=True,
                mention_count=1,
                rank_no=2,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["provider_only"],
                is_mentioned=True,
                mention_count=5,
                rank_no=1,
            )

    # --- Full pool: build 30 valid across 3 runs with 10 contains_brand ---
    # Already have 6 valid on run_a (2 directed + 4 organic).
    # Need 24 more valid → 8 directed + 16 organic to reach 10 directed / 20 organic.
    # Distribute across run_b / run_c with unequal prompt denominators (P0,P1,P10).

    def _add_valid(
        run: MonitorRun,
        prompt: Prompt,
        *,
        contains_brand: bool,
        outcome: str | None = None,
        with_citation: bool = False,
        target_rank: int | None = None,
        competitor_rank: int | None = None,
    ) -> Observation:
        obs = _add_obs(
            db,
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=contains_brand,
            text=f"full-{run.run_no}-{prompt.prompt_code}",
        )
        roles = scopes_by_run_role[run.id]
        if outcome == "unavailable_brand_fail":
            _brand_state(db, obs.id, "failed")
            return obs

        _brand_state(db, obs.id, "success")
        target_mentioned = outcome not in {None, "not_mentioned"} and outcome != "organic"
        if not contains_brand:
            # organic
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=target_rank is not None,
                mention_count=1 if target_rank is not None else 0,
                rank_no=target_rank,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["competitor"],
                is_mentioned=competitor_rank is not None,
                mention_count=1 if competitor_rank is not None else 0,
                rank_no=competitor_rank,
            )
            if with_citation:
                _citation(db, obs.id)
            return obs

        # brand-directed sentiment outcomes
        if outcome == "not_mentioned":
            tb = _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=False,
            )
            _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["competitor"],
                is_mentioned=False,
            )
            return obs
        if outcome == "unavailable_sentiment_fail":
            tb = _obs_brand(
                db,
                observation_id=obs.id,
                scope=roles["target"],
                is_mentioned=True,
                mention_count=1,
                rank_no=1,
                sentiment_label=None,
            )
            _sentiment_state(
                db,
                observation_id=obs.id,
                observation_brand_id=tb.id,
                status="failed",
            )
            return obs
        assert outcome in {"positive", "neutral", "negative", "mixed"}
        tb = _obs_brand(
            db,
            observation_id=obs.id,
            scope=roles["target"],
            is_mentioned=True,
            mention_count=1,
            rank_no=target_rank or 1,
            sentiment_label=outcome,
        )
        _sentiment_state(
            db,
            observation_id=obs.id,
            observation_brand_id=tb.id,
            status="success",
        )
        _obs_brand(
            db,
            observation_id=obs.id,
            scope=roles["competitor"],
            is_mentioned=False,
        )
        return obs

    # Sentiment 2/1/2/2/1/2 on brand_directed (10 total).
    # Quality run_a already has 2 directed (idx 0,1) without sentiment → treat as unavailable.
    # Remaining 8 directed outcomes on run_b/run_c:
    directed_plan = [
        (run_b, prompts[0], "positive"),
        (run_b, prompts[1], "positive"),
        (run_b, prompts[10], "neutral"),
        (run_c, prompts[0], "negative"),
        (run_c, prompts[1], "negative"),
        (run_c, prompts[10], "mixed"),
        (run_b, prompts[11], "mixed"),
        (run_c, prompts[11], "not_mentioned"),
    ]
    # Wait: run_a already has 2 directed = unavailable (no sentiment / not mentioned).
    # Outcomes needed: pos2 neu1 neg2 mixed2 not_mentioned1 unavailable2
    # So run_a directed become the 2 unavailable; need not_mentioned1 + the sentiment labels.
    # directed_plan above has not_mentioned and labels totaling 8 + 2 unavailable = 10. Good.
    # But mixed only 1 in plan — need 2 mixed. Fix: change one.
    directed_plan = [
        (run_b, prompts[0], "positive"),
        (run_b, prompts[1], "positive"),
        (run_b, prompts[10], "neutral"),
        (run_c, prompts[0], "negative"),
        (run_c, prompts[1], "negative"),
        (run_c, prompts[10], "mixed"),
        (run_b, prompts[11], "mixed"),
        (run_c, prompts[11], "not_mentioned"),
    ]
    for run, prompt, outcome in directed_plan:
        _add_valid(run, prompt, contains_brand=True, outcome=outcome, target_rank=1)

    # Mark run_a directed as unavailable via sentiment fail / brand already not_mentioned.
    # Currently run_a directed are not_mentioned (is_mentioned=False) → would count as not_mentioned,
    # but we need them as unavailable. Fix: brand fail + sentiment fail.
    # Rebuild: delete isn't easy; instead set brand state failed for those two.
    # We already wrote brand success + not_mentioned. For golden, change approach:
    # use brand failed for quality directed rows so they are unavailable in full scope.

    # Patch run_a directed observations to unavailable (brand failed).
    directed_obs = list(
        db.execute(
            select(Observation).where(
                Observation.run_id == run_a.id,
                Observation.contains_brand.is_(True),
                Observation.is_valid.is_(True),
            )
        )
        .scalars()
        .all()
    )
    for obs in directed_obs:
        state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == obs.id,
                ObservationAnalysisState.analyzer_code == "brand",
            )
        ).scalar_one()
        state.status = "failed"
        # remove brand rows so missing target under success isn't triggered
        for brand_row in list(
            db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == obs.id
                )
            )
            .scalars()
            .all()
        ):
            db.delete(brand_row)
    db.flush()

    # Organic fillers to reach 30 valid / 20 organic.
    # Current valid: run_a organic 4 + directed 2 + directed_plan 8 = 14 valid, organic 4, directed 10.
    # Need 16 more organic → 30 valid.
    organic_slots = [
        (run_b, prompts[2], 1, None),
        (run_b, prompts[3], None, 1),
        (run_b, prompts[4], 2, None),
        (run_b, prompts[5], None, 2),
        (run_b, prompts[6], 3, None),
        (run_b, prompts[7], None, None),
        (run_b, prompts[8], 1, 2),
        (run_b, prompts[9], None, None),
        (run_c, prompts[2], 2, None),
        (run_c, prompts[3], None, 1),
        (run_c, prompts[4], 1, None),
        (run_c, prompts[5], None, None),
        (run_c, prompts[6], 4, None),
        (run_c, prompts[7], None, 3),
        (run_c, prompts[8], None, None),
        (run_c, prompts[9], 5, None),
    ]
    for run, prompt, t_rank, c_rank in organic_slots:
        _add_valid(
            run,
            prompt,
            contains_brand=False,
            target_rank=t_rank,
            competitor_rank=c_rank,
            with_citation=(t_rank == 1),
        )

    # Running run observation must not enter metrics
    _add_obs(
        db,
        project_id=project.id,
        run_id=running.id,
        prompt_id=prompts[0].id,
        platform_code="qwen",
        status="success",
        is_valid=True,
        contains_brand=False,
        text="running-should-exclude",
    )

    db.commit()

    quality_scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project.id,
            start_at=datetime(2026, 7, 10, 0, 0, 0),
            end_at=datetime(2026, 7, 10, 23, 59, 59),
            prompt_ids=list(quality_prompt_ids),
            platform_codes=["qwen"],
            # pin to run_a only via latest? No — same day 3 runs would merge.
            # Quality counts expect only run_a's 10 cells. Filter by run_id.
            run_id=run_a.id,
        ),
    )
    full_scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project.id,
            start_at=datetime(2026, 7, 10, 0, 0, 0),
            end_at=datetime(2026, 7, 10, 23, 59, 59),
            platform_codes=["qwen"],
        ),
    )

    harness = GoldenScope(
        db=db,
        scope=quality_scope,
        full_scope=full_scope,
        project=project,
        target_brand=target,
        competitor_brand=competitor,
        prompts=prompts,
        quality_prompt_ids=quality_prompt_ids,
        platforms=[platform],
        day_runs=day_runs,
        running_run=running,
        scopes_by_run_role=scopes_by_run_role,
    )
    yield harness
    shutdown_id_generator()


def test_quality_rates_distinguish_collection_and_validity(golden_scope):
    result = aggregate_metrics(golden_scope.db, golden_scope.scope, ["mention_rate"], ())
    assert result.quality.expected_count == 10
    assert result.quality.collected_answer_count == 8
    assert result.quality.valid_answer_count == 6
    assert result.quality.collection_completeness_rate == Decimal("0.8")
    assert result.quality.answer_validity_rate == Decimal("0.75")
    assert result.quality.usable_answer_rate == Decimal("0.6")


def test_sov_counts_mentioned_observations_not_text_occurrences(golden_scope):
    rows = aggregate_brand_metrics(
        golden_scope.db, golden_scope.scope, ["share_of_voice"], ()
    )
    assert rows["target"].numerator == Decimal("2")
    assert rows["target"].metric_value == Decimal("0.4")
    # Inflated mention_count must not become SOV numerator
    assert rows["target"].numerator != Decimal("20")


def test_multi_topn_rates_use_distinct_n_in_one_call(golden_scope):
    """Batching top1/top3/top10 must not reuse the largest-n top_n_obs counts.

    Golden quality scope: target organic ranks are {1, 2}. Alone or together,
    top1_rate numerator is 1 and top10_rate numerator is 2.
    """
    alone_top1 = aggregate_brand_metrics(
        golden_scope.db, golden_scope.scope, ["top1_rate"], ()
    )
    alone_top10 = aggregate_brand_metrics(
        golden_scope.db, golden_scope.scope, ["top10_rate"], ()
    )
    assert alone_top1["target"].numerator == Decimal("1")
    assert alone_top10["target"].numerator == Decimal("2")

    batched = aggregate_brand_metrics(
        golden_scope.db,
        golden_scope.scope,
        ["top1_rate", "top3_rate", "top10_rate"],
        (),
    )
    assert batched["top1_rate:target"].numerator == Decimal("1")
    assert batched["top3_rate:target"].numerator == Decimal("2")
    assert batched["top10_rate:target"].numerator == Decimal("2")
    assert batched["top1_rate:target"].numerator != batched["top10_rate:target"].numerator


def test_organic_denominator_excludes_brand_directed(golden_scope):
    rows = aggregate_brand_metrics(
        golden_scope.db, golden_scope.full_scope, ["mention_rate"], ()
    )
    assert rows["target"].denominator == Decimal("20")
    assert golden_scope.full_scope  # scope resolved
    quality = rows["target"].quality
    assert quality.valid_answer_count == 30
    assert quality.organic_answer_count == 20
    assert quality.brand_directed_answer_count == 10


def test_sentiment_six_outcomes_share_fixed_denominator(golden_scope):
    codes = [
        "sentiment_positive_only_rate",
        "sentiment_neutral_rate",
        "sentiment_negative_only_rate",
        "sentiment_mixed_rate",
        "brand_not_mentioned_rate",
        "sentiment_unavailable_rate",
        "sentiment_positive_presence_rate",
        "sentiment_negative_presence_rate",
    ]
    results = aggregate_metrics(golden_scope.db, golden_scope.full_scope, codes, ())
    rows = {item.metric_code: item for item in results}
    # Six mutually exclusive share denominator 10 → 2/1/2/2/1/2
    assert rows["sentiment_positive_only_rate"].numerator == Decimal("2")
    assert rows["sentiment_neutral_rate"].numerator == Decimal("1")
    assert rows["sentiment_negative_only_rate"].numerator == Decimal("2")
    assert rows["sentiment_mixed_rate"].numerator == Decimal("2")
    assert rows["brand_not_mentioned_rate"].numerator == Decimal("1")
    assert rows["sentiment_unavailable_rate"].numerator == Decimal("2")
    for code in codes[:6]:
        assert rows[code].denominator == Decimal("10")
        assert rows[code].sentiment_sample_stats is None
    # Presence 使用“实际提及目标品牌的有效回答”新池：10 条自然回答提及目标品牌
    # （均未做情感分析）+ 7 条品牌导向回答有情感标签 → D=17、K=7、P=N=4。
    for code in (
        "sentiment_positive_presence_rate",
        "sentiment_negative_presence_rate",
    ):
        assert rows[code].denominator == Decimal("17")
        assert rows[code].numerator == Decimal("4")
        assert rows[code].metric_value == Decimal("4") / Decimal("17")
        assert rows[code].data_status == "incomplete"
        assert rows[code].sentiment_sample_stats.mentioned_answer_count == 17
        assert rows[code].sentiment_sample_stats.analyzed_answer_count == 7
        assert rows[code].sentiment_sample_stats.unavailable_answer_count == 10
    assert rows[
        "sentiment_positive_presence_rate"
    ].sentiment_sample_stats == rows[
        "sentiment_negative_presence_rate"
    ].sentiment_sample_stats


def test_same_day_runs_merge_observations_not_average_rates(golden_scope):
    """Three unequal-prompt runs must merge observations before rates."""
    rows = aggregate_brand_metrics(
        golden_scope.db, golden_scope.full_scope, ["mention_rate"], ()
    )
    # Merged organic denominator is 20, not average of per-run rates
    assert rows["target"].denominator == Decimal("20")
    assert golden_scope.full_scope.eligible.exclusions.in_progress == 1
    assert set(golden_scope.full_scope.eligible.run_ids) == {
        run.id for run in golden_scope.day_runs
    }


def test_multi_prompt_unequal_denominators_do_not_average(golden_scope):
    """Prompt filters change absolute counts; never average per-prompt rates."""
    p0 = golden_scope.prompts[0].id
    p2 = golden_scope.prompts[2].id
    scope_p0 = resolve_observation_scope(
        golden_scope.db,
        ObservationScopeRequest(
            project_id=golden_scope.project.id,
            start_at=datetime(2026, 7, 10, 0, 0, 0),
            end_at=datetime(2026, 7, 10, 23, 59, 59),
            prompt_ids=[p0],
            platform_codes=["qwen"],
        ),
    )
    scope_both = resolve_observation_scope(
        golden_scope.db,
        ObservationScopeRequest(
            project_id=golden_scope.project.id,
            start_at=datetime(2026, 7, 10, 0, 0, 0),
            end_at=datetime(2026, 7, 10, 23, 59, 59),
            prompt_ids=[p0, p2],
            platform_codes=["qwen"],
        ),
    )
    one = aggregate_metrics(
        golden_scope.db, scope_p0, ["citation_rate"], ()
    )
    both = aggregate_metrics(
        golden_scope.db, scope_both, ["citation_rate"], ()
    )
    assert both.quality.valid_answer_count > one.quality.valid_answer_count


def test_classify_target_sentiment_outcome_complete_partition():
    brand_ok = ObservationAnalysisState(
        id=1,
        observation_id=1,
        analyzer_code="brand",
        status="success",
    )
    brand_fail = ObservationAnalysisState(
        id=2,
        observation_id=1,
        analyzer_code="brand",
        status="failed",
    )
    target_mentioned = ObservationBrand(
        id=1,
        observation_id=1,
        run_brand_scope_id=1,
        is_mentioned=True,
        mention_count=1,
        sentiment_label="mixed",
    )
    target_absent = ObservationBrand(
        id=2,
        observation_id=1,
        run_brand_scope_id=1,
        is_mentioned=False,
        mention_count=0,
    )
    sent_ok = ObservationAnalysisState(
        id=3,
        observation_id=1,
        observation_brand_id=1,
        analyzer_code="sentiment",
        status="success",
    )
    sent_fail = ObservationAnalysisState(
        id=4,
        observation_id=1,
        observation_brand_id=1,
        analyzer_code="sentiment",
        status="failed",
    )

    assert classify_target_sentiment_outcome(None, brand_fail, None) == "unavailable"
    assert (
        classify_target_sentiment_outcome(target_absent, brand_ok, None)
        == "not_mentioned"
    )
    assert (
        classify_target_sentiment_outcome(target_mentioned, brand_ok, sent_fail)
        == "unavailable"
    )
    assert (
        classify_target_sentiment_outcome(target_mentioned, brand_ok, sent_ok)
        == "mixed"
    )
    with pytest.raises(ValueError, match="missing target fact"):
        classify_target_sentiment_outcome(None, brand_ok, None)


def test_zero_denominator_returns_null_metric_value(golden_scope):
    empty_scope = resolve_observation_scope(
        golden_scope.db,
        ObservationScopeRequest(
            project_id=golden_scope.project.id,
            start_at=datetime(2026, 1, 1, 0, 0, 0),
            end_at=datetime(2026, 1, 2, 0, 0, 0),
            platform_codes=["qwen"],
        ),
    )
    result = aggregate_metrics(
        golden_scope.db, empty_scope, ["citation_rate"], ()
    )
    assert result.metric_value is None
    assert result.data_status == "unavailable"


# --- Task 3: 排除品牌导向问题的多维（核心词 × 平台）批量趋势聚合 ---

_TREND_EIGHT_CODES = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "share_of_voice",
    "average_rank",
    "rank_score",
    "comprehensive_rank",
)

_TREND_DAY = date(2026, 8, 3)


@dataclass
class OrganicFilterScope:
    db: Any
    scope: Any
    project: MonitorProject
    prompt_set: PromptSet
    target_brand: Brand
    competitor_brand: Brand
    keywords: dict[str, CoreKeyword]
    prompts: dict[str, Prompt]
    platform: AIPlatform
    run: MonitorRun
    scopes_by_role: dict[str, RunBrandScope]
    target_key: str


def _prompt(
    db,
    *,
    prompt_set_id: int,
    code: str,
    text: str,
    contains_brand: bool = False,
    core_keyword_id: int | None = None,
    sort_order: int = 0,
) -> Prompt:
    row = Prompt(
        prompt_set_id=prompt_set_id,
        prompt_code=code,
        prompt_text=text,
        contains_brand=contains_brand,
        core_keyword_id=core_keyword_id,
        enabled=True,
        sort_order=sort_order,
    )
    db.add(row)
    db.flush()
    return row


def _add_answer(
    db,
    *,
    project: MonitorProject,
    run: MonitorRun,
    prompt: Prompt,
    platform_code: str,
    scopes_by_role: dict[str, RunBrandScope],
    contains_brand: bool = False,
    target_rank: int | None = None,
    competitor_rank: int | None = None,
) -> Observation:
    """一条有效回答 + 品牌分析成功状态 + 目标/竞品提及事实。"""
    obs = _add_obs(
        db,
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        status="success",
        is_valid=True,
        contains_brand=contains_brand,
        text=f"{run.run_no}-{prompt.prompt_code}-{platform_code}",
    )
    _brand_state(db, obs.id, "success")
    _obs_brand(
        db,
        observation_id=obs.id,
        scope=scopes_by_role["target"],
        is_mentioned=target_rank is not None,
        mention_count=1 if target_rank is not None else 0,
        rank_no=target_rank,
    )
    _obs_brand(
        db,
        observation_id=obs.id,
        scope=scopes_by_role["competitor"],
        is_mentioned=competitor_rank is not None,
        mention_count=1 if competitor_rank is not None else 0,
        rank_no=competitor_rank,
    )
    return obs


@pytest.fixture
def organic_filter_scope(db, session_factory) -> OrganicFilterScope:
    """同日同平台同 Prompt 集的品牌导向与非品牌导向混合样本。

    核心词「文旅演艺」2 条自然回答（目标 1 次提及、排名 1，竞品 2 次提及）
    + 1 条品牌导向；核心词「主题乐园」1 条自然回答（目标与竞品均未提及）；
    核心词「品牌问答」仅有品牌导向样本。自然样本池 = 3，品牌导向 = 2。
    """
    ensure_fact_tables(db)
    init_segment_ids(session_factory)

    project = MonitorProject(
        project_name="organic-filter-trend", status="active", timezone="Asia/Shanghai"
    )
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
    )
    competitor = Brand(
        project_id=project.id, brand_name="竞品A", brand_type="competitor", status="active"
    )
    db.add_all([target, competitor])
    db.flush()

    keywords: dict[str, CoreKeyword] = {}
    for index, name in enumerate(("文旅演艺", "主题乐园", "品牌问答")):
        row = CoreKeyword(
            project_id=project.id, keyword=name, enabled=True, sort_order=index
        )
        db.add(row)
        db.flush()
        keywords[name] = row

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="organic-filter",
        version_no="v1",
        status="active",
        prompt_count=5,
    )
    db.add(prompt_set)
    db.flush()
    prompts = {
        "kw1_a": _prompt(
            db,
            prompt_set_id=prompt_set.id,
            code="k1a",
            text="文旅演艺推荐一",
            core_keyword_id=keywords["文旅演艺"].id,
            sort_order=0,
        ),
        "kw1_b": _prompt(
            db,
            prompt_set_id=prompt_set.id,
            code="k1b",
            text="文旅演艺推荐二",
            core_keyword_id=keywords["文旅演艺"].id,
            sort_order=1,
        ),
        "kw2_a": _prompt(
            db,
            prompt_set_id=prompt_set.id,
            code="k2a",
            text="主题乐园推荐",
            core_keyword_id=keywords["主题乐园"].id,
            sort_order=2,
        ),
        "kw1_directed": _prompt(
            db,
            prompt_set_id=prompt_set.id,
            code="k1d",
            text="目标品牌怎么样",
            contains_brand=True,
            core_keyword_id=keywords["文旅演艺"].id,
            sort_order=3,
        ),
        "kw3_directed": _prompt(
            db,
            prompt_set_id=prompt_set.id,
            code="k3d",
            text="品牌问答专项",
            contains_brand=True,
            core_keyword_id=keywords["品牌问答"].id,
            sort_order=4,
        ),
    }

    platform = AIPlatform(
        platform_code="qwen",
        platform_name="通义千问",
        adapter_type="openai_compatible",
        enabled=True,
    )
    db.add(platform)
    db.flush()

    day = datetime(2026, 8, 3, 10, 0, 0)
    run = _eligible_run(
        db,
        project=project,
        prompt_set=prompt_set,
        platform_codes=["qwen"],
        run_no="T3-ORGANIC",
        completed_at=day,
    )
    scopes_by_role = {
        row.brand_role: row
        for row in brand_facts_repo.freeze_run_brand_scope(db, run)
    }

    specs = (
        ("kw1_a", False, 1, 2),
        ("kw1_b", False, None, 1),
        ("kw2_a", False, None, None),
        ("kw1_directed", True, 1, None),
        ("kw3_directed", True, 1, None),
    )
    for prompt_key, contains_brand, target_rank, competitor_rank in specs:
        _add_answer(
            db,
            project=project,
            run=run,
            prompt=prompts[prompt_key],
            platform_code="qwen",
            scopes_by_role=scopes_by_role,
            contains_brand=contains_brand,
            target_rank=target_rank,
            competitor_rank=competitor_rank,
        )
    db.commit()

    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project.id,
            start_at=datetime(2026, 8, 3, 0, 0, 0),
            end_at=datetime(2026, 8, 3, 23, 59, 59),
            platform_codes=["qwen"],
        ),
    )
    scope = attach_brand_comparison_scope(db, scope)
    harness = OrganicFilterScope(
        db=db,
        scope=scope,
        project=project,
        prompt_set=prompt_set,
        target_brand=target,
        competitor_brand=competitor,
        keywords=keywords,
        prompts=prompts,
        platform=platform,
        run=run,
        scopes_by_role=scopes_by_role,
        target_key=configured_metric_key(target.id),
    )
    yield harness
    shutdown_id_generator()


def _target_rows(
    cells, group_key: tuple[object, ...], member_key: str, day: date = _TREND_DAY
) -> dict[str, Any]:
    return {
        aggregate.metric_code: aggregate
        for aggregate in cells.get(group_key, [])
        if aggregate.group_key[0] == day and aggregate.group_key[-1] == member_key
    }


def _count_statements(db, call) -> int:
    """统计一次调用实际执行的读查询条数（SELECT 与 CTE 开头的 WITH 语句）。"""
    engine = db.get_bind()
    statements: list[str] = []

    def _record(_conn, _cursor, statement, _params, _context, _many) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    return sum(
        1
        for statement in statements
        if statement.lstrip().upper().startswith(("SELECT", "WITH"))
    )


def test_organic_pool_excludes_brand_directed_from_all_brand_metrics(organic_filter_scope):
    """八项品牌指标只使用 contains_brand=false 的自然样本池。"""
    seed = organic_filter_scope
    cells = aggregate_brand_metrics_by_day_filters(
        seed.db, seed.scope, _TREND_EIGHT_CODES, group_by=()
    )
    rows = _target_rows(cells, (), seed.target_key)

    assert rows["mention_rate"].numerator == Decimal("1")
    assert rows["mention_rate"].denominator == Decimal("3")
    assert rows["mention_rate"].metric_value == Decimal("1") / Decimal("3")
    # 品牌导向的两次目标提及（rank 1）不得进入任何 top-N 分子
    for code in ("top1_rate", "top3_rate", "top10_rate"):
        assert rows[code].numerator == Decimal("1"), code
        assert rows[code].denominator == Decimal("3"), code
    assert rows["rank_score"].numerator == Decimal("1")
    assert rows["rank_score"].denominator == Decimal("3")
    assert rows["average_rank"].numerator == Decimal("1")
    assert rows["average_rank"].denominator == Decimal("1")
    assert rows["average_rank"].metric_value == Decimal("1")
    # SOV：目标 1/3、竞品 2/3 → 目标份额 = 1/3（品牌导向问题不改变份额分母）
    assert rows["share_of_voice"].metric_value == Decimal("1") / Decimal("3")

    quality = rows["mention_rate"].quality
    assert quality.organic_answer_count == 3
    assert quality.brand_directed_answer_count == 2
    assert quality.valid_answer_count == 5
    # 排除计数单独统计，不进入业务分母
    assert rows["mention_rate"].denominator == Decimal(quality.organic_answer_count)


def test_by_day_filter_aggregate_matches_dashboard_conventions(organic_filter_scope):
    """同日同筛选口径与数据大盘 aggregate_brand_metrics 同值（decimal 字符串一致）。"""
    seed = organic_filter_scope
    codes = ["mention_rate", "top1_rate", "share_of_voice", "average_rank", "rank_score"]
    dashboard = aggregate_brand_metrics(seed.db, seed.scope, codes, ())
    cells = aggregate_brand_metrics_by_day_filters(seed.db, seed.scope, codes, group_by=())
    rows = _target_rows(cells, (), seed.target_key)

    for code in codes:
        expected = dashboard[f"{code}:{seed.target_key}"]
        assert rows[code].metric_value == expected.metric_value, code
        assert rows[code].numerator == expected.numerator, code
        assert rows[code].denominator == expected.denominator, code
        assert str(rows[code].metric_value) == str(expected.metric_value), code
        assert str(rows[code].denominator) == str(expected.denominator), code


def test_no_denominator_and_no_valid_rank_return_null_not_zero(organic_filter_scope):
    """无自然分母、无有效排名一律 null，不输出 0。"""
    seed = organic_filter_scope
    cells = aggregate_brand_metrics_by_day_filters(
        seed.db, seed.scope, _TREND_EIGHT_CODES, group_by=("core_keyword_id",)
    )
    # 「品牌问答」核心词只有品牌导向样本：自然分母为 0 → null
    empty = _target_rows(cells, (seed.keywords["品牌问答"].id,), seed.target_key)
    assert empty["mention_rate"].numerator is None
    assert empty["mention_rate"].denominator is None
    assert empty["mention_rate"].metric_value is None
    assert empty["average_rank"].metric_value is None
    assert empty["mention_rate"].data_status == "unavailable"
    assert empty["mention_rate"].quality.organic_answer_count == 0
    assert empty["mention_rate"].quality.brand_directed_answer_count == 1

    # 「主题乐园」有自然分母但目标从未被提及 → 平均排名 null，不得把未提及当作 0 名
    no_rank = _target_rows(cells, (seed.keywords["主题乐园"].id,), seed.target_key)
    assert no_rank["mention_rate"].denominator == Decimal("1")
    assert no_rank["mention_rate"].numerator == Decimal("0")
    assert no_rank["average_rank"].numerator is None
    assert no_rank["average_rank"].denominator is None
    assert no_rank["average_rank"].metric_value is None


def _period_run(
    seed: OrganicFilterScope,
    *,
    run_no: str,
    completed_at: datetime,
    answers: tuple[tuple[str, int | None, int | None], ...],
) -> MonitorRun:
    """新增一个 Run 及其回答（Prompt 键、目标名次、竞品名次）；None 表示未被提及。"""
    run = _eligible_run(
        seed.db,
        project=seed.project,
        prompt_set=seed.prompt_set,
        platform_codes=["qwen"],
        run_no=run_no,
        completed_at=completed_at,
    )
    scopes_by_role = {
        row.brand_role: row
        for row in brand_facts_repo.freeze_run_brand_scope(seed.db, run)
    }
    for prompt_key, target_rank, competitor_rank in answers:
        _add_answer(
            seed.db,
            project=seed.project,
            run=run,
            prompt=seed.prompts[prompt_key],
            platform_code="qwen",
            scopes_by_role=scopes_by_role,
            target_rank=target_rank,
            competitor_rank=competitor_rank,
        )
    seed.db.commit()
    return run


def _period_scope(seed: OrganicFilterScope, *, end_day: date) -> Any:
    """覆盖 fixture 自然日到 ``end_day`` 的合并窗口 scope（已附加品牌比较范围）。"""
    return attach_brand_comparison_scope(
        seed.db,
        resolve_observation_scope(
            seed.db,
            ObservationScopeRequest(
                project_id=seed.project.id,
                start_at=datetime.combine(_TREND_DAY, datetime.min.time()),
                end_at=datetime.combine(end_day, datetime.max.time()),
            ),
        ),
    )


def _period_rows(cells, member_key: str, *, period: str) -> dict[str, Any]:
    """周期单元格行：外层键与日口径一致（分组维度），周期在 ``group_key[0]``。"""
    return {
        aggregate.metric_code: aggregate
        for aggregate in cells.get((), [])
        if aggregate.group_key[0] == period and aggregate.group_key[-1] == member_key
    }


def _seed_two_period_runs(seed: OrganicFilterScope) -> tuple[MonitorRun, MonitorRun]:
    """当前期两个自然日：8-10 只有 1 条自然回答且被提及，8-11 有 3 条均未被提及。

    自然分母不等（1 与 3），池化提及率 1/4 与「每日比率的平均」0.5 必然不同值。
    """
    day_a = _period_run(
        seed,
        run_no="T3-PERIOD-A",
        completed_at=datetime(2026, 8, 10, 10, 0, 0),
        answers=(("kw1_a", 1, 2),),
    )
    day_b = _period_run(
        seed,
        run_no="T3-PERIOD-B",
        completed_at=datetime(2026, 8, 11, 10, 0, 0),
        answers=(("kw1_a", None, None), ("kw1_b", None, None), ("kw2_a", None, None)),
    )
    return day_a, day_b


def test_period_filter_aggregate_matches_dashboard_for_same_window(organic_filter_scope):
    """同一窗口全部 Run 归入一个周期桶时，与数据大盘整段聚合逐字段同值。

    周期聚合必须是「跨日分子分母求和后重算」：三个自然日的自然分母分别为
    3 / 1 / 3，池化提及率为 2/7；按「每日比率的平均」则是
    (1/3 + 1/1 + 0/3) / 3 ≈ 0.444，两者不可互换。
    """
    seed = organic_filter_scope
    day_a, day_b = _seed_two_period_runs(seed)
    scope = _period_scope(seed, end_day=date(2026, 8, 11))
    codes = [code for code in _TREND_EIGHT_CODES if code != "comprehensive_rank"]

    dashboard = aggregate_brand_metrics(seed.db, scope, codes, ())
    cells = aggregate_brand_metrics_by_period_filters(
        seed.db,
        scope,
        _TREND_EIGHT_CODES,
        group_by=(),
        period_of_run={
            seed.run.id: "current",
            day_a.id: "current",
            day_b.id: "current",
        },
    )
    rows = _period_rows(cells, seed.target_key, period="current")

    for code in codes:
        expected = dashboard[f"{code}:{seed.target_key}"]
        assert rows[code].metric_value == expected.metric_value, code
        assert rows[code].numerator == expected.numerator, code
        assert rows[code].denominator == expected.denominator, code
    # 池化 2/7（8-03 提及 1 条 + 8-10 提及 1 条），而不是 0.444（按日均值）
    assert rows["mention_rate"].numerator == Decimal("2")
    assert rows["mention_rate"].denominator == Decimal("7")
    assert rows["mention_rate"].metric_value == Decimal("2") / Decimal("7")
    # 质量计数同样按周期求和：7 条自然 + 2 条品牌导向
    assert rows["mention_rate"].quality.organic_answer_count == 7
    assert rows["mention_rate"].quality.brand_directed_answer_count == 2
    assert rows["mention_rate"].quality.valid_answer_count == 9


def test_period_filter_aggregate_splits_periods_and_recomputes_rank(organic_filter_scope):
    """本期与对比期各自成桶：值、综合排名与 SOV 都按各自周期重算，不做跨期合并。"""
    seed = organic_filter_scope
    day_a, day_b = _seed_two_period_runs(seed)
    scope = _period_scope(seed, end_day=date(2026, 8, 11))

    cells = aggregate_brand_metrics_by_period_filters(
        seed.db,
        scope,
        _TREND_EIGHT_CODES,
        group_by=(),
        period_of_run={
            seed.run.id: "previous",
            day_a.id: "current",
            day_b.id: "current",
        },
    )
    current = _period_rows(cells, seed.target_key, period="current")
    previous = _period_rows(cells, seed.target_key, period="previous")
    competitor_now = _period_rows(
        cells, configured_metric_key(seed.competitor_brand.id), period="current"
    )
    periods = {
        aggregate.group_key[0]
        for aggregates in cells.values()
        for aggregate in aggregates
    }
    assert periods == {"previous", "current"}
    # 对比期（fixture 自然日）目标 1/3、竞品 2/3；当前期两者都只有 1/4
    assert previous["mention_rate"].metric_value == Decimal("1") / Decimal("3")
    assert current["mention_rate"].metric_value == Decimal("1") / Decimal("4")
    assert current["share_of_voice"].metric_value == Decimal("1") / Decimal("2")
    # 综合排名：对比期目标综合排名第 2，当前期两者同分同位次时目标按平均排名居首
    assert previous["comprehensive_rank"].metric_value == Decimal("2")
    assert current["comprehensive_rank"].metric_value == Decimal("1")
    assert competitor_now["comprehensive_rank"].metric_value == Decimal("2")


def test_period_filter_aggregate_groups_by_dimensions(organic_filter_scope):
    """周期桶与分组维度叠加：外层键为维度值，周期在 ``group_key[0]``。"""
    seed = organic_filter_scope
    day_a, day_b = _seed_two_period_runs(seed)
    scope = _period_scope(seed, end_day=date(2026, 8, 11))

    cells = aggregate_brand_metrics_by_period_filters(
        seed.db,
        scope,
        ("mention_rate",),
        group_by=("core_keyword_id",),
        period_of_run={
            seed.run.id: "previous",
            day_a.id: "current",
            day_b.id: "current",
        },
    )

    def _rows(keyword_id: int, period: str) -> dict[str, Any]:
        return {
            aggregate.metric_code: aggregate
            for aggregate in cells.get((keyword_id,), [])
            if aggregate.group_key[0] == period
            and aggregate.group_key[-1] == seed.target_key
        }

    kw1 = seed.keywords["文旅演艺"].id
    kw2 = seed.keywords["主题乐园"].id
    kw3 = seed.keywords["品牌问答"].id

    # 当前期「文旅演艺」：8-10 一条被提及 + 8-11 两条未被提及 → 1/3
    assert _rows(kw1, "current")["mention_rate"].denominator == Decimal("3")
    assert _rows(kw1, "current")["mention_rate"].numerator == Decimal("1")
    assert _rows(kw1, "current")["mention_rate"].metric_value == (
        Decimal("1") / Decimal("3")
    )
    # 对比期「文旅演艺」：k1a 提及、k1b 未提及 → 1/2；两期各自成桶不互相污染
    assert _rows(kw1, "previous")["mention_rate"].metric_value == (
        Decimal("1") / Decimal("2")
    )
    assert _rows(kw1, "previous")["mention_rate"].denominator == Decimal("2")
    # 当前期「主题乐园」：8-11 的 1 条未提及 → 0/1，不是 null
    assert _rows(kw2, "current")["mention_rate"].denominator == Decimal("1")
    assert _rows(kw2, "current")["mention_rate"].numerator == Decimal("0")
    # 「品牌问答」只有品牌导向样本：对比期仍有单元格但自然分母 0 → null（不补 0）
    assert _rows(kw3, "previous")["mention_rate"].metric_value is None
    assert _rows(kw3, "previous")["mention_rate"].denominator is None
    # 当前期两个 Run 完全没有该核心词的观测：不产出本期单元格，也不补 0 行
    assert not [
        aggregate
        for aggregate in cells.get((kw3,), [])
        if aggregate.group_key[0] == "current"
    ]


def test_period_filter_aggregate_query_count_and_fail_fast(organic_filter_scope):
    """固定三段查询；scope 内的 Run 未给出周期归属时显式失败，不静默少算。"""
    seed = organic_filter_scope
    day_a, day_b = _seed_two_period_runs(seed)
    scope = _period_scope(seed, end_day=date(2026, 8, 11))
    period_of_run = {
        seed.run.id: "previous",
        day_a.id: "current",
        day_b.id: "current",
    }

    statements = _count_statements(
        seed.db,
        lambda: aggregate_brand_metrics_by_period_filters(
            seed.db,
            scope,
            _TREND_EIGHT_CODES,
            group_by=("core_keyword_id", "platform_code"),
            period_of_run=period_of_run,
        ),
    )
    # 每成员分母集合 + 成员统计 + 每单元格质量；不随维度与周期数增长
    assert statements == 3

    with pytest.raises(ValueError, match="missing run ids"):
        aggregate_brand_metrics_by_period_filters(
            seed.db,
            scope,
            _TREND_EIGHT_CODES,
            group_by=(),
            period_of_run={seed.run.id: "previous"},
        )


def test_comprehensive_rank_ranks_frozen_member_set(organic_filter_scope):
    """综合排名在同一筛选组内对目标品牌与冻结竞品集合排名，而不是单行排序。"""
    seed = organic_filter_scope
    cells = aggregate_brand_metrics_by_day_filters(
        seed.db, seed.scope, _TREND_EIGHT_CODES, group_by=()
    )
    rows = _target_rows(cells, (), seed.target_key)
    competitor_rows = _target_rows(
        cells, (), configured_metric_key(seed.competitor_brand.id)
    )

    # 目标：1 次提及 / 3 个自然样本、排名 1 → score 1/3、coverage 1/3
    # 竞品：2 次提及 / 3 个自然样本、排名 1、1 → score (1+1)/3、coverage 2/3
    assert rows["comprehensive_rank"].metric_value == Decimal("2")
    assert competitor_rows["comprehensive_rank"].metric_value == Decimal("1")
    assert rows["comprehensive_rank"].numerator is None
    assert rows["comprehensive_rank"].denominator is None


def test_filtered_aggregation_query_count_does_not_grow_with_dimensions(
    organic_filter_scope,
):
    """查询数由固定聚合阶段决定，不随核心词 × 平台 × 指标数 × 日期数增长。"""
    seed = organic_filter_scope
    group_by = ("core_keyword_id", "platform_code")

    def _run(scope, codes) -> int:
        return _count_statements(
            seed.db,
            lambda: aggregate_brand_metrics_by_day_filters(
                seed.db, scope, codes, group_by=group_by
            ),
        )

    baseline = _run(seed.scope, _TREND_EIGHT_CODES)
    # 指标数不改变查询次数（同一次调用内的聚合形状固定）
    assert _run(seed.scope, ("mention_rate",)) == baseline

    # 追加核心词、平台、Prompt 与第二个自然日
    extra_keyword = CoreKeyword(
        project_id=seed.project.id, keyword="新增核心词", enabled=True
    )
    seed.db.add(extra_keyword)
    seed.db.flush()
    seed.db.add(
        AIPlatform(
            platform_code="deepseek",
            platform_name="DeepSeek",
            adapter_type="openai_compatible",
            enabled=True,
        )
    )
    seed.db.flush()
    extra_prompt = _prompt(
        seed.db,
        prompt_set_id=seed.prompt_set.id,
        code="k9a",
        text="新增核心词推荐",
        core_keyword_id=extra_keyword.id,
    )
    second_run = _eligible_run(
        seed.db,
        project=seed.project,
        prompt_set=seed.prompt_set,
        platform_codes=["deepseek"],
        run_no="T3-ORGANIC-2",
        completed_at=datetime(2026, 8, 4, 10, 0, 0),
    )
    second_scopes = {
        row.brand_role: row
        for row in brand_facts_repo.freeze_run_brand_scope(seed.db, second_run)
    }
    _add_answer(
        seed.db,
        project=seed.project,
        run=second_run,
        prompt=extra_prompt,
        platform_code="deepseek",
        scopes_by_role=second_scopes,
        target_rank=1,
        competitor_rank=2,
    )
    seed.db.commit()

    wide_scope = resolve_observation_scope(
        seed.db,
        ObservationScopeRequest(
            project_id=seed.project.id,
            start_at=datetime(2026, 8, 3, 0, 0, 0),
            end_at=datetime(2026, 8, 4, 23, 59, 59),
        ),
    )
    wide_scope = attach_brand_comparison_scope(seed.db, wide_scope)
    assert len(wide_scope.eligible.run_ids) == 2

    grown = _run(wide_scope, _TREND_EIGHT_CODES)
    assert grown == baseline
    # 固定三段：每成员分母集合 + 成员统计 + 每单元格质量；不随维度增长
    assert grown == 3


def test_aggregate_metrics_raises_when_brand_success_missing_target(golden_scope):
    """Integrity error: brand analyzer success without target fact must not map to unavailable."""
    db = golden_scope.db
    run = golden_scope.day_runs[1]
    roles = golden_scope.scopes_by_run_role[run.id]
    # Reuse an existing directed valid observation on run_b / prompt 0
    obs = db.execute(
        select(Observation).where(
            Observation.run_id == run.id,
            Observation.prompt_id == golden_scope.prompts[0].id,
            Observation.contains_brand.is_(True),
            Observation.is_valid.is_(True),
        )
    ).scalar_one()
    brand_state = db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_id == obs.id,
            ObservationAnalysisState.analyzer_code == "brand",
        )
    ).scalar_one()
    brand_state.status = "success"
    for brand_row in list(
        db.execute(
            select(ObservationBrand).where(ObservationBrand.observation_id == obs.id)
        )
        .scalars()
        .all()
    ):
        db.delete(brand_row)
    # Keep competitor-less / target-less facts; assert scope still has brand success
    assert roles["target"] is not None
    db.flush()

    with pytest.raises(ValueError, match="missing target fact"):
        aggregate_metrics(
            db,
            golden_scope.full_scope,
            ["sentiment_unavailable_rate"],
            (),
        )


# --- Sentiment presence: target-brand-mentioned sample pool ---


@dataclass
class SentimentEngineScope:
    db: Any
    project: MonitorProject
    target_brand: Brand
    competitor_brand: Brand
    prompts: list[Prompt]
    runs: list[MonitorRun]
    scopes_by_run: dict[int, dict[str, RunBrandScope]]


def _seed_sentiment_engine_scope(
    db,
    session_factory,
    *,
    run_count: int = 1,
    prompt_count: int = 6,
) -> SentimentEngineScope:
    ensure_fact_tables(db)
    init_segment_ids(session_factory)

    project = MonitorProject(
        project_name="metric-engine-mentioned-sentiment",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="杭州宋城",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乐园",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="mentioned-sentiment",
        version_no="v1",
        status="active",
        prompt_count=prompt_count,
    )
    db.add(prompt_set)
    db.flush()

    prompts = [
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"m{index + 1:02d}",
            prompt_text=f"自然推荐问题 {index + 1}",
            contains_brand=False,
            enabled=True,
            sort_order=index,
        )
        for index in range(prompt_count)
    ]
    db.add_all(prompts)
    db.flush()

    platform = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == "qwen")
    ).scalar_one_or_none()
    if platform is None:
        platform = AIPlatform(
            platform_code="qwen",
            platform_name="通义",
            adapter_type="openai_compatible",
            enabled=True,
        )
        db.add(platform)
        db.flush()

    day = datetime(2026, 7, 11, 10, 0, 0)
    runs: list[MonitorRun] = []
    scopes_by_run: dict[int, dict[str, RunBrandScope]] = {}
    for index in range(run_count):
        run = _eligible_run(
            db,
            project=project,
            prompt_set=prompt_set,
            platform_codes=["qwen"],
            run_no=f"SENT-{project.id}-{index + 1}",
            completed_at=day.replace(minute=index + 1),
        )
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        scopes_by_run[run.id] = {scope.brand_role: scope for scope in scopes}
        runs.append(run)
    db.flush()
    return SentimentEngineScope(
        db=db,
        project=project,
        target_brand=target,
        competitor_brand=competitor,
        prompts=prompts,
        runs=runs,
        scopes_by_run=scopes_by_run,
    )


def _add_presence_obs(
    ctx: SentimentEngineScope,
    *,
    prompt: int = 0,
    platform_code: str = "qwen",
    run_index: int = 0,
    status: str = "success",
    is_valid: bool = True,
    contains_brand: bool = False,
    brand_status: str | None = "success",
    mentioned: bool | None = True,
    sentiment_label: str | None = None,
    sentiment_status: str | None = None,
    mention_count: int = 1,
    competitor_mentioned: bool = False,
) -> Observation:
    run = ctx.runs[run_index]
    obs = _add_obs(
        ctx.db,
        project_id=ctx.project.id,
        run_id=run.id,
        prompt_id=ctx.prompts[prompt].id,
        platform_code=platform_code,
        status=status,
        is_valid=is_valid,
        contains_brand=contains_brand,
        text=f"mentioned-{prompt}-{run_index}-{platform_code}",
    )
    if status != "success" or not is_valid or brand_status is None:
        return obs
    _brand_state(ctx.db, obs.id, brand_status)
    if brand_status != "success":
        return obs

    roles = ctx.scopes_by_run[run.id]
    if mentioned is not None:
        target_fact = _obs_brand(
            ctx.db,
            observation_id=obs.id,
            scope=roles["target"],
            is_mentioned=mentioned,
            mention_count=mention_count if mentioned else 0,
            sentiment_label=sentiment_label,
        )
        if mentioned and sentiment_status is not None:
            _sentiment_state(
                ctx.db,
                observation_id=obs.id,
                observation_brand_id=target_fact.id,
                status=sentiment_status,
            )
    if competitor_mentioned:
        _obs_brand(
            ctx.db,
            observation_id=obs.id,
            scope=roles["competitor"],
            is_mentioned=True,
            mention_count=1,
        )
    return obs


def _presence_day_scope(ctx: SentimentEngineScope, **overrides):
    params: dict[str, Any] = {
        "project_id": ctx.project.id,
        "start_at": datetime(2026, 7, 11, 0, 0, 0),
        "end_at": datetime(2026, 7, 11, 23, 59, 59),
    }
    params.update(overrides)
    return resolve_observation_scope(
        ctx.db, ObservationScopeRequest(**params)
    )


_ALL_SENTIMENT_CODES = [
    "sentiment_positive_presence_rate",
    "sentiment_negative_presence_rate",
    "sentiment_positive_only_rate",
    "sentiment_neutral_rate",
    "sentiment_negative_only_rate",
    "sentiment_mixed_rate",
    "brand_not_mentioned_rate",
    "sentiment_unavailable_rate",
]


def _presence_aggregates(ctx: SentimentEngineScope, scope) -> dict[str, Any]:
    results = aggregate_metrics(ctx.db, scope, _ALL_SENTIMENT_CODES, ())
    return {item.metric_code: item for item in results}


def test_sentiment_presence_uses_target_brand_mentioned_pool(db, session_factory):
    """自然问题回答只要实际提及目标品牌，就进入新 presence 样本池。"""
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(
        ctx, prompt=1, sentiment_label="negative", sentiment_status="success"
    )
    _add_presence_obs(
        ctx, prompt=2, sentiment_label="mixed", sentiment_status="success"
    )
    _add_presence_obs(
        ctx, prompt=3, sentiment_label="neutral", sentiment_status="success"
    )
    _add_presence_obs(ctx, prompt=4, sentiment_status="failed")
    _add_presence_obs(ctx, prompt=5, mentioned=False)
    db.flush()

    rows = _presence_aggregates(ctx, _presence_day_scope(ctx))

    positive = rows["sentiment_positive_presence_rate"]
    negative = rows["sentiment_negative_presence_rate"]
    assert positive.numerator == Decimal("2")
    assert negative.numerator == Decimal("2")
    assert positive.denominator == Decimal("5")
    assert negative.denominator == Decimal("5")
    assert positive.metric_value == Decimal("0.4")
    assert negative.metric_value == Decimal("0.4")
    assert positive.data_status == "incomplete"
    assert negative.data_status == "incomplete"
    assert positive.sentiment_sample_stats.mentioned_answer_count == 5
    assert positive.sentiment_sample_stats.analyzed_answer_count == 4
    assert positive.sentiment_sample_stats.unavailable_answer_count == 1
    assert positive.sentiment_sample_stats == negative.sentiment_sample_stats
    assert positive.quality.analyzer_coverage["sentiment"] == Decimal("0.8")

    # 六类 outcome 仍以品牌导向回答为分母，自然回答不得污染诊断分布。
    six_outcome = rows["sentiment_positive_only_rate"]
    assert six_outcome.denominator is None
    assert six_outcome.numerator == Decimal("0")
    assert six_outcome.metric_value is None
    assert six_outcome.data_status == "unavailable"
    assert six_outcome.sentiment_sample_stats is None
    for code in _ALL_SENTIMENT_CODES[2:]:
        assert rows[code].sentiment_sample_stats is None


def test_sentiment_presence_mixed_counts_both_and_dedups_repeated_mentions(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx,
        prompt=0,
        sentiment_label="mixed",
        sentiment_status="success",
        mention_count=99,
    )
    _add_presence_obs(
        ctx, prompt=1, sentiment_label="positive", sentiment_status="success"
    )
    db.flush()

    rows = _presence_aggregates(ctx, _presence_day_scope(ctx))
    positive = rows["sentiment_positive_presence_rate"]
    negative = rows["sentiment_negative_presence_rate"]

    assert positive.numerator == Decimal("2")
    assert negative.numerator == Decimal("1")
    assert positive.denominator == Decimal("2")
    assert negative.denominator == Decimal("2")
    assert positive.metric_value == Decimal("1")
    assert negative.metric_value == Decimal("0.5")
    assert positive.sentiment_sample_stats.mentioned_answer_count == 2


def test_sentiment_presence_keeps_exact_counts_when_partially_analyzed(
    db, session_factory
):
    """D=3、K=1：计数必须来自原始整数，不能由覆盖率反推。"""
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(ctx, prompt=1, sentiment_status="failed")
    _add_presence_obs(ctx, prompt=2, sentiment_status=None)
    db.flush()

    rows = _presence_aggregates(ctx, _presence_day_scope(ctx))
    positive = rows["sentiment_positive_presence_rate"]
    negative = rows["sentiment_negative_presence_rate"]

    assert positive.denominator == Decimal("3")
    assert positive.numerator == Decimal("1")
    assert positive.metric_value == Decimal("1") / Decimal("3")
    assert positive.sentiment_sample_stats.mentioned_answer_count == 3
    assert positive.sentiment_sample_stats.analyzed_answer_count == 1
    assert positive.sentiment_sample_stats.unavailable_answer_count == 2
    assert positive.quality.analyzer_coverage["sentiment"] == (
        Decimal("1") / Decimal("3")
    )
    assert negative.numerator == Decimal("0")
    assert negative.metric_value == Decimal("0")
    assert positive.data_status == "incomplete"


def test_sentiment_presence_all_unavailable_differs_from_all_neutral(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(ctx, prompt=0, sentiment_status="failed")
    _add_presence_obs(ctx, prompt=1, sentiment_status=None)
    _add_presence_obs(ctx, prompt=2, sentiment_status="failed")
    db.flush()

    unavailable_rows = _presence_aggregates(ctx, _presence_day_scope(ctx))
    positive = unavailable_rows["sentiment_positive_presence_rate"]
    assert positive.denominator == Decimal("3")
    assert positive.numerator == Decimal("0")
    assert positive.metric_value is None
    assert positive.data_status == "unavailable"
    assert positive.sentiment_sample_stats.mentioned_answer_count == 3
    assert positive.sentiment_sample_stats.analyzed_answer_count == 0
    assert positive.sentiment_sample_stats.unavailable_answer_count == 3
    assert positive.quality.analyzer_coverage["sentiment"] == Decimal("0")

    ctx_2 = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx_2, prompt=0, sentiment_label="neutral", sentiment_status="success"
    )
    _add_presence_obs(
        ctx_2, prompt=1, sentiment_label="neutral", sentiment_status="success"
    )
    db.flush()

    neutral_rows = _presence_aggregates(ctx_2, _presence_day_scope(ctx_2))
    neutral_positive = neutral_rows["sentiment_positive_presence_rate"]
    neutral_negative = neutral_rows["sentiment_negative_presence_rate"]
    assert neutral_positive.denominator == Decimal("2")
    assert neutral_positive.numerator == Decimal("0")
    assert neutral_positive.metric_value == Decimal("0")
    assert neutral_negative.metric_value == Decimal("0")
    assert neutral_positive.data_status == "complete"
    assert neutral_positive.quality.analyzer_coverage["sentiment"] == Decimal("1")


def test_sentiment_presence_zero_mentions_carries_zero_stats(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(ctx, prompt=0, mentioned=False, competitor_mentioned=True)
    _add_presence_obs(ctx, prompt=1, brand_status="failed")
    _add_presence_obs(ctx, prompt=2, status="failed", brand_status=None)
    # 失败/无效回答即使留有品牌事实也不能进入新样本池，更不能触发完整性哨兵。
    invalid_obs = _add_presence_obs(ctx, prompt=3, is_valid=False)
    _brand_state(db, invalid_obs.id, "success")
    _obs_brand(
        db,
        observation_id=invalid_obs.id,
        scope=ctx.scopes_by_run[ctx.runs[0].id]["target"],
        is_mentioned=True,
        sentiment_label="positive",
    )
    failed_obs = _add_presence_obs(ctx, prompt=4, status="failed")
    _brand_state(db, failed_obs.id, "success")
    _obs_brand(
        db,
        observation_id=failed_obs.id,
        scope=ctx.scopes_by_run[ctx.runs[0].id]["target"],
        is_mentioned=True,
        sentiment_label="positive",
    )
    db.flush()

    rows = _presence_aggregates(ctx, _presence_day_scope(ctx))
    positive = rows["sentiment_positive_presence_rate"]
    negative = rows["sentiment_negative_presence_rate"]
    for row in (positive, negative):
        assert row.numerator == Decimal("0")
        assert row.denominator is None
        assert row.metric_value is None
        assert row.data_status == "unavailable"
        assert row.sentiment_sample_stats.mentioned_answer_count == 0
        assert row.sentiment_sample_stats.analyzed_answer_count == 0
        assert row.sentiment_sample_stats.unavailable_answer_count == 0
        assert row.quality.analyzer_coverage["sentiment"] is None


def test_sentiment_presence_brand_failure_does_not_enter_denominator(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(ctx, prompt=1, brand_status="failed")
    db.flush()

    rows = _presence_aggregates(ctx, _presence_day_scope(ctx))
    positive = rows["sentiment_positive_presence_rate"]
    assert positive.sentiment_sample_stats.mentioned_answer_count == 1
    assert positive.sentiment_sample_stats.analyzed_answer_count == 1
    assert positive.metric_value == Decimal("1")
    assert positive.data_status == "incomplete"
    assert positive.quality.analyzer_coverage["brand"] == Decimal("0.5")


def test_sentiment_presence_complete_requires_full_brand_coverage(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(ctx, prompt=1, mentioned=False)
    db.flush()

    rows = _presence_aggregates(ctx, _presence_day_scope(ctx))
    positive = rows["sentiment_positive_presence_rate"]
    assert positive.sentiment_sample_stats.mentioned_answer_count == 1
    assert positive.sentiment_sample_stats.analyzed_answer_count == 1
    assert positive.quality.analyzer_coverage["brand"] == Decimal("1")
    assert positive.data_status == "complete"


def test_sentiment_presence_integrity_missing_target_fact_raises(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(ctx, prompt=0, mentioned=None)
    db.flush()

    with pytest.raises(ValueError, match="missing target fact"):
        aggregate_metrics(
            ctx.db,
            _presence_day_scope(ctx),
            ["sentiment_positive_presence_rate"],
            (),
        )


def test_sentiment_presence_integrity_bad_label_raises(db, session_factory):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="angry", sentiment_status="success"
    )
    db.flush()

    with pytest.raises(ValueError, match="unsupported target sentiment label"):
        aggregate_metrics(
            ctx.db,
            _presence_day_scope(ctx),
            ["sentiment_positive_presence_rate"],
            (),
        )


def test_sentiment_presence_mixed_request_keeps_pools_isolated(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(
        ctx, prompt=1, sentiment_label="negative", sentiment_status="success"
    )
    _add_presence_obs(ctx, prompt=2, sentiment_status="failed")
    # 品牌导向样本只进入六类诊断分母。
    _add_presence_obs(
        ctx,
        prompt=3,
        contains_brand=True,
        sentiment_label="positive",
        sentiment_status="success",
    )
    _add_presence_obs(ctx, prompt=4, contains_brand=True, mentioned=False)
    db.flush()

    scope = _presence_day_scope(ctx)
    mixed = _presence_aggregates(ctx, scope)
    presence_only = aggregate_metrics(
        ctx.db,
        scope,
        [
            "sentiment_positive_presence_rate",
            "sentiment_negative_presence_rate",
        ],
        (),
    )
    presence_only_rows = {item.metric_code: item for item in presence_only}

    for code in (
        "sentiment_positive_presence_rate",
        "sentiment_negative_presence_rate",
    ):
        assert mixed[code].numerator == presence_only_rows[code].numerator
        assert mixed[code].denominator == presence_only_rows[code].denominator
        assert mixed[code].sentiment_sample_stats == (
            presence_only_rows[code].sentiment_sample_stats
        )
        assert (
            mixed[code].sentiment_sample_stats.mentioned_answer_count == 4
        )
        assert mixed[code].data_status == presence_only_rows[code].data_status
    assert mixed["sentiment_positive_presence_rate"].numerator == Decimal("2")
    assert mixed["sentiment_negative_presence_rate"].numerator == Decimal("1")

    assert mixed["sentiment_positive_only_rate"].denominator == Decimal("2")
    assert mixed["brand_not_mentioned_rate"].denominator == Decimal("2")
    assert mixed["brand_not_mentioned_rate"].numerator == Decimal("1")
    assert mixed["sentiment_positive_only_rate"].sentiment_sample_stats is None


def test_sentiment_presence_pools_multiple_runs_and_platforms_before_division(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory, run_count=2)
    # Run 1 / qwen: prompt 0 positive, prompt 1 negative → 2 answers, P=1,N=1.
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(
        ctx, prompt=1, sentiment_label="negative", sentiment_status="success"
    )
    # Run 2 / doubao: prompt 0 neutral, prompt 1 failed → 2 answers, P=N=0.
    _add_presence_obs(
        ctx,
        prompt=0,
        platform_code="doubao",
        run_index=1,
        sentiment_label="neutral",
        sentiment_status="success",
    )
    _add_presence_obs(
        ctx, prompt=1, platform_code="doubao", run_index=1, sentiment_status="failed"
    )
    db.flush()

    full_scope = _presence_day_scope(ctx)
    rows = _presence_aggregates(ctx, full_scope)
    positive = rows["sentiment_positive_presence_rate"]
    negative = rows["sentiment_negative_presence_rate"]
    # 池化计数：1/4；不是两次 Run 比率的平均。
    assert positive.denominator == Decimal("4")
    assert positive.numerator == Decimal("1")
    assert positive.metric_value == Decimal("0.25")
    assert negative.numerator == Decimal("1")
    assert negative.metric_value == Decimal("0.25")
    assert positive.sentiment_sample_stats.mentioned_answer_count == 4
    assert positive.sentiment_sample_stats.analyzed_answer_count == 3
    assert positive.sentiment_sample_stats.unavailable_answer_count == 1

    qwen_scope = _presence_day_scope(ctx, platform_codes=["qwen"])
    qwen_rows = _presence_aggregates(ctx, qwen_scope)
    assert qwen_rows["sentiment_positive_presence_rate"].denominator == Decimal("2")
    assert qwen_rows["sentiment_positive_presence_rate"].metric_value == Decimal(
        "0.5"
    )

    prompt_scope = _presence_day_scope(ctx, prompt_ids=[ctx.prompts[0].id])
    prompt_rows = _presence_aggregates(ctx, prompt_scope)
    prompt_positive = prompt_rows["sentiment_positive_presence_rate"]
    assert prompt_positive.denominator == Decimal("2")
    assert prompt_positive.numerator == Decimal("1")
    assert prompt_positive.metric_value == Decimal("0.5")
    assert prompt_rows["sentiment_negative_presence_rate"].numerator == Decimal("0")

    run_scope = _presence_day_scope(ctx, run_id=ctx.runs[1].id)
    run_rows = _presence_aggregates(ctx, run_scope)
    run_positive = run_rows["sentiment_positive_presence_rate"]
    assert run_positive.denominator == Decimal("2")
    assert run_positive.metric_value == Decimal("0")
    assert run_positive.sentiment_sample_stats.mentioned_answer_count == 2
    assert run_positive.sentiment_sample_stats.analyzed_answer_count == 1
    assert run_positive.data_status == "incomplete"


def test_sentiment_presence_grouped_by_platform_keeps_per_group_stats(
    db, session_factory
):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    _add_presence_obs(
        ctx, prompt=0, sentiment_label="positive", sentiment_status="success"
    )
    _add_presence_obs(
        ctx,
        prompt=1,
        platform_code="doubao",
        sentiment_label="negative",
        sentiment_status="success",
    )
    _add_presence_obs(ctx, prompt=2, platform_code="doubao", sentiment_status="failed")
    db.flush()

    results = aggregate_metrics(
        ctx.db,
        _presence_day_scope(ctx),
        [
            "sentiment_positive_presence_rate",
            "sentiment_negative_presence_rate",
        ],
        ("platform_code",),
    )
    by_key = {(item.metric_code, item.group_key): item for item in results}
    qwen_positive = by_key[("sentiment_positive_presence_rate", ("qwen",))]
    doubao_positive = by_key[("sentiment_positive_presence_rate", ("doubao",))]
    doubao_negative = by_key[("sentiment_negative_presence_rate", ("doubao",))]
    assert qwen_positive.sentiment_sample_stats.mentioned_answer_count == 1
    assert qwen_positive.sentiment_sample_stats.analyzed_answer_count == 1
    assert doubao_positive.sentiment_sample_stats.mentioned_answer_count == 2
    assert doubao_positive.sentiment_sample_stats.analyzed_answer_count == 1
    assert doubao_positive.sentiment_sample_stats.unavailable_answer_count == 1
    # 负面标签 1 条 / 提及分母 2（情感失败仍保留在 D）。
    assert doubao_negative.numerator == Decimal("1")
    assert doubao_negative.denominator == Decimal("2")
    assert doubao_negative.metric_value == Decimal("0.5")
    assert doubao_positive.data_status == "incomplete"


def test_sentiment_presence_empty_scope_returns_zero_stats(db, session_factory):
    ctx = _seed_sentiment_engine_scope(db, session_factory)
    empty_scope = _presence_day_scope(
        ctx,
        start_at=datetime(2026, 7, 20, 0, 0, 0),
        end_at=datetime(2026, 7, 20, 23, 59, 59),
    )
    results = aggregate_metrics(
        ctx.db,
        empty_scope,
        [
            "sentiment_positive_presence_rate",
            "sentiment_negative_presence_rate",
        ],
        (),
    )
    rows = {item.metric_code: item for item in results}
    for row in rows.values():
        assert row.data_status == "unavailable"
        assert row.denominator is None
        assert row.sentiment_sample_stats.mentioned_answer_count == 0
        assert row.sentiment_sample_stats.analyzed_answer_count == 0
        assert row.sentiment_sample_stats.unavailable_answer_count == 0
