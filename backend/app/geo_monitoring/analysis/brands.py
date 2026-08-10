"""品牌级确定性指标纯函数。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.geo_monitoring.analysis.dto import AnswerInput, BrandMetricsRow, BrandMentionInput, RankCompetitivenessMetric, RateMetric
from app.geo_monitoring.analysis.metrics import (
    compute_brand_rank_rate,
    compute_rate,
    filter_valid_answers,
    resolve_brand_rank,
)

_SCORE_QUANT = Decimal("0.000001")
_DEFAULT_AVG_RANK_DISPLAY_LIMIT = 20
_DEFAULT_RANK_SCALE = 20

_POSITIVE_SENTIMENTS = frozenset({"positive", "pos", "正面"})
_NEUTRAL_SENTIMENTS = frozenset({"neutral", "中性", "normal"})
_NEGATIVE_SENTIMENTS = frozenset({"negative", "neg", "负面"})


@dataclass(frozen=True)
class BrandProfile:
    brand_id: int
    brand_name: str
    category: str


def assign_local_rank_nos(
    items: list[tuple[int, int | None, bool]],
) -> dict[int, int | None]:
    """按 first_position 相对排序生成统一 rank_no。

    ``items`` 为 ``(key, first_position, is_mentioned)``；仅提及且有位置的参与排名。
    返回每个 key 的 rank_no（未提及为 None）。
    """
    mentioned = [
        (key, position)
        for key, position, is_mentioned in items
        if is_mentioned and position is not None
    ]
    mentioned.sort(key=lambda item: (item[1], item[0]))
    ranks = {key: index for index, (key, _) in enumerate(mentioned, start=1)}
    return {key: ranks.get(key) for key, _, _ in items}


# 指数排名价值：第 1 名贡献 p**0=1，第 r 名贡献 p**(r-1)
def rank_value_for_position(rank: int, *, decay_factor: Decimal) -> Decimal:
    if rank <= 0:
        raise ValueError("rank must be a positive integer")
    return decay_factor ** (rank - 1)


# 从单条回答中查找指定品牌的提及记录
def _mention_for_brand(
    answer: AnswerInput,
    brand_id: int,
) -> BrandMentionInput | None:
    for mention in answer.brand_mentions:
        if mention.brand_id == brand_id:
            return mention
    return None


# 判断指定品牌是否在该回答中被提及
def _brand_mentioned_in_answer(answer: AnswerInput, brand_id: int) -> bool:
    mention = _mention_for_brand(answer, brand_id)
    return mention is not None and mention.is_mentioned


# 计算指定品牌在该回答中的排名（按 rank_source 选择 effective_rank 或本地相对排名）
def _rank_in_answer(answer: AnswerInput, brand_id: int) -> int | None:
    return resolve_brand_rank(answer, brand_id)


# 统计指定品牌在有效回答中的总提及次数
def compute_brand_mention_count(
    answers: list[AnswerInput],
    brand_id: int,
) -> int:
    total = 0
    for answer in filter_valid_answers(answers):
        mention = _mention_for_brand(answer, brand_id)
        if mention is None or not mention.is_mentioned:
            continue
        total += mention.mention_count
    return total


# 计算指定品牌的提及率（被提及回答数 / 有效回答数）
def compute_brand_mention_rate(
    answers: list[AnswerInput],
    brand_id: int,
) -> RateMetric:
    valid_answers = filter_valid_answers(answers)
    numerator = sum(
        1 for answer in valid_answers if _brand_mentioned_in_answer(answer, brand_id)
    )
    denominator = len(valid_answers)
    return RateMetric(
        numerator=numerator,
        denominator=denominator,
        rate=compute_rate(numerator, denominator),
    )


# 计算指定品牌在有效回答中的平均提及排名
def compute_average_mention_rank(
    answers: list[AnswerInput],
    brand_id: int,
) -> Decimal | None:
    ranks: list[int] = []
    for answer in filter_valid_answers(answers):
        rank = _rank_in_answer(answer, brand_id)
        if rank is not None:
            ranks.append(rank)
    if not ranks:
        return None
    value = Decimal(sum(ranks)) / Decimal(len(ranks))
    return value.quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)


# 计算指定品牌的排名竞争力得分（覆盖率校正的指数排名价值 u(r)=p**(r-1)）
def compute_rank_competitiveness(
    answers: list[AnswerInput],
    brand_id: int,
    *,
    decay_factor: Decimal,
) -> RankCompetitivenessMetric:
    valid_answers = filter_valid_answers(answers)
    rank_value_sum = Decimal("0")
    observation_count = 0

    for answer in valid_answers:
        rank = _rank_in_answer(answer, brand_id)
        if rank is None or rank <= 0:
            continue
        # 指数排名价值：第 1 名贡献 p**0=1，第 r 名贡献 p**(r-1)
        rank_value_sum += rank_value_for_position(rank, decay_factor=decay_factor)
        observation_count += 1

    denominator = len(valid_answers)
    quantized_sum = rank_value_sum.quantize(
        _SCORE_QUANT,
        rounding=ROUND_HALF_UP,
    )
    coverage_rate = compute_rate(observation_count, denominator)
    score = None
    if denominator > 0:
        score = (rank_value_sum / Decimal(denominator)).quantize(
            _SCORE_QUANT,
            rounding=ROUND_HALF_UP,
        )

    return RankCompetitivenessMetric(
        rank_value_sum=quantized_sum,
        observation_count=observation_count,
        denominator=denominator,
        coverage_rate=coverage_rate,
        score=score,
        decay_factor=decay_factor,
    )


# 计算各品牌在对话中的声量份额（SOV）
def compute_share_of_voice(
    answers: list[AnswerInput],
    *,
    brand_ids: tuple[int, ...],
) -> dict[int, Decimal | None]:
    conversation_counts = {
        brand_id: compute_brand_mention_rate(answers, brand_id).numerator
        for brand_id in brand_ids
    }
    total = sum(conversation_counts.values())
    if total == 0:
        return dict.fromkeys(brand_ids, None)
    return {
        brand_id: compute_rate(conversation_counts[brand_id], total)
        for brand_id in brand_ids
    }


# 判断情感标签是否为正面或中性
def _is_positive_or_neutral(sentiment: str | None) -> bool:
    bucket = _sentiment_bucket(sentiment)
    return bucket in {"positive", "neutral"}


# 将情感标签归一化为 positive / neutral / negative
def _sentiment_bucket(sentiment: str | None) -> str | None:
    if sentiment is None:
        return None
    normalized = sentiment.strip().lower()
    if normalized in _POSITIVE_SENTIMENTS:
        return "positive"
    if normalized in _NEUTRAL_SENTIMENTS:
        return "neutral"
    if normalized in _NEGATIVE_SENTIMENTS:
        return "negative"
    return "neutral"


# 计算指定品牌提及对话的正/中/负情感率
def compute_sentiment_rates(
    answers: list[AnswerInput],
    brand_id: int,
) -> dict[str, RateMetric]:
    valid_answers = filter_valid_answers(answers)
    mention_conversations = 0
    counts = {"positive": 0, "neutral": 0, "negative": 0}
    for answer in valid_answers:
        mention = _mention_for_brand(answer, brand_id)
        if mention is None or not mention.is_mentioned:
            continue
        mention_conversations += 1
        bucket = _sentiment_bucket(mention.sentiment) or "neutral"
        counts[bucket] += 1
    return {
        f"{bucket}_rate": RateMetric(
            numerator=counts[bucket],
            denominator=mention_conversations,
            rate=compute_rate(counts[bucket], mention_conversations),
        )
        for bucket in ("positive", "neutral", "negative")
    }


# 计算指定品牌提及对话中正面/中性情感占比
def compute_positive_neutral_sentiment(
    answers: list[AnswerInput],
    brand_id: int,
) -> RateMetric:
    valid_answers = filter_valid_answers(answers)
    mention_conversations = 0
    positive_neutral_conversations = 0
    for answer in valid_answers:
        mention = _mention_for_brand(answer, brand_id)
        if mention is None or not mention.is_mentioned:
            continue
        mention_conversations += 1
        if _is_positive_or_neutral(mention.sentiment):
            positive_neutral_conversations += 1
    return RateMetric(
        numerator=positive_neutral_conversations,
        denominator=mention_conversations,
        rate=compute_rate(positive_neutral_conversations, mention_conversations),
    )


# 按加权公式计算品牌综合得分
def compute_brand_score(
    *,
    mention_rate_percent: Decimal | None,
    mention_count: int,
    average_mention_rank: Decimal | None,
    positive_neutral_sentiment_percent: Decimal | None,
    rank_scale: int = _DEFAULT_RANK_SCALE,
) -> Decimal | None:
    if mention_rate_percent is None:
        return None

    mention_rate_part = mention_rate_percent * Decimal("0.75")
    mention_count_part = Decimal(mention_count) * Decimal("0.1")
    if average_mention_rank is None:
        rank_part = Decimal("0")
    else:
        rank_part = (Decimal(rank_scale + 1) - average_mention_rank) * Decimal("0.1")
    sentiment_part = (positive_neutral_sentiment_percent or Decimal("0")) * Decimal(
        "0.05"
    )
    score = mention_rate_part + mention_count_part + rank_part + sentiment_part
    return score.quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)


# 将比率（0-1）转换为百分比并四舍五入
def _to_percent(rate: Decimal | None) -> Decimal | None:
    if rate is None:
        return None
    return (rate * Decimal("100")).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)


# 汇总各品牌的完整指标行并按得分排序
def compute_brand_metrics_rows(
    answers: list[AnswerInput],
    *,
    brands: tuple[BrandProfile, ...],
    decay_factor: Decimal,
    avg_rank_display_limit: int = _DEFAULT_AVG_RANK_DISPLAY_LIMIT,
) -> list[BrandMetricsRow]:
    brand_ids = tuple(brand.brand_id for brand in brands)
    sov_by_brand = compute_share_of_voice(answers, brand_ids=brand_ids)
    mention_counts = {
        brand.brand_id: compute_brand_mention_count(answers, brand.brand_id)
        for brand in brands
    }

    rate_rows = [
        (
            brand,
            compute_brand_mention_rate(answers, brand.brand_id),
        )
        for brand in brands
    ]
    # 按提及率确定展示平均排名的 Top N 品牌
    rate_rows.sort(
        key=lambda item: (
            -(item[1].rate or Decimal("0")),
            -item[1].numerator,
            item[0].brand_id,
        )
    )
    top_brand_ids = {
        brand.brand_id for brand, _ in rate_rows[:avg_rank_display_limit]
    }

    rows: list[BrandMetricsRow] = []
    for brand in brands:
        mention_rate = compute_brand_mention_rate(answers, brand.brand_id)
        mention_rate_percent = _to_percent(mention_rate.rate)
        average_rank = compute_average_mention_rank(answers, brand.brand_id)
        rank_competitiveness = compute_rank_competitiveness(
            answers, brand.brand_id, decay_factor=decay_factor
        )
        # Top1/3/10 提及率：分母沿用自然样本池（answers=organic_brand），与目标品牌平台级口径一致
        brand_top1_mention_rate = compute_brand_rank_rate(
            answers, target_brand_id=brand.brand_id, max_rank=1
        )
        brand_top3_mention_rate = compute_brand_rank_rate(
            answers, target_brand_id=brand.brand_id, max_rank=3
        )
        brand_top10_mention_rate = compute_brand_rank_rate(
            answers, target_brand_id=brand.brand_id, max_rank=10
        )
        sentiment = compute_positive_neutral_sentiment(answers, brand.brand_id)
        sentiment_percent = _to_percent(sentiment.rate)
        mention_count = mention_counts[brand.brand_id]
        rows.append(
            BrandMetricsRow(
                brand_id=brand.brand_id,
                brand_name=brand.brand_name,
                brand_category=brand.category,
                mention_count=mention_count,
                mention_conversation_count=mention_rate.numerator,
                mention_rate=mention_rate,
                mention_rate_percent=mention_rate_percent,
                brand_top1_mention_rate=brand_top1_mention_rate,
                brand_top3_mention_rate=brand_top3_mention_rate,
                brand_top10_mention_rate=brand_top10_mention_rate,
                average_mention_rank=average_rank,
                rank_competitiveness=rank_competitiveness,
                share_of_voice=sov_by_brand.get(brand.brand_id),
                positive_neutral_sentiment_percent=sentiment_percent,
                brand_score=compute_brand_score(
                    mention_rate_percent=mention_rate_percent,
                    mention_count=mention_count,
                    average_mention_rank=average_rank,
                    positive_neutral_sentiment_percent=sentiment_percent,
                ),
                include_in_avg_rank_display=brand.brand_id in top_brand_ids,
            )
        )
    rows.sort(key=lambda row: (-(row.brand_score or Decimal("0")), row.brand_id))
    return rows
