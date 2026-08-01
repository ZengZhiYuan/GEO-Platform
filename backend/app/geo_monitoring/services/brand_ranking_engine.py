"""Brand ranking engine: ObservationScope → competition comprehensive ranks."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app.geo_monitoring.analysis.brands import BrandProfile
from app.geo_monitoring.analysis.comprehensive_rankings import (
    ComprehensiveBrandRank,
    ProviderRankHistogram,
    compute_comprehensive_brand_ranks,
)
from app.geo_monitoring.analysis.metric_registry import METRIC_DEFINITIONS
from app.geo_monitoring.services.metric_engine import (
    MetricAggregate,
    _BrandStat,
    _brand_aggregates_from_stats,
    _empty_quality,
    _require_definition,
    _sql_cohort_brand_keys,
    _sql_quality_by_group,
    sql_configured_brand_profiles,
    sql_organic_competitor_bundle,
    sql_rank_histograms,
)
from app.geo_monitoring.services.observation_scope import ObservationScope

RankingScope = Literal["configured", "all"]


def build_comprehensive_ranking(
    db: Session,
    scope: ObservationScope,
    *,
    ranking_scope: RankingScope = "configured",
    decay_factor: Decimal | None = None,
) -> list[ComprehensiveBrandRank]:
    """Compute competition comprehensive ranks inside an ObservationScope.

    Reuses ``metric_sort_key`` / ``assign_competition_ranks`` via
    ``compute_comprehensive_brand_ranks``. Provider-only brands appear only when
    ``ranking_scope="all"``. Configured ranking seeds unobserved configured brands
    as zero rows.

    Histograms and organic denominator are SQL-aggregated (no Observation row-load).
    """
    if decay_factor is None:
        decay_factor = Decimal(
            str(METRIC_DEFINITIONS["rank_score"].parameters.get("decay_factor", "0.5"))
        )

    organic_count, hist_rows = sql_rank_histograms(
        db, scope, ranking_scope=ranking_scope
    )
    return _ranks_from_histograms(
        db,
        scope,
        organic_count=organic_count,
        hist_rows=hist_rows,
        ranking_scope=ranking_scope,
        decay_factor=decay_factor,
    )


def build_competitor_ranking_and_brand_metrics(
    db: Session,
    scope: ObservationScope,
    *,
    ranking_scope: RankingScope = "configured",
    brand_metric_codes: Sequence[str] = ("mention_rate", "share_of_voice"),
    decay_factor: Decimal | None = None,
) -> tuple[list[ComprehensiveBrandRank], dict[str, MetricAggregate]]:
    """Competitor page bundle: shared organic CTE for ranking + mention/SOV."""
    if decay_factor is None:
        decay_factor = Decimal(
            str(METRIC_DEFINITIONS["rank_score"].parameters.get("decay_factor", "0.5"))
        )
    for code in brand_metric_codes:
        definition = _require_definition(code)
        if not definition.requires_brand:
            raise ValueError(f"{code} is not a brand metric")
        if definition.sample_scope != "organic_brand":
            raise ValueError(
                "competitor bundle only supports organic_brand brand metrics"
            )

    organic_count, incomplete, hist_rows, mention_obs = sql_organic_competitor_bundle(
        db, scope, ranking_scope=ranking_scope
    )
    ranks = _ranks_from_histograms(
        db,
        scope,
        organic_count=organic_count,
        hist_rows=hist_rows,
        ranking_scope=ranking_scope,
        decay_factor=decay_factor,
    )

    quality = _sql_quality_by_group(db, scope, ()).get((), _empty_quality())
    cohort = _sql_cohort_brand_keys(db, scope)
    stats: dict[str, _BrandStat] = {
        key: _BrandStat(
            mention_obs=count,
            sample_den=organic_count,
            incomplete=incomplete,
        )
        for key, count in mention_obs.items()
    }
    if not stats and (organic_count or incomplete):
        stats["__sample__"] = _BrandStat(
            sample_den=organic_count, incomplete=incomplete
        )

    out: dict[str, MetricAggregate] = {}
    definitions = [_require_definition(code) for code in brand_metric_codes]
    for definition in definitions:
        brand_rows = _brand_aggregates_from_stats(definition, cohort, quality, stats)
        if len(brand_metric_codes) == 1:
            out.update(brand_rows)
        else:
            for brand_key, aggregate in brand_rows.items():
                out[f"{definition.metric_code}:{brand_key}"] = aggregate
    return ranks, out


def _ranks_from_histograms(
    db: Session,
    scope: ObservationScope,
    *,
    organic_count: int,
    hist_rows: list[tuple[str, int | None, str, str, bool, bool, int, int]],
    ranking_scope: RankingScope,
    decay_factor: Decimal,
) -> list[ComprehensiveBrandRank]:
    histograms: list[ProviderRankHistogram] = []
    for (
        _identity_key,
        brand_id,
        brand_key,
        brand_name,
        is_target,
        _is_configured,
        rank_no,
        obs_count,
    ) in hist_rows:
        histograms.append(
            ProviderRankHistogram(
                brand_id=brand_id,
                brand_key=brand_key,
                brand_name=brand_name,
                effective_rank=rank_no,
                observation_count=obs_count,
                is_target=is_target,
            )
        )

    configured_brands = [
        BrandProfile(brand_id=brand_id, brand_name=brand_name, category=category)
        for brand_id, brand_name, category in sql_configured_brand_profiles(db, scope)
    ]

    include_unobserved = ranking_scope == "configured"
    rows = compute_comprehensive_brand_ranks(
        tuple(histograms),
        valid_answer_count=organic_count,
        configured_brands=tuple(configured_brands),
        decay_factor=decay_factor,
        include_unobserved_configured=include_unobserved,
    )

    if ranking_scope == "configured":
        rows = [row for row in rows if row.is_configured]

    return rows
