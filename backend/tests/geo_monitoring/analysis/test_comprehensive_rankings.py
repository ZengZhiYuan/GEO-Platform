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
        provider_default_denominator=10,
            denominator_by_identity={},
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
        provider_default_denominator=1,
            denominator_by_identity={},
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
        provider_default_denominator=2,
            denominator_by_identity={},
        configured_brands=(
            BrandProfile(1, "目标品牌", "target"),
            BrandProfile(2, "未出现竞品", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
        include_unobserved_configured=False,
    )

    assert [row.identity_key for row in rows] == ["brand:1", "provider:unknown"]


def test_order_by_mention_count_assigns_dense_ranks_and_stable_order():
    rows = compute_comprehensive_brand_ranks(
        (
            ProviderRankHistogram(None, "b", "B", 2, 3, False),
            ProviderRankHistogram(None, "a", "A", 1, 3, False),
            ProviderRankHistogram(None, "c", "C", 1, 1, False),
        ),
        provider_default_denominator=3,
            denominator_by_identity={},
        configured_brands=(),
        decay_factor=Decimal("0.65"),
        include_unobserved_configured=False,
    )

    ranked = order_by_mention_count(rows)

    # 稠密排名：相同提及数共享名次且并列后不跳号（A、B 并列第 1，C 紧接第 2）
    assert [(row.brand_name, rank) for row, rank in ranked] == [
        ("A", 1),
        ("B", 1),
        ("C", 2),
    ]


def test_assign_dense_ranks_does_not_skip_after_ties():
    # 回归：原 competition ranking 在多并列下会跳号（如 1,2,2,4,4,4,4,8），
    # 稠密排名并列后不跳号，应为 1,2,2,3,3,3,3,4。
    from app.geo_monitoring.analysis.comprehensive_rankings import (
        assign_dense_ranks,
    )

    # 8 个观测值：两组并列后接连续并列，模拟用户反馈的 12244448 序列
    sorted_keys = [
        (1,),      # rank 1
        (2,),      # rank 2
        (2,),      # rank 2
        (4,),      # rank 3（不跳到 4）
        (4,),      # rank 3
        (4,),      # rank 3
        (4,),      # rank 3
        (8,),      # rank 4（不跳到 8）
    ]

    assert assign_dense_ranks(sorted_keys) == [1, 2, 2, 3, 3, 3, 3, 4]
