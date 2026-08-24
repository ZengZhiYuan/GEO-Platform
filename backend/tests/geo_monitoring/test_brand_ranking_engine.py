"""Task 11: brand ranking engine — competition ranking + ranking_scope."""

from __future__ import annotations

from decimal import Decimal

from app.geo_monitoring.analysis.comprehensive_rankings import (
    assign_competition_ranks,
    metric_sort_key,
)
from app.geo_monitoring.services.brand_ranking_engine import (
    build_comprehensive_ranking,
    ranking_scope_for_collection_source,
)
from tests.geo_monitoring.test_metric_engine import golden_scope  # noqa: F401


def test_build_comprehensive_ranking_reuses_competition_sort_key(golden_scope):
    rows = build_comprehensive_ranking(
        golden_scope.db,
        golden_scope.full_scope,
        ranking_scope="configured",
    )
    assert rows
    # Unobserved configured competitor must appear as zero row
    by_name = {row.brand_name: row for row in rows}
    assert "未观测竞品" in by_name
    assert by_name["未观测竞品"].rank_observation_count == 0
    assert by_name["未观测竞品"].rank_score == Decimal("0.000000")

    # Provider-only must NOT appear in configured ranking_scope
    assert all(row.is_configured for row in rows)

    ordered_keys = [
        metric_sort_key(
            rank_score=row.rank_score,
            rank_coverage_rate=row.rank_coverage_rate,
            rank_observation_count=row.rank_observation_count,
            average_rank=row.average_rank,
        )
        for row in rows
    ]
    assert ordered_keys == sorted(ordered_keys)
    ranks = assign_competition_ranks(ordered_keys)
    assert [row.comprehensive_rank for row in rows] == ranks


def test_provider_only_appears_only_in_all_ranking_scope(golden_scope):
    configured = build_comprehensive_ranking(
        golden_scope.db,
        golden_scope.full_scope,
        ranking_scope="configured",
    )
    everyone = build_comprehensive_ranking(
        golden_scope.db,
        golden_scope.full_scope,
        ranking_scope="all",
    )
    assert all(row.is_configured for row in configured)
    assert any(not row.is_configured for row in everyone)
    provider_rows = [row for row in everyone if not row.is_configured]
    assert provider_rows
    assert all(row.brand_name == "未知乐园" for row in provider_rows)


def test_quality_scope_sov_ranking_uses_organic_denominator(golden_scope):
    rows = build_comprehensive_ranking(
        golden_scope.db,
        golden_scope.scope,
        ranking_scope="configured",
    )
    # Quality scope organic_brand count = 4 (valid and not contains_brand)
    assert rows[0].rank_denominator == 4


def test_ranking_scope_for_collection_source_molizhishu_is_all():
    assert ranking_scope_for_collection_source("molizhishu") == "all"


def test_ranking_scope_for_collection_source_official_and_empty_are_configured():
    assert ranking_scope_for_collection_source("official") == "configured"
    assert ranking_scope_for_collection_source(None) == "configured"
    assert ranking_scope_for_collection_source("") == "configured"
