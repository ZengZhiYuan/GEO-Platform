"""全品牌综合排名纯计算测试。"""

from decimal import Decimal

from app.geo_monitoring.analysis.brands import BrandProfile, rank_value_for_position
from app.geo_monitoring.analysis.comprehensive_rankings import (
    ProviderRankHistogram,
    compute_comprehensive_brand_ranks,
    order_by_mention_count,
)


def test_rank_value_for_position_uses_decimal_exponential_decay():
    p = Decimal("0.65")
    assert rank_value_for_position(1, decay_factor=p) == Decimal("1")
    assert rank_value_for_position(2, decay_factor=p) == Decimal("0.65")
    assert rank_value_for_position(3, decay_factor=p) == Decimal("0.4225")


def test_comprehensive_rank_uses_all_observed_brands_and_seeds_configured_brands():
    histograms = (
        ProviderRankHistogram(1, "target", "目标品牌", 2, 4, True),
        ProviderRankHistogram(None, "unknown-a", "未知 A", 1, 2, False),
        ProviderRankHistogram(None, "unknown-a", "未知 A", 2, 2, False),
    )
    rows = compute_comprehensive_brand_ranks(
        histograms,
        valid_answer_count=10,
        configured_brands=(
            BrandProfile(1, "目标品牌", "target"),
            BrandProfile(2, "未出现竞品", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
    )

    by_key = {row.identity_key: row for row in rows}
    assert by_key["provider:unknown-a"].comprehensive_rank == 1
    assert by_key["brand:1"].comprehensive_rank == 2
    assert by_key["brand:2"].rank_score == Decimal("0.000000")
    assert by_key["brand:2"].rank_denominator == 10


def test_same_metric_tuple_gets_competition_rank():
    rows = compute_comprehensive_brand_ranks(
        (
            ProviderRankHistogram(None, "a", "A", 1, 1, False),
            ProviderRankHistogram(None, "b", "B", 2, 1, False),
            ProviderRankHistogram(None, "c", "C", 2, 1, False),
        ),
        valid_answer_count=1,
        configured_brands=(),
        decay_factor=Decimal("0.65"),
    )
    assert [(row.brand_key, row.comprehensive_rank) for row in rows] == [
        ("a", 1),
        ("b", 2),
        ("c", 2),
    ]


def test_comprehensive_rank_can_exclude_unobserved_configured_brands():
    rows = compute_comprehensive_brand_ranks(
        (
            ProviderRankHistogram(1, "target", "目标品牌", 1, 2, True),
            ProviderRankHistogram(None, "unknown", "未知品牌", 2, 1, False),
        ),
        valid_answer_count=2,
        configured_brands=(
            BrandProfile(1, "目标品牌", "target"),
            BrandProfile(2, "未出现竞品", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
        include_unobserved_configured=False,
    )

    assert [row.identity_key for row in rows] == ["brand:1", "provider:unknown"]


def test_order_by_mention_count_assigns_competition_ranks_and_stable_order():
    rows = compute_comprehensive_brand_ranks(
        (
            ProviderRankHistogram(None, "b", "B", 2, 3, False),
            ProviderRankHistogram(None, "a", "A", 1, 3, False),
            ProviderRankHistogram(None, "c", "C", 1, 1, False),
        ),
        valid_answer_count=3,
        configured_brands=(),
        decay_factor=Decimal("0.65"),
        include_unobserved_configured=False,
    )

    ranked = order_by_mention_count(rows)

    assert [(row.brand_name, rank) for row, rank in ranked] == [
        ("A", 1),
        ("B", 1),
        ("C", 3),
    ]
