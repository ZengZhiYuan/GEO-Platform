"""品牌级指标测试。"""

from decimal import Decimal

import pytest

from app.geo_monitoring.analysis.brands import (
    BrandProfile,
    compute_average_mention_rank,
    compute_brand_mention_count,
    compute_brand_metrics_rows,
    compute_brand_score,
    compute_positive_neutral_sentiment,
    compute_rank_competitiveness,
    compute_sentiment_rates,
    compute_share_of_voice,
)
from app.geo_monitoring.analysis.dto import BrandMentionInput
from tests.geo_monitoring.analysis.conftest import (
    COMPETITOR_A_ID,
    COMPETITOR_B_ID,
    TARGET_BRAND_ID,
    make_answer,
    mention,
)


def test_average_mention_rank_requires_mention_for_molizhishu():
    # molizhishu：文本未提及（is_mentioned=False）的品牌不参与平均排名；
    # provider 排名仅在文本提及时生效
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=2),
            ),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=4,
                ),
            ),
        ),
        make_answer(
            answer_id=3,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=None),
            ),
        ),
    ]
    average = compute_average_mention_rank(answers, TARGET_BRAND_ID)
    assert average == Decimal("4")  # 仅 answer2（提及+排名 4）参与


def test_average_mention_rank_local_still_uses_relative_first_position():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=10),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=10),
                mention(TARGET_BRAND_ID, first_position=0),
            ),
        ),
    ]
    average = compute_average_mention_rank(answers, TARGET_BRAND_ID)
    # 本地相对排名：answer1=2, answer2=1 → 平均 1.5
    assert average == Decimal("1.5")


def _mention(
    brand_id: int,
    *,
    mentioned: bool = True,
    mention_count: int = 1,
    first_position: int | None = 0,
    sentiment: str | None = None,
) -> BrandMentionInput:
    return BrandMentionInput(
        brand_id=brand_id,
        is_mentioned=mentioned,
        mention_count=mention_count,
        first_position=first_position,
        sentiment=sentiment,
    )


def test_brand_mention_count_sums_all_occurrences():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(_mention(TARGET_BRAND_ID, mention_count=3),),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(_mention(TARGET_BRAND_ID, mention_count=2),),
        ),
        make_answer(
            answer_id=3,
            brand_mentions=(_mention(TARGET_BRAND_ID, mentioned=False, mention_count=0),),
        ),
    ]

    assert compute_brand_mention_count(answers, TARGET_BRAND_ID) == 5


def test_brand_mention_rate_is_percentage_of_valid_conversations():
    answers = [
        make_answer(answer_id=1, brand_mentions=(_mention(TARGET_BRAND_ID),)),
        make_answer(answer_id=2, brand_mentions=(_mention(COMPETITOR_A_ID),)),
        make_answer(answer_id=3, brand_mentions=()),
        make_answer(answer_id=4, task_status="failed", brand_mentions=(_mention(TARGET_BRAND_ID),)),
    ]
    rows = compute_brand_metrics_rows(
        answers,
        brands=(
            BrandProfile(TARGET_BRAND_ID, "Target", "target"),
            BrandProfile(COMPETITOR_A_ID, "CompA", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
    )
    target = next(row for row in rows if row.brand_id == TARGET_BRAND_ID)
    assert target.mention_conversation_count == 1
    assert target.mention_rate.denominator == 3
    assert target.mention_rate_percent == Decimal("33.333300")


def test_average_mention_rank_uses_first_position_order():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                _mention(COMPETITOR_A_ID, first_position=5),
                _mention(TARGET_BRAND_ID, first_position=20),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(
                _mention(TARGET_BRAND_ID, first_position=1),
                _mention(COMPETITOR_A_ID, first_position=30),
            ),
        ),
    ]

    assert compute_average_mention_rank(answers, TARGET_BRAND_ID) == Decimal("1.5")


def test_share_of_voice_counts_each_conversation_once_per_brand():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                _mention(TARGET_BRAND_ID, mention_count=5),
                _mention(COMPETITOR_A_ID, mention_count=2),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(_mention(TARGET_BRAND_ID, mention_count=1),),
        ),
    ]

    sov = compute_share_of_voice(
        answers,
        brand_ids=(TARGET_BRAND_ID, COMPETITOR_A_ID),
    )
    assert sov[TARGET_BRAND_ID] == Decimal("0.666667")
    assert sov[COMPETITOR_A_ID] == Decimal("0.333333")


@pytest.mark.parametrize(
    ("sentiments", "expected_percent"),
    [
        (("positive", "neutral"), Decimal("100")),
        (("positive", "negative"), Decimal("50")),
        (("negative", "negative"), Decimal("0")),
    ],
)
def test_positive_neutral_sentiment_rate(sentiments, expected_percent):
    answers = [
        make_answer(
            answer_id=index + 1,
            brand_mentions=(
                _mention(TARGET_BRAND_ID, sentiment=sentiment),
            ),
        )
        for index, sentiment in enumerate(sentiments)
    ]

    result = compute_positive_neutral_sentiment(answers, TARGET_BRAND_ID)
    assert result.rate == expected_percent / Decimal("100")


def test_brand_score_combines_weighted_components():
    score = compute_brand_score(
        mention_rate_percent=Decimal("40"),
        mention_count=10,
        average_mention_rank=Decimal("2"),
        positive_neutral_sentiment_percent=Decimal("80"),
    )
    assert score == Decimal("36.900000")


def test_brand_metrics_rows_limits_avg_rank_display_to_top_brands():
    brands = tuple(
        BrandProfile(brand_id, f"Brand{brand_id}", "discovered")
        for brand_id in range(1, 24)
    )
    answers = [
        make_answer(
            answer_id=brand_id,
            brand_mentions=(_mention(brand_id, first_position=0),),
        )
        for brand_id in range(1, 24)
    ]

    rows = compute_brand_metrics_rows(
        answers,
        brands=brands,
        decay_factor=Decimal("0.65"),
        avg_rank_display_limit=20,
    )
    included = [row for row in rows if row.include_in_avg_rank_display]
    assert len(included) == 20
    assert all(row.average_mention_rank is not None for row in included)
    excluded = next(row for row in rows if row.brand_id == 23)
    assert excluded.include_in_avg_rank_display is False


@pytest.mark.parametrize(
    ("sentiments", "expected_positive", "expected_neutral", "expected_negative"),
    [
        (("positive", "neutral"), Decimal("0.5"), Decimal("0.5"), Decimal("0")),
        (("positive", "negative"), Decimal("0.5"), Decimal("0"), Decimal("0.5")),
        (("negative", "negative"), Decimal("0"), Decimal("0"), Decimal("1")),
        ((), None, None, None),
    ],
)
def test_sentiment_rates_aggregate_by_mentioned_conversations(
    sentiments, expected_positive, expected_neutral, expected_negative
):
    answers = [
        make_answer(
            answer_id=index + 1,
            brand_mentions=(_mention(TARGET_BRAND_ID, sentiment=sentiment),),
        )
        for index, sentiment in enumerate(sentiments)
    ]

    rates = compute_sentiment_rates(answers, TARGET_BRAND_ID)
    assert rates["positive_rate"].rate == expected_positive
    assert rates["neutral_rate"].rate == expected_neutral
    assert rates["negative_rate"].rate == expected_negative


def test_sentiment_rates_ignore_unmentioned_and_invalid_answers():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(_mention(TARGET_BRAND_ID, sentiment="positive"),),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(_mention(TARGET_BRAND_ID, mentioned=False),),
        ),
        make_answer(
            answer_id=3,
            task_status="failed",
            brand_mentions=(_mention(TARGET_BRAND_ID, sentiment="negative"),),
        ),
    ]

    rates = compute_sentiment_rates(answers, TARGET_BRAND_ID)
    assert rates["positive_rate"].numerator == 1
    assert rates["positive_rate"].denominator == 1
    assert rates["positive_rate"].rate == Decimal("1")
    assert rates["neutral_rate"].rate == Decimal("0")
    assert rates["negative_rate"].rate == Decimal("0")


def test_brand_mention_count_sums_mention_count_field_only():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(_mention(TARGET_BRAND_ID, mention_count=0),),
        ),
    ]
    assert compute_brand_mention_count(answers, TARGET_BRAND_ID) == 0


def test_brand_metrics_rows_are_idempotent():
    brands = (
        BrandProfile(TARGET_BRAND_ID, "Target", "target"),
        BrandProfile(COMPETITOR_A_ID, "CompA", "competitor"),
        BrandProfile(COMPETITOR_B_ID, "CompB", "discovered"),
    )
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                _mention(TARGET_BRAND_ID, mention_count=2, first_position=1, sentiment="positive"),
                _mention(COMPETITOR_A_ID, first_position=10),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(_mention(COMPETITOR_B_ID, first_position=0, sentiment="neutral"),),
        ),
    ]
    first = compute_brand_metrics_rows(answers, brands=brands, decay_factor=Decimal("0.65"))
    second = compute_brand_metrics_rows(answers, brands=brands, decay_factor=Decimal("0.65"))
    assert first == second


def test_rank_competitiveness_penalizes_missing_ranks():
    sparse = [
        make_answer(
            answer_id=1,
            brand_mentions=(mention(TARGET_BRAND_ID, first_position=0),),
        ),
        *(make_answer(answer_id=index, brand_mentions=()) for index in range(2, 11)),
    ]
    broad = [
        *(
            make_answer(
                answer_id=index,
                brand_mentions=(
                    mention(COMPETITOR_A_ID, first_position=0),
                    mention(TARGET_BRAND_ID, first_position=10),
                ),
            )
            for index in range(11, 20)
        ),
        make_answer(answer_id=20, brand_mentions=()),
    ]

    # p=0.65：稀疏第 1（价值 0.65^0=1）/10 = 0.1；广覆盖 9 个第 2（0.65^1=0.65 → 9×0.65=5.85）/10 = 0.585
    sparse_metric = compute_rank_competitiveness(
        sparse, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )
    broad_metric = compute_rank_competitiveness(
        broad, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert sparse_metric.rank_value_sum == Decimal("1.000000")
    assert sparse_metric.observation_count == 1
    assert sparse_metric.denominator == 10
    assert sparse_metric.coverage_rate == Decimal("0.1000")
    assert sparse_metric.score == Decimal("0.100000")
    assert sparse_metric.decay_factor == Decimal("0.65")
    assert broad_metric.rank_value_sum == Decimal("5.850000")
    assert broad_metric.observation_count == 9
    assert broad_metric.denominator == 10
    assert broad_metric.coverage_rate == Decimal("0.9000")
    assert broad_metric.score == Decimal("0.585000")
    assert broad_metric.decay_factor == Decimal("0.65")


def test_rank_competitiveness_two_second_places_beat_one_first_place():
    two_seconds = [
        *(
            make_answer(
                answer_id=index,
                brand_mentions=(
                    mention(COMPETITOR_A_ID, first_position=0),
                    mention(TARGET_BRAND_ID, first_position=10),
                ),
            )
            for index in range(1, 3)
        ),
        *(make_answer(answer_id=index, brand_mentions=()) for index in range(3, 11)),
    ]
    one_first = [
        make_answer(
            answer_id=1,
            brand_mentions=(mention(TARGET_BRAND_ID, first_position=0),),
        ),
        *(make_answer(answer_id=index, brand_mentions=()) for index in range(2, 11)),
    ]

    seconds_metric = compute_rank_competitiveness(
        two_seconds, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )
    first_metric = compute_rank_competitiveness(
        one_first, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    # 2 个第 2：rank_value_sum = 2×0.65 = 1.30，score = 0.130000 > 1 个第 1 的 0.100000
    assert seconds_metric.rank_value_sum == Decimal("1.300000")
    assert seconds_metric.score == Decimal("0.130000")
    assert first_metric.score == Decimal("0.100000")
    assert seconds_metric.score > first_metric.score


@pytest.mark.parametrize(
    ("rank", "expected_value"),
    [
        (3, Decimal("0.422500")),  # 0.65^2
        (5, Decimal("0.178506")),  # 0.65^4 = 0.17850625 → ROUND_HALF_UP 6 位
    ],
)
def test_rank_competitiveness_single_rank_value_follows_exponential_decay(rank, expected_value):
    # 用 molizhishu effective_rank 精确指定排名，避免本地相对排名被品牌数量限制
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=True, effective_rank=rank),
            ),
        ),
    ]

    metric = compute_rank_competitiveness(
        answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert metric.rank_value_sum == expected_value
    assert metric.observation_count == 1
    assert metric.score == expected_value  # denominator=1


def test_rank_competitiveness_distinguishes_zero_from_no_denominator():
    no_ranks = [make_answer(answer_id=1, brand_mentions=())]
    no_valid_answers = [
        make_answer(answer_id=2, task_status="failed", brand_mentions=())
    ]

    zero = compute_rank_competitiveness(
        no_ranks, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )
    missing = compute_rank_competitiveness(
        no_valid_answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert zero.score == Decimal("0.000000")
    assert zero.coverage_rate == Decimal("0.0000")
    assert zero.denominator == 1
    assert zero.decay_factor == Decimal("0.65")
    assert missing.score is None
    assert missing.coverage_rate is None
    assert missing.denominator == 0
    assert missing.decay_factor == Decimal("0.65")


def test_rank_competitiveness_requires_mention_for_molizhishu():
    # molizhishu：未提及品牌即使有 effective_rank 也不贡献排名价值
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(TARGET_BRAND_ID, mentioned=False, effective_rank=2),
            ),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=2,
                ),
            ),
        ),
    ]

    # p=0.65：仅 answer2 的 effective_rank=2 → 0.65^1 = 0.65；score = 0.65/2 = 0.325
    metric = compute_rank_competitiveness(
        answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    assert metric.rank_value_sum == Decimal("0.650000")
    assert metric.observation_count == 1
    assert metric.denominator == 2
    assert metric.coverage_rate == Decimal("0.5000")
    assert metric.score == Decimal("0.325000")


def test_rank_competitiveness_decay_factor_override_uses_supplied_p():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=10),
            ),
        ),
    ]

    # p=0.70：第 2 名价值 = 0.70^1 = 0.70，score = 0.70/1 = 0.700000
    metric = compute_rank_competitiveness(
        answers, TARGET_BRAND_ID, decay_factor=Decimal("0.70")
    )

    assert metric.rank_value_sum == Decimal("0.700000")
    assert metric.score == Decimal("0.700000")
    assert metric.decay_factor == Decimal("0.70")
    # observation_count / coverage_rate 不受 p 影响
    assert metric.observation_count == 1
    assert metric.coverage_rate == Decimal("1.0000")


def test_rank_competitiveness_uses_decimal_without_float_pollution():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=10),
            ),
        ),
    ]

    metric = compute_rank_competitiveness(
        answers, TARGET_BRAND_ID, decay_factor=Decimal("0.65")
    )

    # 所有数值字段必须为 Decimal，计算链路不得混入 float
    assert isinstance(metric.rank_value_sum, Decimal)
    assert isinstance(metric.coverage_rate, Decimal)
    assert isinstance(metric.score, Decimal)
    assert isinstance(metric.decay_factor, Decimal)
