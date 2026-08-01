"""Unified Metric Engine over ObservationScope + Metric Registry.

Aggregation is SQL conditional aggregation (``count(distinct Observation.id)`` /
``CASE``), not Python row-loads. Day-level Trends use day-grouped SQL.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal, cast

from sqlalchemy import (
    String,
    and_,
    case,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import ColumnElement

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

_VALID_SENTIMENT_LABELS = frozenset({"positive", "neutral", "negative", "mixed"})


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
    if target.sentiment_label not in _VALID_SENTIMENT_LABELS:
        raise ValueError("unsupported target sentiment label")
    return cast(SentimentOutcome, target.sentiment_label)


def aggregate_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> MetricAggregate | list[MetricAggregate]:
    group_fields = tuple(group_by)
    quality_by_group = _sql_quality_by_group(db, scope, group_fields)
    overall_quality = quality_by_group.get((), _empty_quality())

    results: list[MetricAggregate] = []
    sentiment_codes = [
        code
        for code in metric_codes
        if _require_definition(code).executor_code
        in {"sentiment_outcome_rate", "sentiment_presence_rate"}
    ]
    citation_codes = [
        code
        for code in metric_codes
        if _require_definition(code).executor_code == "citation_rate"
    ]

    sentiment_rows: dict[str, list[MetricAggregate]] = {}
    if sentiment_codes:
        sentiment_rows = _sql_sentiment_metrics(
            db, scope, sentiment_codes, group_fields, quality_by_group
        )

    citation_rows: dict[str, list[MetricAggregate]] = {}
    if citation_codes:
        citation_rows = _sql_citation_metrics(
            db, scope, citation_codes, group_fields, quality_by_group
        )

    for code in metric_codes:
        definition = _require_definition(code)
        if definition.executor_code in {
            "sentiment_outcome_rate",
            "sentiment_presence_rate",
        }:
            results.extend(sentiment_rows.get(code, []))
            continue
        if definition.executor_code == "citation_rate":
            results.extend(citation_rows.get(code, []))
            continue
        if definition.requires_brand and (
            definition.executor_code.startswith("brand_")
            or definition.executor_code == "comprehensive_rank"
        ):
            results.append(
                _aggregate_with_null_value(
                    definition, overall_quality, group_key=()
                )
            )
            continue
        results.append(
            _aggregate_with_null_value(definition, overall_quality, group_key=())
        )

    if len(metric_codes) == 1 and not group_by:
        return results[0]
    return results


def aggregate_brand_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: Sequence[str],
) -> dict[str, MetricAggregate]:
    if group_by:
        raise ValueError("aggregate_brand_metrics does not support group_by yet")
    quality = _sql_quality_by_group(db, scope, ()).get((), _empty_quality())
    cohort = _sql_cohort_brand_keys(db, scope)
    definitions = [_require_definition(code) for code in metric_codes]
    for definition in definitions:
        if not definition.requires_brand:
            raise ValueError(f"{definition.metric_code} is not a brand metric")

    # One SQL stats pass per sample_scope; prefer highest top-N so shared stats
    # include top_n_obs for top1/top3/top10 callers.
    stats_by_scope: dict[str, dict[str, _BrandStat]] = {}
    for definition in sorted(
        definitions,
        key=lambda d: int(d.parameters.get("n", 0) or 0),
        reverse=True,
    ):
        if definition.sample_scope not in stats_by_scope:
            stats_by_scope[definition.sample_scope] = _sql_brand_stats(
                db, scope, definition
            )

    out: dict[str, MetricAggregate] = {}
    for definition in definitions:
        brand_rows = _brand_aggregates_from_stats(
            definition,
            cohort,
            quality,
            stats_by_scope[definition.sample_scope],
        )
        if len(metric_codes) == 1:
            out.update(brand_rows)
        else:
            for brand_key, aggregate in brand_rows.items():
                out[f"{definition.metric_code}:{brand_key}"] = aggregate
    return out


def aggregate_brand_metrics_by_day(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
) -> dict[date, dict[str, MetricAggregate]]:
    """Day-grouped brand metrics for year-daily Trends (one SQL set, not N loads)."""
    if not metric_codes:
        return {}

    partitions = _day_partitions(scope)
    if not partitions:
        return {}

    quality_by_day = _sql_quality_by_day(db, scope)
    cohort = _sql_cohort_brand_keys(db, scope)
    definitions = [_require_definition(code) for code in metric_codes]
    for definition in definitions:
        if not definition.requires_brand:
            raise ValueError(f"{definition.metric_code} is not a brand metric")

    # Prefer a definition that requests top-N so shared stats include top_n_obs.
    stats_by_scope: dict[str, dict[date, dict[str, _BrandStat]]] = {}
    for definition in sorted(
        definitions,
        key=lambda d: int(d.parameters.get("n", 0) or 0),
        reverse=True,
    ):
        if definition.sample_scope not in stats_by_scope:
            stats_by_scope[definition.sample_scope] = _sql_brand_day_stats(
                db, scope, definition
            )

    out: dict[date, dict[str, MetricAggregate]] = {day: {} for day, _ in partitions}
    for definition in definitions:
        day_stats = stats_by_scope[definition.sample_scope]
        for day, _run_ids in partitions:
            quality = quality_by_day.get(day, _empty_quality())
            day_rows = _brand_aggregates_from_stats(
                definition, cohort, quality, day_stats.get(day, {})
            )
            if len(metric_codes) == 1:
                out[day].update(day_rows)
            else:
                for brand_key, aggregate in day_rows.items():
                    out[day][f"{definition.metric_code}:{brand_key}"] = aggregate
    return out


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


def _empty_quality() -> MetricQuality:
    return MetricQuality(
        expected_count=0,
        collected_answer_count=0,
        valid_answer_count=0,
        organic_answer_count=0,
        brand_directed_answer_count=0,
        collection_completeness_rate=None,
        answer_validity_rate=None,
        usable_answer_rate=None,
        analyzer_coverage={},
    )


def _quality_from_counts(
    *,
    expected: int,
    collected: int,
    valid: int,
    organic: int,
    directed: int,
    brand_success: int = 0,
    brand_total_valid: int | None = None,
) -> MetricQuality:
    coverage_den = brand_total_valid if brand_total_valid is not None else valid
    return MetricQuality(
        expected_count=expected,
        collected_answer_count=collected,
        valid_answer_count=valid,
        organic_answer_count=organic,
        brand_directed_answer_count=directed,
        collection_completeness_rate=_ratio(collected, expected),
        answer_validity_rate=_ratio(valid, collected),
        usable_answer_rate=_ratio(valid, expected),
        analyzer_coverage={"brand": _ratio(brand_success, coverage_den)},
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


def _scope_observation_filters(scope: ObservationScope) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = [
        Observation.project_id == scope.project_id,
        Observation.run_id.in_(scope.eligible.run_ids or (-1,)),
    ]
    if scope.prompt_ids is not None:
        filters.append(Observation.prompt_id.in_(scope.prompt_ids or (-1,)))
    if scope.platform_codes is not None:
        filters.append(
            Observation.platform_code.in_(scope.platform_codes or ("__none__",))
        )
    return filters


def _group_columns(group_by: tuple[str, ...]) -> list[ColumnElement]:
    cols: list[ColumnElement] = []
    for field in group_by:
        if field == "platform_code":
            cols.append(Observation.platform_code)
        elif field == "prompt_id":
            cols.append(Observation.prompt_id)
        elif field == "run_id":
            cols.append(Observation.run_id)
        else:
            raise ValueError(f"unsupported group_by field: {field}")
    return cols


def _sample_predicate(sample_scope: str) -> ColumnElement[bool]:
    base = and_(Observation.status == "success", Observation.is_valid.is_(True))
    if sample_scope == "all_valid":
        return base
    if sample_scope == "organic_brand":
        return and_(base, Observation.contains_brand.is_(False))
    if sample_scope == "brand_directed_valid":
        return and_(base, Observation.contains_brand.is_(True))
    raise ValueError(f"unknown sample_scope: {sample_scope}")


def _brand_key_expr() -> ColumnElement:
    return case(
        (RunBrandScope.brand_role == "target", literal("target")),
        else_=RunBrandScope.brand_key_snapshot,
    )


def _day_partitions(scope: ObservationScope) -> list[tuple[date, tuple[int, ...]]]:
    by_day: dict[date, list[int]] = {}
    for run_id, day in scope.eligible.run_dates:
        by_day.setdefault(day, []).append(int(run_id))
    return [
        (day, tuple(sorted(run_ids)))
        for day, run_ids in sorted(by_day.items(), key=lambda item: item[0])
    ]


def _run_day_map(scope: ObservationScope) -> dict[int, date]:
    return {int(run_id): day for run_id, day in scope.eligible.run_dates}


def _sql_quality_by_day(
    db: Session,
    scope: ObservationScope,
) -> dict[date, MetricQuality]:
    """Quality per calendar day via run_id aggregation + Python day merge."""
    if not scope.eligible.run_ids:
        return {}
    run_day = _run_day_map(scope)
    BrandState = aliased(ObservationAnalysisState)
    brand_success = and_(
        Observation.status == "success",
        Observation.is_valid.is_(True),
        BrandState.status == "success",
    )
    stmt = (
        select(
            Observation.run_id.label("run_id"),
            func.count(Observation.id).label("expected"),
            func.coalesce(
                func.sum(case((Observation.status == "success", 1), else_=0)), 0
            ).label("collected"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("valid"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(False),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("organic"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("directed"),
            func.coalesce(
                func.sum(case((brand_success, 1), else_=0)), 0
            ).label("brand_success"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope))
        .group_by(Observation.run_id)
    )
    acc: dict[date, dict[str, int]] = {}
    for row in db.execute(stmt).all():
        day = run_day.get(int(row.run_id))
        if day is None:
            continue
        bucket = acc.setdefault(
            day,
            {
                "expected": 0,
                "collected": 0,
                "valid": 0,
                "organic": 0,
                "directed": 0,
                "brand_success": 0,
            },
        )
        bucket["expected"] += int(row.expected or 0)
        bucket["collected"] += int(row.collected or 0)
        bucket["valid"] += int(row.valid or 0)
        bucket["organic"] += int(row.organic or 0)
        bucket["directed"] += int(row.directed or 0)
        bucket["brand_success"] += int(row.brand_success or 0)
    return {
        day: _quality_from_counts(
            expected=vals["expected"],
            collected=vals["collected"],
            valid=vals["valid"],
            organic=vals["organic"],
            directed=vals["directed"],
            brand_success=vals["brand_success"],
            brand_total_valid=vals["valid"],
        )
        for day, vals in acc.items()
    }


def _sql_quality_by_group(
    db: Session,
    scope: ObservationScope,
    group_by: tuple[str, ...],
) -> dict[tuple[object, ...], MetricQuality]:
    if not scope.eligible.run_ids:
        return {(): _empty_quality()} if not group_by else {}

    BrandState = aliased(ObservationAnalysisState)
    group_cols = _group_columns(group_by)
    brand_success = and_(
        Observation.status == "success",
        Observation.is_valid.is_(True),
        BrandState.status == "success",
    )
    stmt = (
        select(
            *group_cols,
            func.count(Observation.id).label("expected"),
            func.coalesce(
                func.sum(case((Observation.status == "success", 1), else_=0)), 0
            ).label("collected"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("valid"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(False),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("organic"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Observation.status == "success",
                                Observation.is_valid.is_(True),
                                Observation.contains_brand.is_(True),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("directed"),
            func.coalesce(
                func.sum(case((brand_success, 1), else_=0)), 0
            ).label("brand_success"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope))
    )
    if group_cols:
        stmt = stmt.group_by(*group_cols)

    out: dict[tuple[object, ...], MetricQuality] = {}
    for row in db.execute(stmt).all():
        n = len(group_cols)
        key = tuple(row[i] for i in range(n))
        out[key] = _quality_from_counts(
            expected=int(row.expected or 0),
            collected=int(row.collected or 0),
            valid=int(row.valid or 0),
            organic=int(row.organic or 0),
            directed=int(row.directed or 0),
            brand_success=int(row.brand_success or 0),
            brand_total_valid=int(row.valid or 0),
        )
    if not group_by and not out:
        out[()] = _empty_quality()
    return out


def _sql_cohort_brand_keys(
    db: Session,
    scope: ObservationScope,
) -> dict[str, RunBrandScope]:
    if not scope.eligible.run_ids:
        return {}
    rows = list(
        db.execute(
            select(RunBrandScope).where(
                RunBrandScope.run_id.in_(scope.eligible.run_ids)
            )
        )
        .scalars()
        .all()
    )
    by_key: dict[str, RunBrandScope] = {}
    for scope_row in rows:
        key = (
            "target"
            if scope_row.brand_role == "target"
            else scope_row.brand_key_snapshot
        )
        if key not in by_key or scope_row.is_configured:
            by_key[key] = scope_row
    return by_key


@dataclass(frozen=True)
class _BrandStat:
    mention_obs: int = 0
    top_n_obs: int = 0
    rank_sum: int = 0
    rank_count: int = 0
    score_sum: Decimal = Decimal("0")
    text_occurrences: int = 0
    sample_den: int = 0
    incomplete: bool = False


def _sql_brand_metric(
    db: Session,
    scope: ObservationScope,
    definition: MetricDefinition,
    cohort: dict[str, RunBrandScope],
    quality: MetricQuality,
) -> dict[str, MetricAggregate]:
    stats = _sql_brand_stats(db, scope, definition)
    return _brand_aggregates_from_stats(definition, cohort, quality, stats)


def _brand_aggregates_from_stats(
    definition: MetricDefinition,
    cohort: dict[str, RunBrandScope],
    quality: MetricQuality,
    stats: dict[str, _BrandStat],
) -> dict[str, MetricAggregate]:
    executor = definition.executor_code
    usable_stats = {k: v for k, v in stats.items() if k != "__sample__"}
    sample_den = 0
    incomplete = False
    if stats:
        sample_den = next(iter(stats.values())).sample_den
        incomplete = any(stat.incomplete for stat in stats.values())
    if quality.expected_count == 0:
        status: DataStatus = "unavailable"
    elif incomplete:
        status = "incomplete"
    else:
        status = "complete"

    out: dict[str, MetricAggregate] = {}
    for key in cohort:
        stat = usable_stats.get(
            key, _BrandStat(sample_den=sample_den, incomplete=incomplete)
        )
        if executor == "brand_share_of_voice":
            cohort_total = sum(s.mention_obs for s in usable_stats.values())
            numerator = Decimal(stat.mention_obs)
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
                quality=quality,
            )
        elif executor == "brand_mention_rate":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.mention_obs),
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.mention_obs, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_top_n_rate":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.top_n_obs),
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.top_n_obs, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_average_rank":
            if stat.rank_count == 0:
                out[key] = MetricAggregate(
                    metric_code=definition.metric_code,
                    metric_version=definition.metric_version,
                    group_key=(key,),
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    data_status=status,
                    quality=quality,
                )
            else:
                out[key] = MetricAggregate(
                    metric_code=definition.metric_code,
                    metric_version=definition.metric_version,
                    group_key=(key,),
                    numerator=Decimal(stat.rank_sum),
                    denominator=Decimal(stat.rank_count),
                    metric_value=_ratio(stat.rank_sum, stat.rank_count),
                    data_status=status,
                    quality=quality,
                )
        elif executor == "brand_rank_coverage_rate":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.rank_count),
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.rank_count, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_rank_score":
            den = sample_den
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=stat.score_sum,
                denominator=Decimal(den) if den else None,
                metric_value=_ratio(stat.score_sum, den),
                data_status=status if den else "unavailable",
                quality=quality,
            )
        elif executor == "brand_mention_total_count":
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.mention_obs),
                denominator=None,
                metric_value=Decimal(stat.mention_obs),
                data_status=status,
                quality=quality,
            )
        elif executor == "brand_text_occurrence_count":
            out[key] = MetricAggregate(
                metric_code=definition.metric_code,
                metric_version=definition.metric_version,
                group_key=(key,),
                numerator=Decimal(stat.text_occurrences),
                denominator=None,
                metric_value=Decimal(stat.text_occurrences),
                data_status=status,
                quality=quality,
            )
        else:
            raise ValueError(f"unsupported brand executor: {executor}")
    return out


def _sql_brand_stats(
    db: Session,
    scope: ObservationScope,
    definition: MetricDefinition,
) -> dict[str, _BrandStat]:
    if not scope.eligible.run_ids:
        return {}
    sample_pred = _sample_predicate(definition.sample_scope)
    n = int(definition.parameters.get("n", 0) or 0)
    decay = Decimal(str(definition.parameters.get("decay_factor", "0.5")))

    BrandState = aliased(ObservationAnalysisState)
    brand_key = _brand_key_expr()
    mentioned = ObservationBrand.is_mentioned.is_(True)
    ranked = and_(mentioned, ObservationBrand.rank_no.is_not(None))
    top_n = and_(ranked, ObservationBrand.rank_no <= n) if n else literal(False)
    score_expr = case(
        (ranked, func.pow(float(decay), ObservationBrand.rank_no - 1)),
        else_=0,
    )

    den_row = db.execute(
        select(
            func.count(Observation.id).label("sample_den"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            or_(BrandState.id.is_(None), BrandState.status != "success"),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("incomplete_count"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope), sample_pred)
    ).one()
    sample_den = int(den_row.sample_den or 0)
    incomplete = int(den_row.incomplete_count or 0) > 0

    stmt = (
        select(
            brand_key.label("brand_key"),
            _count_distinct_case(mentioned, Observation.id).label("mention_obs"),
            _count_distinct_case(top_n, Observation.id).label("top_n_obs"),
            func.coalesce(
                func.sum(case((ranked, ObservationBrand.rank_no), else_=0)),
                0,
            ).label("rank_sum"),
            _count_distinct_case(ranked, Observation.id).label("rank_count"),
            func.coalesce(func.sum(score_expr), 0).label("score_sum"),
            func.coalesce(func.sum(ObservationBrand.mention_count), 0).label(
                "text_occurrences"
            ),
        )
        .select_from(Observation)
        .join(ObservationBrand, ObservationBrand.observation_id == Observation.id)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(*_scope_observation_filters(scope), sample_pred)
        .group_by(brand_key)
    )

    out: dict[str, _BrandStat] = {}
    for row in db.execute(stmt).all():
        out[str(row.brand_key)] = _BrandStat(
            mention_obs=int(row.mention_obs or 0),
            top_n_obs=int(row.top_n_obs or 0),
            rank_sum=int(row.rank_sum or 0),
            rank_count=int(row.rank_count or 0),
            score_sum=Decimal(str(row.score_sum or 0)),
            text_occurrences=int(row.text_occurrences or 0),
            sample_den=sample_den,
            incomplete=incomplete,
        )
    if not out and (sample_den or incomplete):
        out["__sample__"] = _BrandStat(
            sample_den=sample_den, incomplete=incomplete
        )
    return out


def _count_distinct_case(condition: ColumnElement[bool], col: ColumnElement) -> ColumnElement:
    return func.count(func.distinct(case((condition, col))))


def _sql_brand_day_stats(
    db: Session,
    scope: ObservationScope,
    definition: MetricDefinition,
) -> dict[date, dict[str, _BrandStat]]:
    """Brand stats per calendar day: SQL group by run_id, merge days in Python."""
    if not scope.eligible.run_ids:
        return {}
    run_day = _run_day_map(scope)

    sample_pred = _sample_predicate(definition.sample_scope)
    n = int(definition.parameters.get("n", 0) or 0)
    decay = Decimal(str(definition.parameters.get("decay_factor", "0.5")))
    BrandState = aliased(ObservationAnalysisState)
    brand_key = _brand_key_expr()
    mentioned = ObservationBrand.is_mentioned.is_(True)
    ranked = and_(mentioned, ObservationBrand.rank_no.is_not(None))
    top_n = and_(ranked, ObservationBrand.rank_no <= n) if n else literal(False)
    score_expr = case(
        (ranked, func.pow(float(decay), ObservationBrand.rank_no - 1)),
        else_=0,
    )

    den_stmt = (
        select(
            Observation.run_id.label("run_id"),
            func.count(Observation.id).label("sample_den"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            or_(BrandState.id.is_(None), BrandState.status != "success"),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("incomplete_count"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .where(*_scope_observation_filters(scope), sample_pred)
        .group_by(Observation.run_id)
    )
    den_by_day: dict[date, list[int]] = {}
    for row in db.execute(den_stmt).all():
        day = run_day.get(int(row.run_id))
        if day is None:
            continue
        bucket = den_by_day.setdefault(day, [0, 0])
        bucket[0] += int(row.sample_den or 0)
        bucket[1] += int(row.incomplete_count or 0)

    stmt = (
        select(
            Observation.run_id.label("run_id"),
            brand_key.label("brand_key"),
            _count_distinct_case(mentioned, Observation.id).label("mention_obs"),
            _count_distinct_case(top_n, Observation.id).label("top_n_obs"),
            func.coalesce(
                func.sum(case((ranked, ObservationBrand.rank_no), else_=0)), 0
            ).label("rank_sum"),
            _count_distinct_case(ranked, Observation.id).label("rank_count"),
            func.coalesce(func.sum(score_expr), 0).label("score_sum"),
            func.coalesce(func.sum(ObservationBrand.mention_count), 0).label(
                "text_occurrences"
            ),
        )
        .select_from(Observation)
        .join(ObservationBrand, ObservationBrand.observation_id == Observation.id)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(*_scope_observation_filters(scope), sample_pred)
        .group_by(Observation.run_id, brand_key)
    )

    acc: dict[date, dict[str, dict[str, Decimal | int]]] = {}
    for row in db.execute(stmt).all():
        day = run_day.get(int(row.run_id))
        if day is None:
            continue
        brand = str(row.brand_key)
        bucket = acc.setdefault(day, {}).setdefault(
            brand,
            {
                "mention_obs": 0,
                "top_n_obs": 0,
                "rank_sum": 0,
                "rank_count": 0,
                "score_sum": Decimal("0"),
                "text_occurrences": 0,
            },
        )
        bucket["mention_obs"] = int(bucket["mention_obs"]) + int(row.mention_obs or 0)
        bucket["top_n_obs"] = int(bucket["top_n_obs"]) + int(row.top_n_obs or 0)
        bucket["rank_sum"] = int(bucket["rank_sum"]) + int(row.rank_sum or 0)
        bucket["rank_count"] = int(bucket["rank_count"]) + int(row.rank_count or 0)
        bucket["score_sum"] = Decimal(str(bucket["score_sum"])) + Decimal(
            str(row.score_sum or 0)
        )
        bucket["text_occurrences"] = int(bucket["text_occurrences"]) + int(
            row.text_occurrences or 0
        )

    out: dict[date, dict[str, _BrandStat]] = {}
    for day, brands in acc.items():
        sample_den, incomplete_count = den_by_day.get(day, [0, 0])
        incomplete = incomplete_count > 0
        out[day] = {
            brand: _BrandStat(
                mention_obs=int(vals["mention_obs"]),
                top_n_obs=int(vals["top_n_obs"]),
                rank_sum=int(vals["rank_sum"]),
                rank_count=int(vals["rank_count"]),
                score_sum=Decimal(str(vals["score_sum"])),
                text_occurrences=int(vals["text_occurrences"]),
                sample_den=sample_den,
                incomplete=incomplete,
            )
            for brand, vals in brands.items()
        }
    for day, (sample_den, incomplete_count) in den_by_day.items():
        incomplete = incomplete_count > 0
        if day not in out:
            out[day] = {
                "__sample__": _BrandStat(
                    sample_den=sample_den, incomplete=incomplete
                )
            }
        else:
            for key, stat in list(out[day].items()):
                out[day][key] = _BrandStat(
                    mention_obs=stat.mention_obs,
                    top_n_obs=stat.top_n_obs,
                    rank_sum=stat.rank_sum,
                    rank_count=stat.rank_count,
                    score_sum=stat.score_sum,
                    text_occurrences=stat.text_occurrences,
                    sample_den=sample_den,
                    incomplete=incomplete,
                )
    return out


def _sql_citation_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: tuple[str, ...],
    quality_by_group: dict[tuple[object, ...], MetricQuality],
) -> dict[str, list[MetricAggregate]]:
    if not metric_codes:
        return {}
    definition = _require_definition(metric_codes[0])
    sample_pred = _sample_predicate(definition.sample_scope)
    group_cols = _group_columns(group_by)

    cited = and_(
        sample_pred,
        ObservationCitation.is_citation.is_(True),
        or_(
            and_(
                ObservationCitation.normalized_domain.is_not(None),
                ObservationCitation.normalized_domain != "",
            ),
            and_(
                ObservationCitation.domain.is_not(None),
                ObservationCitation.domain != "",
            ),
            and_(
                ObservationCitation.url.is_not(None),
                func.trim(ObservationCitation.url) != "",
            ),
        ),
    )

    if not scope.eligible.run_ids:
        quality = quality_by_group.get((), _empty_quality())
        return {
            code: [
                MetricAggregate(
                    metric_code=_require_definition(code).metric_code,
                    metric_version=_require_definition(code).metric_version,
                    group_key=(),
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    data_status="unavailable",
                    quality=quality,
                )
            ]
            for code in metric_codes
        }

    stmt = (
        select(
            *group_cols,
            _count_distinct_case(sample_pred, Observation.id).label("denominator"),
            _count_distinct_case(cited, Observation.id).label("numerator"),
        )
        .select_from(Observation)
        .outerjoin(
            ObservationCitation,
            and_(
                ObservationCitation.observation_id == Observation.id,
                ObservationCitation.is_citation.is_(True),
            ),
        )
        .where(*_scope_observation_filters(scope))
    )
    if group_cols:
        stmt = stmt.group_by(*group_cols)

    rows = list(db.execute(stmt).all())
    out: dict[str, list[MetricAggregate]] = {code: [] for code in metric_codes}
    if not rows and not group_by:
        for code in metric_codes:
            defn = _require_definition(code)
            out[code].append(
                MetricAggregate(
                    metric_code=defn.metric_code,
                    metric_version=defn.metric_version,
                    group_key=(),
                    numerator=None,
                    denominator=None,
                    metric_value=None,
                    data_status="unavailable",
                    quality=quality_by_group.get((), _empty_quality()),
                )
            )
        return out

    for row in rows:
        n = len(group_cols)
        group_key = tuple(row[i] for i in range(n))
        quality = (
            quality_by_group.get((), _empty_quality())
            if not group_by
            else quality_by_group.get(group_key, _empty_quality())
        )
        den = int(row.denominator or 0)
        num = int(row.numerator or 0)
        status: DataStatus = (
            "unavailable" if quality.expected_count == 0 else "complete"
        )
        for code in metric_codes:
            defn = _require_definition(code)
            out[code].append(
                MetricAggregate(
                    metric_code=defn.metric_code,
                    metric_version=defn.metric_version,
                    group_key=group_key,
                    numerator=Decimal(num) if den else None,
                    denominator=Decimal(den) if den else None,
                    metric_value=_ratio(num, den),
                    data_status=status,
                    quality=quality,
                )
            )
    return out


def _sentiment_outcome_sql_expr(
    *,
    brand_state: ObservationAnalysisState,
    target_brand: ObservationBrand,
    sentiment_state: ObservationAnalysisState,
) -> ColumnElement[str]:
    """SQL CASE mirroring classify_target_sentiment_outcome.

    Integrity failures are emitted as sentinel outcomes and raised after fetch.
    """
    return case(
        (
            and_(
                brand_state.status == "success",
                target_brand.id.is_(None),
            ),
            literal("__integrity_missing_target__"),
        ),
        (
            and_(
                brand_state.status == "success",
                target_brand.id.is_not(None),
                target_brand.is_mentioned.is_(True),
                target_brand.sentiment_label.is_not(None),
                target_brand.sentiment_label.notin_(tuple(_VALID_SENTIMENT_LABELS)),
            ),
            literal("__integrity_bad_label__"),
        ),
        (
            or_(brand_state.id.is_(None), brand_state.status != "success"),
            literal("unavailable"),
        ),
        (
            target_brand.is_mentioned.is_(False),
            literal("not_mentioned"),
        ),
        (
            or_(
                sentiment_state.id.is_(None),
                sentiment_state.status != "success",
                target_brand.sentiment_label.is_(None),
            ),
            literal("unavailable"),
        ),
        else_=target_brand.sentiment_label,
    )


def _assert_sentiment_integrity(db: Session, scope: ObservationScope) -> None:
    """Raise ValueError when brand=success lacks target fact or has bad label."""
    if not scope.eligible.run_ids:
        return
    BrandState = aliased(ObservationAnalysisState)
    TargetBrand = aliased(ObservationBrand)
    TargetScope = aliased(RunBrandScope)

    row = db.execute(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                BrandState.status == "success",
                                TargetBrand.id.is_(None),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("missing_target"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                BrandState.status == "success",
                                TargetBrand.id.is_not(None),
                                TargetBrand.is_mentioned.is_(True),
                                TargetBrand.sentiment_label.is_not(None),
                                TargetBrand.sentiment_label.notin_(
                                    tuple(_VALID_SENTIMENT_LABELS)
                                ),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("bad_label"),
        )
        .select_from(Observation)
        .join(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .outerjoin(
            TargetScope,
            and_(
                TargetScope.run_id == Observation.run_id,
                TargetScope.brand_role == "target",
            ),
        )
        .outerjoin(
            TargetBrand,
            and_(
                TargetBrand.observation_id == Observation.id,
                TargetBrand.run_brand_scope_id == TargetScope.id,
            ),
        )
        .where(
            *_scope_observation_filters(scope),
            _sample_predicate("brand_directed_valid"),
        )
    ).one()
    if int(row.missing_target or 0) > 0:
        raise ValueError("successful brand analysis is missing target fact")
    if int(row.bad_label or 0) > 0:
        raise ValueError("unsupported target sentiment label")


def _sql_sentiment_metrics(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    group_by: tuple[str, ...],
    quality_by_group: dict[tuple[object, ...], MetricQuality],
) -> dict[str, list[MetricAggregate]]:
    if not scope.eligible.run_ids:
        overall = quality_by_group.get((), _empty_quality())
        return {
            code: [
                MetricAggregate(
                    metric_code=_require_definition(code).metric_code,
                    metric_version=_require_definition(code).metric_version,
                    group_key=(),
                    numerator=Decimal(0),
                    denominator=None,
                    metric_value=None,
                    data_status="unavailable",
                    quality=overall,
                )
            ]
            for code in metric_codes
        }

    BrandState = aliased(ObservationAnalysisState)
    SentimentState = aliased(ObservationAnalysisState)
    TargetBrand = aliased(ObservationBrand)
    TargetScope = aliased(RunBrandScope)
    group_cols = _group_columns(group_by)
    outcome_expr = _sentiment_outcome_sql_expr(
        brand_state=BrandState,
        target_brand=TargetBrand,
        sentiment_state=SentimentState,
    )
    sample_pred = _sample_predicate("brand_directed_valid")
    base = (
        select(
            *group_cols,
            outcome_expr.label("outcome"),
            func.count(func.distinct(Observation.id)).label("cnt"),
        )
        .select_from(Observation)
        .outerjoin(
            BrandState,
            and_(
                BrandState.observation_id == Observation.id,
                BrandState.analyzer_code == "brand",
                BrandState.observation_brand_id.is_(None),
            ),
        )
        .outerjoin(
            TargetScope,
            and_(
                TargetScope.run_id == Observation.run_id,
                TargetScope.brand_role == "target",
            ),
        )
        .outerjoin(
            TargetBrand,
            and_(
                TargetBrand.observation_id == Observation.id,
                TargetBrand.run_brand_scope_id == TargetScope.id,
            ),
        )
        .outerjoin(
            SentimentState,
            and_(
                SentimentState.observation_id == Observation.id,
                SentimentState.analyzer_code == "sentiment",
                SentimentState.observation_brand_id == TargetBrand.id,
            ),
        )
        .where(*_scope_observation_filters(scope), sample_pred)
    )
    if group_cols:
        stmt = base.group_by(*group_cols, outcome_expr)
    else:
        stmt = base.group_by(outcome_expr)

    counts: dict[tuple[object, ...], dict[str, int]] = {}
    for row in db.execute(stmt).all():
        n = len(group_cols)
        group_key = tuple(row[i] for i in range(n))
        outcome = str(row.outcome)
        if outcome == "__integrity_missing_target__":
            raise ValueError("successful brand analysis is missing target fact")
        if outcome == "__integrity_bad_label__":
            raise ValueError("unsupported target sentiment label")
        counts.setdefault(group_key, {})[outcome] = int(row.cnt or 0)

    # Ensure groups with quality but zero directed samples still emit.
    if not counts and not group_by:
        counts[()] = {}

    if group_by:
        for key in quality_by_group:
            counts.setdefault(key, {})

    out: dict[str, list[MetricAggregate]] = {code: [] for code in metric_codes}
    for group_key, outcome_counts in counts.items():
        quality = quality_by_group.get(
            () if not group_by else group_key,
            _empty_quality(),
        )
        denominator = sum(outcome_counts.values())
        incomplete = outcome_counts.get("unavailable", 0) > 0
        if quality.expected_count == 0 or (
            not group_by
            and quality.brand_directed_answer_count == 0
            and denominator == 0
        ):
            base_status: DataStatus = "unavailable"
        elif incomplete:
            base_status = "incomplete"
        else:
            base_status = "complete"

        for code in metric_codes:
            defn = _require_definition(code)
            if defn.executor_code == "sentiment_outcome_rate":
                outcome = str(defn.parameters["outcome"])
                numerator = outcome_counts.get(outcome, 0)
            else:
                polarity = str(defn.parameters["polarity"])
                matched = (
                    {"positive", "mixed"}
                    if polarity == "positive"
                    else {"negative", "mixed"}
                )
                numerator = sum(
                    outcome_counts.get(label, 0) for label in matched
                )
            # Presence metrics: unavailable when no sample (matches old Python).
            if defn.executor_code == "sentiment_presence_rate" and denominator == 0:
                status: DataStatus = "unavailable"
            elif denominator == 0:
                status = "unavailable"
            else:
                status = base_status
            out[code].append(
                MetricAggregate(
                    metric_code=defn.metric_code,
                    metric_version=defn.metric_version,
                    group_key=group_key,
                    numerator=Decimal(numerator),
                    denominator=Decimal(denominator) if denominator else None,
                    metric_value=_ratio(numerator, denominator),
                    data_status=status,
                    quality=quality if not group_by else quality,
                )
            )
    return out


# --- Ranking support (SQL histograms; no full Observation row-load) ---


def sql_organic_count(db: Session, scope: ObservationScope) -> int:
    if not scope.eligible.run_ids:
        return 0
    return int(
        db.execute(
            select(func.count(Observation.id)).where(
                *_scope_observation_filters(scope),
                _sample_predicate("organic_brand"),
            )
        ).scalar_one()
        or 0
    )


def sql_rank_histograms(
    db: Session,
    scope: ObservationScope,
    *,
    ranking_scope: Literal["configured", "all"],
) -> tuple[int, list[tuple[str, int | None, str, str, bool, bool, int, int]]]:
    """Return (organic_count, histogram rows).

    Histogram row:
    (identity_key, brand_id, brand_key, brand_name, is_target, is_configured, rank_no, count)
    """
    if not scope.eligible.run_ids:
        return 0, []

    sample = (
        select(Observation.id.label("id"), Observation.run_id.label("run_id"))
        .where(
            *_scope_observation_filters(scope),
            _sample_predicate("organic_brand"),
        )
        .cte("organic_obs")
    )
    organic_count = int(
        db.execute(select(func.count()).select_from(sample)).scalar_one() or 0
    )

    identity = case(
        (
            RunBrandScope.configured_brand_id_snapshot.is_not(None),
            func.concat(
                literal("brand:"),
                cast_str(RunBrandScope.configured_brand_id_snapshot),
            ),
        ),
        else_=func.concat(literal("provider:"), RunBrandScope.brand_key_snapshot),
    )
    filters = [
        ObservationBrand.is_mentioned.is_(True),
        ObservationBrand.rank_no.is_not(None),
    ]
    if ranking_scope == "configured":
        filters.append(RunBrandScope.is_configured.is_(True))

    stmt = (
        select(
            identity.label("identity_key"),
            RunBrandScope.configured_brand_id_snapshot.label("brand_id"),
            RunBrandScope.brand_key_snapshot.label("brand_key"),
            RunBrandScope.display_name_snapshot.label("brand_name"),
            (RunBrandScope.brand_role == "target").label("is_target"),
            RunBrandScope.is_configured.label("is_configured"),
            ObservationBrand.rank_no.label("rank_no"),
            func.count(func.distinct(sample.c.id)).label("obs_count"),
        )
        .select_from(sample)
        .join(ObservationBrand, ObservationBrand.observation_id == sample.c.id)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(*filters)
        .group_by(
            identity,
            RunBrandScope.configured_brand_id_snapshot,
            RunBrandScope.brand_key_snapshot,
            RunBrandScope.display_name_snapshot,
            RunBrandScope.brand_role,
            RunBrandScope.is_configured,
            ObservationBrand.rank_no,
        )
    )
    rows = []
    for row in db.execute(stmt).all():
        rows.append(
            (
                str(row.identity_key),
                int(row.brand_id) if row.brand_id is not None else None,
                str(row.brand_key),
                str(row.brand_name),
                bool(row.is_target),
                bool(row.is_configured),
                int(row.rank_no),
                int(row.obs_count),
            )
        )
    return organic_count, rows


def cast_str(col: ColumnElement) -> ColumnElement:
    return func.cast(col, String)


def sql_configured_brand_profiles(
    db: Session,
    scope: ObservationScope,
) -> list[tuple[int, str, str]]:
    """(brand_id, brand_name, category) for configured scopes in eligible runs."""
    if not scope.eligible.run_ids:
        return []
    rows = db.execute(
        select(RunBrandScope).where(
            RunBrandScope.run_id.in_(scope.eligible.run_ids),
            RunBrandScope.is_configured.is_(True),
            RunBrandScope.configured_brand_id_snapshot.is_not(None),
        )
    ).scalars().all()
    seen: set[int] = set()
    out: list[tuple[int, str, str]] = []
    for scope_row in rows:
        brand_id = scope_row.configured_brand_id_snapshot
        if brand_id is None or brand_id in seen:
            continue
        seen.add(brand_id)
        category = "target" if scope_row.brand_role == "target" else "competitor"
        out.append((brand_id, scope_row.display_name_snapshot, category))
    return out
