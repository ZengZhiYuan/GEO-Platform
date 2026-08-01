"""Task 11: unified Metric Engine — golden口径 / quality / SOV / sentiment / merge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, MonitorRun, Prompt, PromptSet
from sqlalchemy import select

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
from app.geo_monitoring.services.metric_engine import (
    aggregate_brand_metrics,
    aggregate_metrics,
    classify_target_sentiment_outcome,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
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
        brand_scope_version="bs-v1",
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
        brand_scope_version="bs-v1",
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
    assert rows["sentiment_positive_presence_rate"].metric_value == Decimal("0.4")
    assert rows["sentiment_negative_presence_rate"].metric_value == Decimal("0.4")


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
