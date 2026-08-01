"""Brand ranking engine: ObservationScope → competition comprehensive ranks."""

from __future__ import annotations

from collections import defaultdict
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
from app.geo_monitoring.services.metric_engine import _load_context, _sample_bundles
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
    """
    ctx = _load_context(db, scope)
    sample = _sample_bundles(ctx.bundles, "organic_brand")
    organic_count = len(sample)

    if decay_factor is None:
        decay_factor = Decimal(
            str(METRIC_DEFINITIONS["rank_score"].parameters.get("decay_factor", "0.5"))
        )

    # Aggregate (brand_key → rank_no → observation count) and brand metadata
    hist_counts: dict[tuple[str, int], int] = defaultdict(int)
    meta: dict[str, dict] = {}

    for bundle in sample:
        for fact in bundle.brands:
            if not fact.row.is_mentioned or fact.row.rank_no is None:
                continue
            if ranking_scope == "configured" and not fact.scope.is_configured:
                continue
            # Prefer identity-stable key for histograms
            identity_key = (
                f"brand:{fact.scope.configured_brand_id_snapshot}"
                if fact.scope.configured_brand_id_snapshot is not None
                else f"provider:{fact.scope.brand_key_snapshot}"
            )
            hist_counts[(identity_key, fact.row.rank_no)] += 1
            if identity_key not in meta:
                meta[identity_key] = {
                    "brand_id": fact.scope.configured_brand_id_snapshot,
                    "brand_key": fact.scope.brand_key_snapshot,
                    "brand_name": fact.scope.display_name_snapshot,
                    "is_target": fact.scope.brand_role == "target",
                    "is_configured": fact.scope.is_configured,
                }

    histograms: list[ProviderRankHistogram] = []
    for (identity_key, rank_no), count in hist_counts.items():
        info = meta[identity_key]
        histograms.append(
            ProviderRankHistogram(
                brand_id=info["brand_id"],
                brand_key=info["brand_key"],
                brand_name=info["brand_name"],
                effective_rank=rank_no,
                observation_count=count,
                is_target=info["is_target"],
            )
        )

    configured_brands: list[BrandProfile] = []
    seen_brand_ids: set[int] = set()
    for scope_row in ctx.cohort_scopes:
        if not scope_row.is_configured:
            continue
        brand_id = scope_row.configured_brand_id_snapshot
        if brand_id is None or brand_id in seen_brand_ids:
            continue
        seen_brand_ids.add(brand_id)
        category = "target" if scope_row.brand_role == "target" else "competitor"
        configured_brands.append(
            BrandProfile(
                brand_id=brand_id,
                brand_name=scope_row.display_name_snapshot,
                category=category,
            )
        )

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
