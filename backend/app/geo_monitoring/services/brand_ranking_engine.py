"""Brand ranking engine: ObservationScope → competition comprehensive ranks."""

from __future__ import annotations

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
    _brand_stat_members,
    _sql_member_stats_for_scope,
    sql_configured_brand_profiles,
    sql_rank_histograms,
)
from app.geo_monitoring.services.observation_scope import ObservationScope

RankingScope = Literal["configured", "all"]

_COLLECTION_SOURCE_MOLIZHISHU = "molizhishu"


def ranking_scope_for_collection_source(
    collection_source: str | None,
) -> RankingScope:
    """Map a run collection_source to comprehensive-ranking pool.

    Molizhishu runs rank all observed brands (including provider-only).
    Official / missing / unknown sources rank only configured brands.
    """
    if collection_source == _COLLECTION_SOURCE_MOLIZHISHU:
        return "all"
    return "configured"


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

    附加品牌比较范围时：配置品牌使用各自品牌专属自然样本分母（``brand:{id}``），
    provider-only 继续使用公共分母占位全池；零分母配置品牌保留行但不占名次。
    未附加范围时回退公共分母兼容读取。
    """
    if decay_factor is None:
        decay_factor = Decimal(
            str(METRIC_DEFINITIONS["rank_score"].parameters.get("decay_factor", "0.5"))
        )

    organic_count, hist_rows = sql_rank_histograms(
        db, scope, ranking_scope=ranking_scope
    )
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

    denominator_by_identity: dict[str, int] = {}
    members = _brand_stat_members(scope)
    if members is not None:
        member_stats = _sql_member_stats_for_scope(
            db,
            scope,
            members,
            "organic_brand",
            (METRIC_DEFINITIONS["mention_rate"],),
        )
        for member in members:
            denominator_by_identity[f"brand:{member.brand_id}"] = member_stats[
                member.key
            ].sample_den

    # 附加品牌比较范围时，当前配置成员（含无样本竞品）始终保留行以输出 null；
    # 未附加时沿用旧语义：configured 范围种子零行，all 范围仅已观察身份。
    include_unobserved = ranking_scope == "configured" or members is not None
    rows = compute_comprehensive_brand_ranks(
        tuple(histograms),
        denominator_by_identity=denominator_by_identity,
        provider_default_denominator=organic_count,
        configured_brands=tuple(configured_brands),
        decay_factor=decay_factor,
        include_unobserved_configured=include_unobserved,
    )

    if ranking_scope == "configured":
        rows = [row for row in rows if row.is_configured]

    return rows
