"""Unified Metric Engine over ObservationScope + Metric Registry."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.analysis.brands import rank_value_for_position
from app.geo_monitoring.analysis.metric_registry import (
    METRIC_DEFINITIONS,
    MetricDefinition,
)
from app.geo_monitoring.observation_models import (
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.observation_scope import ObservationScope

SentimentOutcome = Literal[
    "positive",
    "neutral",
    "negative",
    "mixed",
    "not_mentioned",
    "unavailable",
]

DataStatus = Literal["complete", "incomplete", "unavailable"]


@dataclass(frozen=True)
class MetricQuality:
    expected_count: int
    collected_answer_count: int
    valid_answer_count: int
    organic_answer_count: int
    brand_directed_answer_count: int
    collection_completeness_rate: Decimal | None
    answer_validity_rate: Decimal | None
    usable_answer_rate: Decimal | None
    analyzer_coverage: Mapping[str, Decimal | None]


@dataclass(frozen=True)
class MetricAggregate:
    metric_code: str
    metric_version: int
    group_key: tuple[object, ...]
    numerator: Decimal | None
    denominator: Decimal | None
    metric_value: Decimal | None
    data_status: DataStatus
    quality: MetricQuality


def classify_target_sentiment_outcome(
    target: ObservationBrand | None,
    brand_state: ObservationAnalysisState,
    sentiment_state: ObservationAnalysisState | None,
) -> SentimentOutcome:
    if brand_state.status != "success":
        return "unavailable"
    if target is None:
        raise ValueError("successful brand analysis is missing target fact")
    if not target.is_mentioned:
        return "not_mentioned"
    if (
        sentiment_state is None
        or sentiment_state.status != "success"
        or target.sentiment_label is None
    ):
        return "unavailable"
    if target.sentiment_label not in {"positive", "neutral", "negative", "mixed"}:
        raise ValueError("unsupported target sentiment label")
    return cast(SentimentOutcome, target.sentiment_label)


def aggregate_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> MetricAggregate | list[MetricAggregate]:
    ctx = _load_context(db, scope)
    results: list[MetricAggregate] = []
    for code in metric_codes:
        definition = _require_definition(code)
        if definition.requires_brand and definition.executor_code not in {
            "sentiment_outcome_rate",
            "sentiment_presence_rate",
            "citation_rate",
        }:
            # Brand-split metrics belong to aggregate_brand_metrics; still allow
            # quality probing via a single overall row with null value.
            if definition.executor_code.startswith("brand_") or definition.executor_code in {
                "comprehensive_rank",
            }:
                results.append(
                    _aggregate_with_null_value(definition, ctx.quality, group_key=())
                )
                continue
        results.extend(_execute_metric(definition, ctx, group_by=tuple(group_by)))
    if len(metric_codes) == 1 and not group_by:
        return results[0]
    return results


def aggregate_brand_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> dict[str, MetricAggregate]:
    ctx = _load_context(db, scope)
    out: dict[str, MetricAggregate] = {}
    for code in metric_codes:
        definition = _require_definition(code)
        if not definition.requires_brand:
            raise ValueError(f"{code} is not a brand metric")
        brand_rows = _execute_brand_metric(definition, ctx, group_by=tuple(group_by))
        if len(metric_codes) == 1:
            out.update(brand_rows)
        else:
            # Multi-metric: nest under metric_code only when caller asks several;
            # single-metric SOV keeps brand keys at top level.
            for brand_key, aggregate in brand_rows.items():
                out[f"{code}:{brand_key}"] = aggregate
    if len(metric_codes) == 1:
        return out
    # Prefer brand-key map for the first metric when mixed — callers should pass one.
    return out


@dataclass
class _BrandFact:
    row: ObservationBrand
    scope: RunBrandScope


@dataclass
class _ObservationBundle:
    observation: Observation
    brands: list[_BrandFact]
    brand_state: ObservationAnalysisState | None
    sentiment_by_brand_id: dict[int, ObservationAnalysisState]
    has_valid_citation: bool


@dataclass
class _MetricContext:
    scope: ObservationScope
    bundles: list[_ObservationBundle]
    quality: MetricQuality
    brand_scopes: dict[int, RunBrandScope]  # run_brand_scope_id -> scope
    cohort_scopes: list[RunBrandScope]


def _require_definition(metric_code: str) -> MetricDefinition:
    definition = METRIC_DEFINITIONS.get(metric_code)
    if definition is None:
        raise KeyError(f"unknown metric_code: {metric_code}")
    return definition


def _ratio(numerator: int | Decimal, denominator: int | Decimal) -> Decimal | None:
    den = Decimal(denominator)
    if den == 0:
        return None
    return Decimal(numerator) / den


def _compute_quality(
    observations: Sequence[Observation],
    *,
    analyzer_coverage: Mapping[str, Decimal | None] | None = None,
) -> MetricQuality:
    expected = len(observations)
    collected = sum(1 for obs in observations if obs.status == "success")
    valid = sum(
        1 for obs in observations if obs.status == "success" and obs.is_valid
    )
    organic = sum(
        1
        for obs in observations
        if obs.status == "success" and obs.is_valid and not obs.contains_brand
    )
    directed = sum(
        1
        for obs in observations
        if obs.status == "success" and obs.is_valid and obs.contains_brand
    )
    return MetricQuality(
        expected_count=expected,
        collected_answer_count=collected,
        valid_answer_count=valid,
        organic_answer_count=organic,
        brand_directed_answer_count=directed,
        collection_completeness_rate=_ratio(collected, expected),
        answer_validity_rate=_ratio(valid, collected),
        usable_answer_rate=_ratio(valid, expected),
        analyzer_coverage=dict(analyzer_coverage or {}),
    )


def _scope_observation_filters(scope: ObservationScope):
    filters = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(scope.eligible.run_ids or (-1,)),
    ]
    if scope.prompt_ids is not None:
        filters.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        filters.append(Observation.platform_code.in_(scope.platform_codes or ("__none__",)))
    return filters


def _load_context(db: Session, scope: ObservationScope) -> _MetricContext:
    if not scope.eligible.run_ids:
        empty_quality = _compute_quality([])
        return _MetricContext(
            scope=scope,
            bundles=[],
            quality=empty_quality,
            brand_scopes={},
            cohort_scopes=[],
        )

    observations = list(
        db.execute(
            select(Observation).where(*_scope_observation_filters(scope))
        )
        .scalars()
        .all()
    )
    observation_ids = [obs.id for obs in observations]

    brand_scopes = list(
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(scope.eligible.run_ids)
            )
        )
        .scalars()
        .all()
    )
    brand_scope_by_id = {row.id: row for row in brand_scopes}

    brands: list[ObservationBrand] = []
    states: list[ObservationAnalysisState] = []
    citations: list[ObservationCitation] = []
    if observation_ids:
        brands = list(
            db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id.in_(observation_ids)
                )
            )
            .scalars()
            .all()
        )
        states = list(
            db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.observation_id.in_(observation_ids)
                )
            )
            .scalars()
            .all()
        )
        citations = list(
            db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id.in_(observation_ids),
                    ObservationCitation.is_citation.is_(True),
                )
            )
            .scalars()
            .all()
        )

    brands_by_obs: dict[int, list[ObservationBrand]] = defaultdict(list)
    for brand in brands:
        brands_by_obs[brand.observation_id].append(brand)

    brand_state_by_obs: dict[int, ObservationAnalysisState] = {}
    sentiment_by_obs_brand: dict[tuple[int, int], ObservationAnalysisState] = {}
    for state in states:
        if state.analyzer_code == "brand" and state.observation_brand_id is None:
            brand_state_by_obs[state.observation_id] = state
        elif state.analyzer_code == "sentiment" and state.observation_brand_id is not None:
            sentiment_by_obs_brand[(state.observation_id, state.observation_brand_id)] = (
                state
            )

    cited_obs_ids = {
        citation.observation_id
        for citation in citations
        if (citation.normalized_domain or citation.domain or (citation.url or "").strip())
    }

    bundles: list[_ObservationBundle] = []
    brand_success = 0
    brand_total_valid = 0
    for obs in observations:
        brand_facts = [
            _BrandFact(row=brand, scope=brand_scope_by_id[brand.run_brand_scope_id])
            for brand in brands_by_obs.get(obs.id, [])
            if brand.run_brand_scope_id in brand_scope_by_id
        ]
        brand_state = brand_state_by_obs.get(obs.id)
        sentiment_map = {
            fact.row.id: sentiment_by_obs_brand[(obs.id, fact.row.id)]
            for fact in brand_facts
            if (obs.id, fact.row.id) in sentiment_by_obs_brand
        }
        if obs.status == "success" and obs.is_valid:
            brand_total_valid += 1
            if brand_state is not None and brand_state.status == "success":
                brand_success += 1
        bundles.append(
            _ObservationBundle(
                observation=obs,
                brands=brand_facts,
                brand_state=brand_state,
                sentiment_by_brand_id=sentiment_map,
                has_valid_citation=obs.id in cited_obs_ids,
            )
        )

    coverage = {
        "brand": _ratio(brand_success, brand_total_valid),
    }
    quality = _compute_quality(observations, analyzer_coverage=coverage)
    return _MetricContext(
        scope=scope,
        bundles=bundles,
        quality=quality,
        brand_scopes=brand_scope_by_id,
        cohort_scopes=brand_scopes,
    )


def _aggregate_with_null_value(
    definition: MetricDefinition,
    quality: MetricQuality,
    *,
    group_key: tuple[object, ...],
) -> MetricAggregate:
    status: DataStatus = "unavailable" if quality.expected_count == 0 else "complete"
    return MetricAggregate(
        metric_code=definition.metric_code,
        metric_version=definition.metric_version,
        group_key=group_key,
        numerator=None,
        denominator=None,
        metric_value=None,
        data_status=status,
        quality=quality,
    )


def _group_bundles(
    bundles: Sequence[_ObservationBundle],
    group_by: tuple[str, ...],
) -> dict[tuple[object, ...], list[_ObservationBundle]]:
    if not group_by:
        return {(): list(bundles)}
    grouped: dict[tuple[object, ...], list[_ObservationBundle]] = defaultdict(list)
    for bundle in bundles:
        obs = bundle.observation
        key_parts: list[object] = []
        for field in group_by:
            if field == "platform_code":
                key_parts.append(obs.platform_code)
            elif field == "prompt_id":
                key_parts.append(obs.prompt_id)
            elif field == "run_id":
                key_parts.append(obs.run_id)
            else:
                raise ValueError(f"unsupported group_by field: {field}")
        grouped[tuple(key_parts)].append(bundle)
    return grouped


def _sample_bundles(
    bundles: Sequence[_ObservationBundle],
    sample_scope: str,
) -> list[_ObservationBundle]:
    out: list[_ObservationBundle] = []
    for bundle in bundles:
        obs = bundle.observation
        if obs.status != "success" or not obs.is_valid:
            continue
        if sample_scope == "all_valid":
            out.append(bundle)
        elif sample_scope == "organic_brand":
            if not obs.contains_brand:
                out.append(bundle)
        elif sample_scope == "brand_directed_valid":
            if obs.contains_brand:
                out.append(bundle)
        else:
            raise ValueError(f"unknown sample_scope: {sample_scope}")
    return out


def _brand_key(scope_row: RunBrandScope) -> str:
    if scope_row.brand_role == "target":
        return "target"
    return scope_row.brand_key_snapshot


def _execute_metric(
    definition: MetricDefinition,
    ctx: _MetricContext,
    *,
    group_by: tuple[str, ...],
) -> list[MetricAggregate]:
    if definition.executor_code == "citation_rate":
        return _execute_citation_rate(definition, ctx, group_by=group_by)
    if definition.executor_code == "sentiment_outcome_rate":
        return _execute_sentiment_outcome(definition, ctx, group_by=group_by)
    if definition.executor_code == "sentiment_presence_rate":
        return _execute_sentiment_presence(definition, ctx, group_by=group_by)
    # Brand metrics without split — quality-only probe
    return [_aggregate_with_null_value(definition, ctx.quality, group_key=())]


def _execute_brand_metric(
    definition: MetricDefinition,
    ctx: _MetricContext,
    *,
    group_by: tuple[str, ...],
) -> dict[str, MetricAggregate]:
    if group_by:
        raise ValueError("aggregate_brand_metrics does not support group_by yet")
    executor = definition.executor_code
    if executor == "brand_share_of_voice":
        return _execute_share_of_voice(definition, ctx)
    if executor == "brand_mention_rate":
        return _execute_mention_rate(definition, ctx)
    if executor == "brand_top_n_rate":
        return _execute_top_n_rate(definition, ctx)
    if executor == "brand_average_rank":
        return _execute_average_rank(definition, ctx)
    if executor == "brand_rank_coverage_rate":
        return _execute_rank_coverage(definition, ctx)
    if executor == "brand_rank_score":
        return _execute_rank_score(definition, ctx)
    if executor == "brand_mention_total_count":
        return _execute_mention_count(definition, ctx, text_occurrences=False)
    if executor == "brand_text_occurrence_count":
        return _execute_mention_count(definition, ctx, text_occurrences=True)
    raise ValueError(f"unsupported brand executor: {executor}")


def _cohort_identity_keys(ctx: _MetricContext) -> dict[str, RunBrandScope]:
    """Candidate brands for SOV / ranking: all scopes in eligible runs, deduped by key."""
    by_key: dict[str, RunBrandScope] = {}
    for scope_row in ctx.cohort_scopes:
        key = _brand_key(scope_row)
        # Prefer configured snapshot when colliding
        if key not in by_key or scope_row.is_configured:
            by_key[key] = scope_row
    return by_key


def _mentioned_observation_ids(
    sample: Sequence[_ObservationBundle],
    *,
    brand_key: str,
) -> set[int]:
    ids: set[int] = set()
    for bundle in sample:
        for fact in bundle.brands:
            if _brand_key(fact.scope) != brand_key:
                continue
            if fact.row.is_mentioned:
                ids.add(bundle.observation.id)
    return ids


def _execute_share_of_voice(
    definition: MetricDefinition,
    ctx: _MetricContext,
) -> dict[str, MetricAggregate]:
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    cohort = _cohort_identity_keys(ctx)
    mention_counts = {
        key: len(_mentioned_observation_ids(sample, brand_key=key)) for key in cohort
    }
    cohort_total = sum(mention_counts.values())
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        numerator = Decimal(mention_counts[key])
        denominator = Decimal(cohort_total) if cohort_total else None
        value = _ratio(numerator, cohort_total) if cohort_total else None
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=numerator,
            denominator=denominator,
            metric_value=value,
            data_status=status,
            quality=ctx.quality,
        )
    return out


def _execute_mention_rate(
    definition: MetricDefinition,
    ctx: _MetricContext,
) -> dict[str, MetricAggregate]:
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    denominator = len(sample)
    cohort = _cohort_identity_keys(ctx)
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        numerator = len(_mentioned_observation_ids(sample, brand_key=key))
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=Decimal(numerator),
            denominator=Decimal(denominator) if denominator else None,
            metric_value=_ratio(numerator, denominator),
            data_status=status if denominator else "unavailable",
            quality=ctx.quality,
        )
    return out


def _execute_top_n_rate(
    definition: MetricDefinition,
    ctx: _MetricContext,
) -> dict[str, MetricAggregate]:
    n = int(definition.parameters["n"])
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    denominator = len(sample)
    cohort = _cohort_identity_keys(ctx)
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        numerator = 0
        for bundle in sample:
            for fact in bundle.brands:
                if _brand_key(fact.scope) != key:
                    continue
                if (
                    fact.row.is_mentioned
                    and fact.row.rank_no is not None
                    and fact.row.rank_no <= n
                ):
                    numerator += 1
                    break
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=Decimal(numerator),
            denominator=Decimal(denominator) if denominator else None,
            metric_value=_ratio(numerator, denominator),
            data_status=status if denominator else "unavailable",
            quality=ctx.quality,
        )
    return out


def _ranked_values(
    sample: Sequence[_ObservationBundle],
    *,
    brand_key: str,
) -> list[int]:
    ranks: list[int] = []
    for bundle in sample:
        for fact in bundle.brands:
            if _brand_key(fact.scope) != brand_key:
                continue
            if fact.row.is_mentioned and fact.row.rank_no is not None:
                ranks.append(fact.row.rank_no)
    return ranks


def _execute_average_rank(
    definition: MetricDefinition,
    ctx: _MetricContext,
) -> dict[str, MetricAggregate]:
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    cohort = _cohort_identity_keys(ctx)
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        ranks = _ranked_values(sample, brand_key=key)
        if not ranks:
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=None,
                denominator=None,
                metric_value=None,
                data_status=status,
                quality=ctx.quality,
            )
            continue
        total = sum(ranks)
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=Decimal(total),
            denominator=Decimal(len(ranks)),
            metric_value=_ratio(total, len(ranks)),
            data_status=status,
            quality=ctx.quality,
        )
    return out


def _execute_rank_coverage(
    definition: MetricDefinition,
    ctx: _MetricContext,
) -> dict[str, MetricAggregate]:
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    denominator = len(sample)
    cohort = _cohort_identity_keys(ctx)
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        numerator = len(_ranked_values(sample, brand_key=key))
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=Decimal(numerator),
            denominator=Decimal(denominator) if denominator else None,
            metric_value=_ratio(numerator, denominator),
            data_status=status if denominator else "unavailable",
            quality=ctx.quality,
        )
    return out


def _execute_rank_score(
    definition: MetricDefinition,
    ctx: _MetricContext,
) -> dict[str, MetricAggregate]:
    decay = Decimal(str(definition.parameters.get("decay_factor", "0.5")))
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    denominator = len(sample)
    cohort = _cohort_identity_keys(ctx)
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        ranks = _ranked_values(sample, brand_key=key)
        score_sum = sum(
            (rank_value_for_position(rank, decay_factor=decay) for rank in ranks),
            Decimal("0"),
        )
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=score_sum,
            denominator=Decimal(denominator) if denominator else None,
            metric_value=_ratio(score_sum, denominator),
            data_status=status if denominator else "unavailable",
            quality=ctx.quality,
        )
    return out


def _execute_mention_count(
    definition: MetricDefinition,
    ctx: _MetricContext,
    *,
    text_occurrences: bool,
) -> dict[str, MetricAggregate]:
    sample = _sample_bundles(ctx.bundles, definition.sample_scope)
    cohort = _cohort_identity_keys(ctx)
    status = _brand_analyzer_status(sample, ctx)
    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        if text_occurrences:
            total = 0
            for bundle in sample:
                for fact in bundle.brands:
                    if _brand_key(fact.scope) == key:
                        total += fact.row.mention_count
            numerator = Decimal(total)
        else:
            numerator = Decimal(len(_mentioned_observation_ids(sample, brand_key=key)))
        out[key] = MetricAggregate(
            metric_code=definition.metric_code,
            metric_version=definition.metric_version,
            group_key=(key,),
            numerator=numerator,
            denominator=None,
            metric_value=numerator,
            data_status=status,
            quality=ctx.quality,
        )
    return out


def _brand_analyzer_status(
    sample: Sequence[_ObservationBundle],
    ctx: _MetricContext,
) -> DataStatus:
    if ctx.quality.expected_count == 0:
        return "unavailable"
    if not sample:
        return "complete"
    for bundle in sample:
        if bundle.brand_state is None or bundle.brand_state.status != "success":
            return "incomplete"
    return "complete"


def _execute_citation_rate(
    definition: MetricDefinition,
    ctx: _MetricContext,
    *,
    group_by: tuple[str, ...],
) -> list[MetricAggregate]:
    results: list[MetricAggregate] = []
    for group_key, bundles in _group_bundles(ctx.bundles, group_by).items():
        sample = _sample_bundles(bundles, definition.sample_scope)
        denominator = len(sample)
        numerator = sum(1 for bundle in sample if bundle.has_valid_citation)
        quality = _compute_quality(
            [b.observation for b in bundles],
            analyzer_coverage=ctx.quality.analyzer_coverage,
        )
        if quality.expected_count == 0:
            status: DataStatus = "unavailable"
        else:
            status = "complete"
        results.append(
            MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=group_key,
                numerator=Decimal(numerator) if denominator else None,
                denominator=Decimal(denominator) if denominator else None,
                metric_value=_ratio(numerator, denominator),
                data_status=status,
                quality=quality if group_by else ctx.quality,
            )
        )
    if not results and not group_by:
        return [
            MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(),
                numerator=None,
                denominator=None,
                metric_value=None,
                data_status="unavailable",
                quality=ctx.quality,
            )
        ]
    return results


def _target_fact(
    bundle: _ObservationBundle,
) -> tuple[ObservationBrand | None, RunBrandScope | None]:
    for fact in bundle.brands:
        if fact.scope.brand_role == "target":
            return fact.row, fact.scope
    return None, None


def _outcome_for_bundle(bundle: _ObservationBundle) -> SentimentOutcome:
    if bundle.brand_state is None:
        # Missing brand analyzer state on directed valid → unavailable
        return "unavailable"
    target, _ = _target_fact(bundle)
    sentiment = None
    if target is not None:
        sentiment = bundle.sentiment_by_brand_id.get(target.id)
    return classify_target_sentiment_outcome(target, bundle.brand_state, sentiment)


def _execute_sentiment_outcome(
    definition: MetricDefinition,
    ctx: _MetricContext,
    *,
    group_by: tuple[str, ...],
) -> list[MetricAggregate]:
    outcome = str(definition.parameters["outcome"])
    results: list[MetricAggregate] = []
    for group_key, bundles in _group_bundles(ctx.bundles, group_by).items():
        sample = _sample_bundles(bundles, definition.sample_scope)
        denominator = len(sample)
        numerator = 0
        incomplete = False
        for bundle in sample:
            try:
                classified = _outcome_for_bundle(bundle)
            except ValueError:
                incomplete = True
                classified = "unavailable"
            if classified == outcome:
                numerator += 1
            if classified == "unavailable":
                incomplete = True
        if ctx.quality.expected_count == 0 or (
            not group_by and ctx.quality.brand_directed_answer_count == 0 and not sample
        ):
            status: DataStatus = "unavailable"
        elif incomplete:
            status = "incomplete"
        else:
            status = "complete"
        results.append(
            MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=group_key,
                numerator=Decimal(numerator),
                denominator=Decimal(denominator) if denominator else None,
                metric_value=_ratio(numerator, denominator),
                data_status=status if denominator else "unavailable",
                quality=ctx.quality,
            )
        )
    return results


def _execute_sentiment_presence(
    definition: MetricDefinition,
    ctx: _MetricContext,
    *,
    group_by: tuple[str, ...],
) -> list[MetricAggregate]:
    polarity = str(definition.parameters["polarity"])
    matched = {"positive", "mixed"} if polarity == "positive" else {"negative", "mixed"}
    results: list[MetricAggregate] = []
    for group_key, bundles in _group_bundles(ctx.bundles, group_by).items():
        sample = _sample_bundles(bundles, definition.sample_scope)
        denominator = len(sample)
        numerator = 0
        incomplete = False
        for bundle in sample:
            try:
                classified = _outcome_for_bundle(bundle)
            except ValueError:
                incomplete = True
                classified = "unavailable"
            if classified in matched:
                numerator += 1
            if classified == "unavailable":
                incomplete = True
        if not sample:
            status: DataStatus = "unavailable"
        elif incomplete:
            status = "incomplete"
        else:
            status = "complete"
        results.append(
            MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=group_key,
                numerator=Decimal(numerator),
                denominator=Decimal(denominator) if denominator else None,
                metric_value=_ratio(numerator, denominator),
                data_status=status if denominator else "unavailable",
                quality=ctx.quality,
            )
        )
    return results
