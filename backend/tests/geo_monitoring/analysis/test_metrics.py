"""确定性核心指标测试。"""

from decimal import Decimal

import pytest

from app.geo_monitoring.analysis.brands import BrandProfile
from app.geo_monitoring.analysis.dto import AnswerInput
from app.geo_monitoring.analysis.metrics import (
    compute_brand_rank_rate,
    compute_brand_visibility,
    compute_citation_rate,
    compute_platform_metrics,
    compute_recommendation_rate,
    compute_target_extended_metrics,
    filter_valid_answers,
    is_valid_answer,
    normalize_metric_text,
)
from app.geo_monitoring.analysis.scopes import filter_organic_brand_answers
from tests.geo_monitoring.analysis.conftest import (
    COMPETITOR_A_ID,
    TARGET_BRAND_ID,
    citation,
    make_answer,
    mention,
)


@pytest.mark.parametrize(
    ("task_status", "text", "expected"),
    [
        ("success", "有内容", True),
        ("success", "  \n\t  ", False),
        ("failed", "有内容", False),
        ("cancelled", "有内容", False),
        ("success", "", False),
    ],
)
def test_is_valid_answer(task_status, text, expected):
    answer = make_answer(
        answer_id=1,
        task_status=task_status,
        normalized_text=text,
    )
    assert is_valid_answer(answer) is expected


@pytest.mark.parametrize(
    ("numerator", "denominator", "expected"),
    [
        (0, 0, None),
        (2, 4, Decimal("0.5")),
        (1, 3, Decimal("0.333333")),
    ],
)
def test_compute_brand_visibility_rate(numerator, denominator, expected):
    answers = [
        make_answer(
            answer_id=index,
            brand_mentions=(mention(TARGET_BRAND_ID, mentioned=index < numerator),),
        )
        for index in range(denominator)
    ]
    if denominator == 0:
        answers = []

    result = compute_brand_visibility(answers, target_brand_id=TARGET_BRAND_ID)
    assert result.numerator == numerator
    assert result.denominator == denominator
    if expected is None:
        assert result.rate is None
    else:
        assert result.rate == expected


def test_brand_visibility_uses_only_valid_answers():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(mention(TARGET_BRAND_ID),),
        ),
        make_answer(
            answer_id=2,
            task_status="failed",
            brand_mentions=(mention(TARGET_BRAND_ID),),
        ),
        make_answer(
            answer_id=3,
            normalized_text="   ",
            brand_mentions=(mention(TARGET_BRAND_ID),),
        ),
    ]

    result = compute_brand_visibility(answers, target_brand_id=TARGET_BRAND_ID)
    assert result.numerator == 1
    assert result.denominator == 1
    assert result.rate == Decimal("1")


def test_compute_brand_rank_rate_counts_top1_and_top3_valid_answers():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(TARGET_BRAND_ID, first_position=0),
                mention(COMPETITOR_A_ID, first_position=12),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=8),
            ),
        ),
        make_answer(
            answer_id=3,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(3, first_position=3),
                mention(TARGET_BRAND_ID, first_position=20),
            ),
        ),
        make_answer(
            answer_id=4,
            brand_mentions=(mention(COMPETITOR_A_ID, first_position=0),),
        ),
        make_answer(
            answer_id=5,
            task_status="failed",
            brand_mentions=(mention(TARGET_BRAND_ID, first_position=0),),
        ),
    ]

    top1 = compute_brand_rank_rate(
        answers,
        target_brand_id=TARGET_BRAND_ID,
        max_rank=1,
    )
    top3 = compute_brand_rank_rate(
        answers,
        target_brand_id=TARGET_BRAND_ID,
        max_rank=3,
    )

    assert top1.numerator == 1
    assert top1.denominator == 4
    assert top1.rate == Decimal("0.25")
    assert top3.numerator == 3
    assert top3.denominator == 4
    assert top3.rate == Decimal("0.75")


@pytest.mark.parametrize(
    ("citations", "expected_numerator"),
    [
        ((), 0),
        ((citation(1, url="https://example.com/a", domain="example.com"),), 1),
        (
            (
                citation(1, url="https://example.com/a", domain="example.com"),
                citation(2, url="https://example.com/b", domain="example.com"),
            ),
            1,
        ),
        ((citation(1, title="无链接"),), 0),
    ],
)
def test_compute_citation_rate(citations, expected_numerator):
    answers = [
        make_answer(answer_id=1, citations=citations),
        make_answer(answer_id=2, citations=()),
    ]

    result = compute_citation_rate(answers)
    assert result.numerator == expected_numerator
    assert result.denominator == 2
    assert result.rate == Decimal(str(expected_numerator / 2))


def test_citation_rate_zero_denominator_returns_null():
    result = compute_citation_rate([])
    assert result.numerator == 0
    assert result.denominator == 0
    assert result.rate is None


@pytest.mark.parametrize(
    ("text", "expected_rule"),
    [
        ("我推荐 ScenicBrand 作为首选", True),
        ("I recommend ScenicBrand for travel", True),
        ("ScenicBrand is mentioned but not preferred", False),
        ("推荐 COMPETITOR 更合适", False),
    ],
)
def test_recommendation_rate_rule_detection(text, expected_rule):
    answers = [
        make_answer(
            answer_id=1,
            normalized_text=text,
            brand_mentions=(mention(TARGET_BRAND_ID),),
        )
    ]

    result = compute_recommendation_rate(
        answers,
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="ScenicBrand",
        target_aliases=("Scenic",),
    )
    assert result.rule_numerator == (1 if expected_rule else 0)
    assert result.agent_numerator == 0
    assert result.combined_numerator == (1 if expected_rule else 0)


def test_recommendation_rate_keeps_rule_and_agent_sources_separate():
    answers = [
        make_answer(
            answer_id=1,
            normalized_text="plain mention of ScenicBrand",
            brand_mentions=(mention(TARGET_BRAND_ID),),
            agent_recommendation=True,
        ),
        make_answer(
            answer_id=2,
            normalized_text="我推荐 ScenicBrand",
            brand_mentions=(mention(TARGET_BRAND_ID),),
            agent_recommendation=False,
        ),
    ]

    result = compute_recommendation_rate(
        answers,
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="ScenicBrand",
        target_aliases=(),
    )
    assert result.rule_numerator == 1
    assert result.agent_numerator == 1
    assert result.combined_numerator == 2
    assert result.rule_rate == Decimal("0.5")
    assert result.agent_rate == Decimal("0.5")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ＳｃｅｎｉｃＢｒａｎｄ", "ScenicBrand"),
        ("推荐　ScenicBrand", "推荐 ScenicBrand"),
    ],
)
def test_normalize_metric_text_handles_fullwidth(raw, expected):
    assert normalize_metric_text(raw) == expected


def test_filter_valid_answers_is_stable():
    answers = [
        make_answer(answer_id=1),
        make_answer(answer_id=2, task_status="failed"),
    ]
    assert [item.answer_id for item in filter_valid_answers(answers)] == [1]


def test_compute_brand_rank_rate_top10_uses_relative_rank():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=15),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(mention(TARGET_BRAND_ID, first_position=0),),
        ),
        make_answer(
            answer_id=3,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(3, first_position=1),
                mention(4, first_position=2),
                mention(5, first_position=3),
                mention(6, first_position=4),
                mention(7, first_position=5),
                mention(8, first_position=6),
                mention(9, first_position=7),
                mention(10, first_position=8),
                mention(11, first_position=9),
                mention(TARGET_BRAND_ID, first_position=10),
            ),
        ),
    ]

    top10 = compute_brand_rank_rate(
        answers,
        target_brand_id=TARGET_BRAND_ID,
        max_rank=10,
    )
    assert top10.numerator == 2
    assert top10.denominator == 3
    assert top10.rate == Decimal("0.666667")


def test_compute_target_extended_metrics_covers_empty_multi_brand_and_mentions():
    empty = compute_target_extended_metrics(
        [],
        sentiment_answers=[],
        target_brand_id=TARGET_BRAND_ID,
        brand_ids=(TARGET_BRAND_ID, COMPETITOR_A_ID),
        decay_factor=Decimal("0.65"),
    )
    assert empty["average_mention_rank"] is None
    assert empty["share_of_voice"] is None
    assert empty["brand_mention_total_count"] == 0
    assert empty["brand_top10_mention_rate"].rate is None
    assert empty["positive_rate"].rate is None

    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(TARGET_BRAND_ID, mention_count=3, first_position=2, sentiment="positive"),
                mention(COMPETITOR_A_ID, first_position=0),
            ),
        ),
        make_answer(
            answer_id=2,
            brand_mentions=(
                mention(TARGET_BRAND_ID, mention_count=2, first_position=1, sentiment="neutral"),
                mention(COMPETITOR_A_ID, first_position=5),
            ),
        ),
        make_answer(
            answer_id=3,
            brand_mentions=(mention(COMPETITOR_A_ID, first_position=0),),
        ),
    ]
    # 该测试构造的样本均为 contains_brand=False（默认），故 brand 与 sentiment 池一致。
    # 显式分别传参以验证签名拆分。
    extended = compute_target_extended_metrics(
        answers,
        sentiment_answers=answers,
        target_brand_id=TARGET_BRAND_ID,
        brand_ids=(TARGET_BRAND_ID, COMPETITOR_A_ID),
        decay_factor=Decimal("0.65"),
    )
    assert extended["average_mention_rank"] == Decimal("1.5")
    assert extended["share_of_voice"] == Decimal("0.400000")
    assert extended["brand_mention_total_count"] == 5
    assert extended["brand_top10_mention_rate"].numerator == 2
    assert extended["brand_top10_mention_rate"].denominator == 3
    assert extended["positive_rate"].rate == Decimal("0.5")
    assert extended["neutral_rate"].rate == Decimal("0.5")
    assert extended["negative_rate"].rate == Decimal("0")


def test_brand_rank_rate_uses_effective_rank_for_molizhishu():
    # molizhishu：TopN 基于 effective_rank（provider 绝对排名），不回退本地相对排名；
    # 无 provider 排名的回答即使本地 first_position 存在也不进入分子。
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(
                mention(
                    TARGET_BRAND_ID,
                    mentioned=True,
                    first_position=0,
                    effective_rank=5,
                ),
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
                    effective_rank=None,
                ),
            ),
        ),
    ]
    top1 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=1
    )
    top10 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=10
    )
    # answer1 本地相对排名 1（first_position=0），但 effective_rank=5：不回退本地
    assert top1.numerator == 0
    assert top1.denominator == 2
    # answer1 提及且排名 5 ≤ 10 计入；answer2 无 provider 排名不计入
    assert top10.numerator == 1
    assert top10.denominator == 2


def test_brand_rank_rate_molizhishu_excludes_unmentioned_answers():
    # 未在文本中提及、仅 provider 给出排名 ≤ N 的回答不得计入 TopN 分子
    # （TopN 口径 = 文本被提及 且 排名进前 N，保证 TopN 率不超过提及率）
    answers = [
        make_answer(
            answer_id=1,
            rank_source="molizhishu",
            brand_mentions=(mention(TARGET_BRAND_ID, mentioned=False, effective_rank=1),),
        ),
        make_answer(
            answer_id=2,
            rank_source="molizhishu",
            brand_mentions=(mention(TARGET_BRAND_ID, mentioned=False, effective_rank=10),),
        ),
    ]
    top1 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=1
    )
    top10 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=10
    )
    assert top1.numerator == 0
    assert top1.denominator == 2
    assert top10.numerator == 0
    assert top10.denominator == 2


def test_brand_rank_rate_local_still_uses_relative_first_position():
    # 非 molizhishu：保持本地相对排名口径
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=5),
            ),
        ),
    ]
    top1 = compute_brand_rank_rate(
        answers, target_brand_id=TARGET_BRAND_ID, max_rank=1
    )
    assert top1.numerator == 0  # 目标品牌本地相对排名为 2
    assert top1.denominator == 1


def test_compute_platform_metrics_is_idempotent():
    answers = [
        make_answer(
            answer_id=1,
            brand_mentions=(mention(TARGET_BRAND_ID), mention(COMPETITOR_A_ID)),
            citations=(citation(1, url="https://official.example", domain="official.example"),),
        ),
        make_answer(
            answer_id=2,
            prompt_id=102,
            brand_mentions=(mention(COMPETITOR_A_ID),),
            citations=(),
        ),
    ]
    first = compute_platform_metrics(
        answers,
        platform_code="qwen",
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="ScenicBrand",
        target_aliases=("Scenic",),
        competitor_brand_ids=(COMPETITOR_A_ID,),
        official_domain="official.example",
        decay_factor=Decimal("0.65"),
    )
    second = compute_platform_metrics(
        answers,
        platform_code="qwen",
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="ScenicBrand",
        target_aliases=("Scenic",),
        competitor_brand_ids=(COMPETITOR_A_ID,),
        official_domain="official.example",
        decay_factor=Decimal("0.65"),
    )
    assert first == second
    assert first.valid_answer_count == 2
    # 两条回答 contains_brand 默认 False（自然池），故品牌指标池==全量池
    assert first.brand_metric_answer_count == 2
    assert first.excluded_brand_answer_count == 0
    assert first.brand_visibility.numerator == 1
    assert first.brand_top1_mention_rate.numerator == 1
    assert first.brand_top3_mention_rate.numerator == 1
    assert first.citation_rate.numerator == 1
    assert first.competitor_advantage_gap == Decimal("-0.5")
    assert first.average_mention_rank == Decimal("1")
    assert first.share_of_voice == Decimal("0.333333")
    assert first.brand_mention_total_count == 1
    assert first.brand_top10_mention_rate.numerator == 1
    assert first.positive_rate.denominator == 1


def test_compute_platform_metrics_exposes_target_brand_rank_competitiveness():
    answers = [
        make_answer(
            answer_id=1,
            platform_code="qwen",
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=5),
            ),
        ),
        make_answer(
            answer_id=2,
            platform_code="qwen",
            brand_mentions=(),
        ),
    ]
    metrics = compute_platform_metrics(
        answers,
        platform_code="qwen",
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="Target",
        brands=(
            BrandProfile(TARGET_BRAND_ID, "Target", "target"),
            BrandProfile(COMPETITOR_A_ID, "CompA", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
    )

    # p=0.65：目标本地相对排名 2 → 0.65^1 = 0.65；score = 0.65 / 2 = 0.325
    assert metrics.rank_competitiveness.score == Decimal("0.325000")
    assert metrics.rank_competitiveness.rank_value_sum == Decimal("0.650000")
    assert metrics.rank_competitiveness.decay_factor == Decimal("0.65")
    assert metrics.rank_competitiveness.observation_count == 1
    assert metrics.rank_competitiveness.denominator == 2
    # 两条回答均为自然池（contains_brand 默认 False）
    assert metrics.brand_metric_answer_count == 2
    assert metrics.excluded_brand_answer_count == 0
    target_row = next(
        row for row in metrics.brand_metrics if row.brand_id == TARGET_BRAND_ID
    )
    assert target_row.rank_competitiveness == metrics.rank_competitiveness


def test_compute_brand_metrics_rows_expose_per_brand_topn_mention_rates():
    # 自然池 2 条回答：
    #   answer1：COMPETITOR_A 排名1，TARGET 排名2
    #   answer2：均无提及
    # 口径沿用 organic_brand，分母=2：
    #   COMPETITOR_A：Top1/3/10 命中 answer1 → numerator=1，rate=0.5
    #   TARGET：Top1 未命中（排名2>1），Top3/10 命中 answer1 → top1 numerator=0，top3/10 numerator=1
    answers = [
        make_answer(
            answer_id=1,
            platform_code="qwen",
            brand_mentions=(
                mention(COMPETITOR_A_ID, first_position=0),
                mention(TARGET_BRAND_ID, first_position=5),
            ),
        ),
        make_answer(
            answer_id=2,
            platform_code="qwen",
            brand_mentions=(),
        ),
    ]
    metrics = compute_platform_metrics(
        answers,
        platform_code="qwen",
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="Target",
        brands=(
            BrandProfile(TARGET_BRAND_ID, "Target", "target"),
            BrandProfile(COMPETITOR_A_ID, "CompA", "competitor"),
        ),
        decay_factor=Decimal("0.65"),
    )

    competitor_row = next(
        row for row in metrics.brand_metrics if row.brand_id == COMPETITOR_A_ID
    )
    # 竞品 Top1/3/10 率分母沿用自然池，与目标品牌口径一致
    assert competitor_row.brand_top1_mention_rate.numerator == 1
    assert competitor_row.brand_top1_mention_rate.denominator == 2
    assert competitor_row.brand_top1_mention_rate.rate == Decimal("0.5")
    assert competitor_row.brand_top3_mention_rate.numerator == 1
    assert competitor_row.brand_top10_mention_rate.numerator == 1

    target_row = next(
        row for row in metrics.brand_metrics if row.brand_id == TARGET_BRAND_ID
    )
    # 目标品牌排名2：Top1 未命中，Top3/10 命中
    assert target_row.brand_top1_mention_rate.numerator == 0
    assert target_row.brand_top1_mention_rate.denominator == 2
    assert target_row.brand_top3_mention_rate.numerator == 1
    assert target_row.brand_top10_mention_rate.numerator == 1
    # 品牌维度分母与平台级自然池一致
    assert target_row.brand_top3_mention_rate.denominator == 2


def test_filter_organic_brand_answers_isolates_organic_pool():
    # 混合样本池：自然成功 / 品牌导向成功 / 失败 / 正文为空的成功
    organic = make_answer(answer_id=1, contains_brand=False, normalized_text="自然回答")
    brand_directed = make_answer(
        answer_id=2, contains_brand=True, normalized_text="品牌导向回答"
    )
    failed = make_answer(answer_id=3, contains_brand=False, task_status="failed")
    empty = make_answer(answer_id=4, contains_brand=False, normalized_text="   ")
    answers = [organic, brand_directed, failed, empty]

    # filter_valid_answers 仍只看成功 + 正文非空，返回自然成功 + 品牌导向成功
    valid = filter_valid_answers(answers)
    assert [a.answer_id for a in valid] == [1, 2]

    # 自然样本池只保留 contains_brand is False 的有效回答（仅自然成功）
    organic_only = filter_organic_brand_answers(answers)
    assert [a.answer_id for a in organic_only] == [1]
    assert all(a.contains_brand is False for a in organic_only)


def test_answer_input_contains_brand_is_required_field():
    # contains_brand 是必填字段：未提供应在 dataclass 构造时抛错
    with pytest.raises(TypeError):
        AnswerInput(  # type: ignore[call-arg]
            answer_id=1,
            prompt_id=1,
            platform_code="qwen",
            task_status="success",
            normalized_text="x",
        )


def test_compute_platform_metrics_splits_brand_and_all_valid_scopes():
    # 混合样本池：1 条自然成功（未提及目标）+ 1 条品牌导向成功（提及 + 引用 + 正向 + Agent 推荐）
    organic_no_mention = make_answer(
        answer_id=1,
        contains_brand=False,
        normalized_text="自然问题，未提及任何品牌",
        brand_mentions=(mention(COMPETITOR_A_ID, first_position=0),),
        citations=(),
    )
    brand_directed = make_answer(
        answer_id=2,
        contains_brand=True,
        normalized_text="我推荐 ScenicBrand 作为首选",
        brand_mentions=(
            mention(TARGET_BRAND_ID, first_position=0, mention_count=2, sentiment="positive"),
        ),
        citations=(citation(1, url="https://official.example", domain="official.example"),),
        agent_recommendation=True,
    )
    metrics = compute_platform_metrics(
        [organic_no_mention, brand_directed],
        platform_code="qwen",
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="ScenicBrand",
        target_aliases=("Scenic",),
        competitor_brand_ids=(COMPETITOR_A_ID,),
        official_domain="official.example",
        decay_factor=Decimal("0.65"),
    )

    # 全量有效回答 = 2（自然成功 + 品牌导向成功）
    assert metrics.valid_answer_count == 2
    # 品牌指标池只统计自然样本（1 条），品牌导向被排除
    assert metrics.brand_metric_answer_count == 1
    assert metrics.excluded_brand_answer_count == 1

    # 品牌可见度只在自然池内计算：自然池 1 条且未提及 → 0/1
    assert metrics.brand_visibility.numerator == 0
    assert metrics.brand_visibility.denominator == 1
    assert metrics.brand_visibility.rate == Decimal("0")

    # 引用率使用全量池：品牌导向回答有引用 → 1/2
    assert metrics.citation_rate.numerator == 1
    assert metrics.citation_rate.denominator == 2
    assert metrics.citation_rate.rate == Decimal("0.5")

    # 推荐率分母使用全量池 = 2
    assert metrics.recommendation.denominator == 2
    # positive_rate 仍走 all_valid 池（通过 sentiment_answers=all_valid 传入），但
    # compute_sentiment_rates 的分母是"目标品牌提及对话数"（mention_conversations），
    # 而非全量池大小：混合池中仅品牌导向回答提及目标 → mention_conversations=1。
    # 关键不变量：若误用 organic_brand（自然池无目标提及），positive_rate.rate 会是 None。
    assert metrics.positive_rate.denominator == 1  # 不是 2：分母是 mention_conversations，非 len(all_valid)
    assert metrics.positive_rate.rate == Decimal("1")
    assert metrics.recommendation.combined_numerator == 1  # 品牌导向回答命中推荐

    # 自然池仅 1 条且未提及目标品牌：平均排名无观察值 → None；
    # SOV 因自然池有竞品提及（total>0）→ 目标占比 0/1 = 0（非 None）；
    # 提及总次数 = 0（目标未被提及）。
    assert metrics.average_mention_rank is None
    assert metrics.share_of_voice == Decimal("0.000000")
    assert metrics.brand_mention_total_count == 0


def test_compute_platform_metrics_all_brand_directed_yields_null_brand_metrics():
    # 全部为品牌导向样本：自然样本池为空 → 所有品牌指标必须为 null，不可回退到全量池
    brand_directed_1 = make_answer(
        answer_id=1,
        contains_brand=True,
        normalized_text="品牌导向回答，提及 ScenicBrand",
        brand_mentions=(
            mention(TARGET_BRAND_ID, first_position=0, mention_count=2, sentiment="positive"),
        ),
        citations=(citation(1, url="https://official.example", domain="official.example"),),
        agent_recommendation=True,
    )
    brand_directed_2 = make_answer(
        answer_id=2,
        contains_brand=True,
        normalized_text="另一条品牌导向回答",
        brand_mentions=(
            mention(TARGET_BRAND_ID, first_position=1, mention_count=1, sentiment="neutral"),
        ),
    )
    metrics = compute_platform_metrics(
        [brand_directed_1, brand_directed_2],
        platform_code="qwen",
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="ScenicBrand",
        target_aliases=("Scenic",),
        competitor_brand_ids=(COMPETITOR_A_ID,),
        official_domain="official.example",
        decay_factor=Decimal("0.65"),
    )

    # 全量池 = 2，品牌指标池 = 0（无自然样本）
    assert metrics.valid_answer_count == 2
    assert metrics.brand_metric_answer_count == 0
    assert metrics.excluded_brand_answer_count == 2

    # 自然池为空：所有品牌 RateMetric 必须 numerator=0, denominator=0, rate=None
    assert metrics.brand_visibility == make_null_rate()
    assert metrics.brand_top1_mention_rate == make_null_rate()
    assert metrics.brand_top3_mention_rate == make_null_rate()
    assert metrics.brand_top10_mention_rate == make_null_rate()

    # 空池不可生成误导性零分榜
    assert metrics.top_competitors == ()
    assert metrics.prompt_competitiveness_rows == ()
    assert metrics.brand_metrics == ()

    # 排名竞争力：denominator=0、score=None
    assert metrics.rank_competitiveness.denominator == 0
    assert metrics.rank_competitiveness.score is None
    assert metrics.rank_competitiveness.observation_count == 0
    assert metrics.average_mention_rank is None
    assert metrics.share_of_voice is None
    assert metrics.brand_mention_total_count == 0
    assert metrics.competitor_advantage_gap is None

    # 引用、来源、推荐、情感仍按全量池（2 条）计算
    assert metrics.citation_rate.denominator == 2
    assert metrics.citation_rate.numerator == 1
    assert metrics.recommendation.denominator == 2
    assert metrics.source_coverage.denominator == 2


def make_null_rate():
    from app.geo_monitoring.analysis.dto import RateMetric

    return RateMetric(numerator=0, denominator=0, rate=None)
