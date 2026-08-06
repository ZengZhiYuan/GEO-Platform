"""确定性监测指标纯函数。"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.geo_monitoring.analysis.dto import (
    RANK_SOURCE_MOLIZHISHU,
    AnswerInput,
    PlatformMetricsOutput,
    RateMetric,
    RecommendationMetric,
)

_RATE_QUANT = Decimal("0.000001")

_RECOMMENDATION_PATTERNS = (
    r"推荐\s*{term}",
    r"首选\s*{term}",
    r"强烈推荐\s*{term}",
    r"recommend(?:ed|s|ing)?\s+{term}",
    r"{term}\s+is\s+(?:highly\s+)?recommended",
)


# 统一排名读取：molizhishu 用 provider effective_rank，本地用 first_position 相对排名。
# 各 service / 指标函数应调用本函数，避免重复实现 source 判断。
def resolve_brand_rank(answer: AnswerInput, brand_id: int) -> int | None:
    if answer.rank_source == RANK_SOURCE_MOLIZHISHU:
        for mention in answer.brand_mentions:
            if mention.brand_id == brand_id:
                if not mention.is_mentioned:
                    return None  # 未提及无排名（严格文本口径）
                return mention.effective_rank
        return None
    return _local_relative_rank(answer, brand_id)


# 本地口径：按首次出现位置排序得到目标品牌的相对提及排名
def _local_relative_rank(answer: AnswerInput, brand_id: int) -> int | None:
    mentioned = [
        mention
        for mention in answer.brand_mentions
        if mention.is_mentioned and mention.first_position is not None
    ]
    mentioned.sort(key=lambda item: (item.first_position or 0, item.brand_id))
    for index, mention in enumerate(mentioned, start=1):
        if mention.brand_id == brand_id:
            return index
    return None


def normalize_metric_text(text: str) -> str:
    """统一大小写与全半角，便于规则指标计算。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", " ", normalized).strip()


# 判断单条回答是否为可用于指标计算的有效回答
def is_valid_answer(answer: AnswerInput) -> bool:
    if answer.task_status != "success":
        return False
    return bool(normalize_metric_text(answer.normalized_text))


# 过滤出所有有效回答
def filter_valid_answers(answers: list[AnswerInput]) -> list[AnswerInput]:
    return [answer for answer in answers if is_valid_answer(answer)]


# 计算比率（分子/分母），分母为零时返回 None
def compute_rate(numerator: int, denominator: int) -> Decimal | None:
    if denominator == 0:
        return None
    value = Decimal(numerator) / Decimal(denominator)
    return value.quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)


# 判断指定品牌是否在该回答中被提及
def _brand_mentioned(answer: AnswerInput, brand_id: int) -> bool:
    for mention in answer.brand_mentions:
        if mention.brand_id == brand_id:
            return mention.is_mentioned
    return False


# 计算目标品牌在有效回答中的可见度（提及率）
def compute_brand_visibility(
    answers: list[AnswerInput],
    *,
    target_brand_id: int,
) -> RateMetric:
    valid_answers = filter_valid_answers(answers)
    numerator = sum(
        1 for answer in valid_answers if _brand_mentioned(answer, target_brand_id)
    )
    denominator = len(valid_answers)
    return RateMetric(
        numerator=numerator,
        denominator=denominator,
        rate=compute_rate(numerator, denominator),
    )


# 计算目标品牌在有效回答中的排名（按 rank_source 选择 effective_rank 或本地相对排名）
def _brand_rank(answer: AnswerInput, brand_id: int) -> int | None:
    return resolve_brand_rank(answer, brand_id)


# 计算目标品牌出现在指定 Top N 排名内的有效回答占比
def compute_brand_rank_rate(
    answers: list[AnswerInput],
    *,
    target_brand_id: int,
    max_rank: int,
) -> RateMetric:
    valid_answers = filter_valid_answers(answers)
    numerator = sum(
        1
        for answer in valid_answers
        if (rank := _brand_rank(answer, target_brand_id)) is not None
        and rank <= max_rank
    )
    denominator = len(valid_answers)
    return RateMetric(
        numerator=numerator,
        denominator=denominator,
        rate=compute_rate(numerator, denominator),
    )


# 计算含有效引用的回答占比（引用率）
def compute_citation_rate(answers: list[AnswerInput]) -> RateMetric:
    from app.geo_monitoring.analysis.sources import is_valid_citation

    valid_answers = filter_valid_answers(answers)
    numerator = sum(
        1
        for answer in valid_answers
        if any(is_valid_citation(citation) for citation in answer.citations)
    )
    denominator = len(valid_answers)
    return RateMetric(
        numerator=numerator,
        denominator=denominator,
        rate=compute_rate(numerator, denominator),
    )


# 收集目标品牌名与别名，去重并规范化
def _recommendation_terms(
    target_brand_name: str,
    target_aliases: tuple[str, ...],
) -> tuple[str, ...]:
    terms = [target_brand_name, *target_aliases]
    seen: set[str] = set()
    ordered: list[str] = []
    for term in terms:
        normalized = normalize_metric_text(term)
        if not normalized:
            continue
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(normalized)
    return tuple(ordered)


# 用正则规则检测文本是否推荐目标品牌
def detect_rule_recommendation(
    text: str,
    *,
    target_brand_name: str,
    target_aliases: tuple[str, ...],
) -> bool:
    normalized = normalize_metric_text(text)
    if not normalized:
        return False
    for term in _recommendation_terms(target_brand_name, target_aliases):
        escaped = re.escape(term)
        for template in _RECOMMENDATION_PATTERNS:
            pattern = re.compile(template.format(term=escaped), re.IGNORECASE)
            if pattern.search(normalized):
                return True
    return False


# 计算推荐率（规则、Agent 与合并三种口径）
def compute_recommendation_rate(
    answers: list[AnswerInput],
    *,
    target_brand_id: int,
    target_brand_name: str,
    target_aliases: tuple[str, ...] = (),
) -> RecommendationMetric:
    valid_answers = filter_valid_answers(answers)
    denominator = len(valid_answers)

    rule_numerator = 0
    agent_numerator = 0
    combined_numerator = 0
    for answer in valid_answers:
        if not _brand_mentioned(answer, target_brand_id):
            continue
        rule_hit = detect_rule_recommendation(
            answer.normalized_text,
            target_brand_name=target_brand_name,
            target_aliases=target_aliases,
        )
        agent_hit = answer.agent_recommendation is True
        if rule_hit:
            rule_numerator += 1
        if agent_hit:
            agent_numerator += 1
        if rule_hit or agent_hit:
            combined_numerator += 1

    return RecommendationMetric(
        numerator=combined_numerator,
        denominator=denominator,
        rate=compute_rate(combined_numerator, denominator),
        rule_numerator=rule_numerator,
        rule_rate=compute_rate(rule_numerator, denominator),
        agent_numerator=agent_numerator,
        agent_rate=compute_rate(agent_numerator, denominator),
        combined_numerator=combined_numerator,
        combined_rate=compute_rate(combined_numerator, denominator),
    )


# 汇总单平台全部确定性指标为 PlatformMetricsOutput
def compute_target_extended_metrics(
    brand_answers: list[AnswerInput],
    *,
    sentiment_answers: list[AnswerInput],
    target_brand_id: int,
    brand_ids: tuple[int, ...],
    decay_factor: Decimal,
) -> dict[str, Any]:
    """计算目标品牌的扩展指标。

    Task 4 起拆分两个样本池入参：

    - ``brand_answers``：自然样本池（organic_brand），用于排名/SOV/提及次数/Top10
      等品牌可见度类指标。空池时各 helper 自然返回 null（不回退到全量池）。
    - ``sentiment_answers``：全量有效池（all_valid），用于平台独立展示的
      positive/neutral/negative 情感率，避免综合分与平台情感混入不同样本池。

    品牌综合分（compute_brand_metrics_rows）内部的情感组件由调用方传入
    organic_brand 自动使用同一池，无需在此重复传递。
    """
    from app.geo_monitoring.analysis.brands import (
        compute_average_mention_rank,
        compute_brand_mention_count,
        compute_rank_competitiveness,
        compute_sentiment_rates,
        compute_share_of_voice,
    )

    sentiment_rates = compute_sentiment_rates(sentiment_answers, target_brand_id)
    sov_by_brand = compute_share_of_voice(brand_answers, brand_ids=brand_ids)
    return {
        "average_mention_rank": compute_average_mention_rank(brand_answers, target_brand_id),
        "rank_competitiveness": compute_rank_competitiveness(
            brand_answers, target_brand_id, decay_factor=decay_factor
        ),
        "share_of_voice": sov_by_brand.get(target_brand_id),
        "brand_mention_total_count": compute_brand_mention_count(
            brand_answers,
            target_brand_id,
        ),
        "brand_top10_mention_rate": compute_brand_rank_rate(
            brand_answers,
            target_brand_id=target_brand_id,
            max_rank=10,
        ),
        "positive_rate": sentiment_rates["positive_rate"],
        "neutral_rate": sentiment_rates["neutral_rate"],
        "negative_rate": sentiment_rates["negative_rate"],
    }


def _collect_brand_ids(
    answers: list[AnswerInput],
    *,
    seed_ids: tuple[int, ...],
) -> tuple[int, ...]:
    seen = set(seed_ids)
    for answer in filter_valid_answers(answers):
        for mention in answer.brand_mentions:
            if mention.is_mentioned:
                seen.add(mention.brand_id)
    return tuple(sorted(seen))


def compute_platform_metrics(
    answers: list[AnswerInput],
    *,
    platform_code: str,
    target_brand_id: int,
    target_brand_name: str,
    target_aliases: tuple[str, ...] = (),
    competitor_brand_ids: tuple[int, ...] = (),
    brand_names: dict[int, str] | None = None,
    official_domain: str | None = None,
    brands: tuple["BrandProfile", ...] | None = None,
    decay_factor: Decimal,
) -> PlatformMetricsOutput:
    # BrandProfile 仅用于签名字符串注解（forward reference），函数体内 import 不构成 F401 可见引用
    from app.geo_monitoring.analysis.brands import (  # noqa: F401
        BrandProfile,
        compute_brand_metrics_rows,
    )
    from app.geo_monitoring.analysis.competitors import (
        compute_brand_visibility_for_brand,
        compute_competitor_advantage_gap,
        compute_prompt_competitiveness_rows,
        compute_top_competitors,
    )
    from app.geo_monitoring.analysis.scopes import filter_organic_brand_answers
    from app.geo_monitoring.analysis.sources import (
        compute_source_coverage,
        compute_source_stats,
    )

    scoped = [answer for answer in answers if answer.platform_code == platform_code]
    # Task 4：显式建立两个样本池，禁止各子函数内部零散判断 contains_brand。
    # all_valid：全量有效回答，用于引用/来源/推荐/平台独立情感率。
    # organic_brand：自然样本池（contains_brand is False），用于一切品牌可见度类指标。
    all_valid = filter_valid_answers(scoped)
    organic_brand = filter_organic_brand_answers(scoped)

    # 品牌可见度、Top1/3/10 只接收 organic_brand（自然池）
    brand_visibility = compute_brand_visibility(
        organic_brand,
        target_brand_id=target_brand_id,
    )
    brand_top1_mention_rate = compute_brand_rank_rate(
        organic_brand,
        target_brand_id=target_brand_id,
        max_rank=1,
    )
    brand_top3_mention_rate = compute_brand_rank_rate(
        organic_brand,
        target_brand_id=target_brand_id,
        max_rank=3,
    )
    brand_top10_mention_rate = compute_brand_rank_rate(
        organic_brand,
        target_brand_id=target_brand_id,
        max_rank=10,
    )
    # 引用率、信源覆盖、来源统计、推荐意向只接收 all_valid（全量池）
    citation_rate = compute_citation_rate(all_valid)
    recommendation = compute_recommendation_rate(
        all_valid,
        target_brand_id=target_brand_id,
        target_brand_name=target_brand_name,
        target_aliases=target_aliases,
    )
    source_coverage = compute_source_coverage(
        all_valid,
        official_domain=official_domain or "",
    )
    # 竞品可见度与目标可见度必须使用同一池（organic_brand），否则差距会因分母不同而失真。
    # 无竞品时回退 RateMetric 的分母也用 organic_brand 口径，保持一致。
    competitor_visibility = (
        compute_brand_visibility_for_brand(organic_brand, competitor_brand_ids[0])
        if competitor_brand_ids
        else RateMetric(0, len(organic_brand), compute_rate(0, len(organic_brand)))
    )
    competitor_advantage_gap = compute_competitor_advantage_gap(
        brand_visibility.rate,
        competitor_visibility.rate,
    )
    names = brand_names or {}
    # 自然样本池为空时，品牌榜单类指标必须返回空，避免生成误导性的零分榜
    # （compute_top_competitors / compute_brand_metrics_rows 即使输入空也会按 brand_id
    # 枚举出零分行，违背“空池不可回退到全量池”的口径）。
    if organic_brand:
        top_competitors = tuple(
            compute_top_competitors(
                organic_brand,
                competitor_brand_ids=competitor_brand_ids,
                brand_names=names,
            )
        )
        prompt_rows = tuple(
            compute_prompt_competitiveness_rows(
                organic_brand,
                target_brand_id=target_brand_id,
                competitor_brand_ids=competitor_brand_ids,
            )
        )
        brand_metrics: tuple = ()
        if brands:
            brand_metrics = tuple(
                compute_brand_metrics_rows(
                    organic_brand, brands=brands, decay_factor=decay_factor
                )
            )
    else:
        top_competitors = ()
        prompt_rows = ()
        brand_metrics = ()
    # 来源统计属于全量池口径（反映整体引用分布）
    source_stats = tuple(compute_source_stats(all_valid, platform_code=platform_code))
    # SOV 种子品牌 ID 从 organic_brand 收集（SOV 属于品牌可见度类指标）
    brand_ids = _collect_brand_ids(
        organic_brand,
        seed_ids=(target_brand_id, *competitor_brand_ids),
    )
    extended = compute_target_extended_metrics(
        organic_brand,
        sentiment_answers=all_valid,
        target_brand_id=target_brand_id,
        brand_ids=brand_ids,
        decay_factor=decay_factor,
    )
    return PlatformMetricsOutput(
        platform_code=platform_code,
        valid_answer_count=len(all_valid),
        brand_metric_answer_count=len(organic_brand),
        excluded_brand_answer_count=len(all_valid) - len(organic_brand),
        brand_visibility=brand_visibility,
        brand_top1_mention_rate=brand_top1_mention_rate,
        brand_top3_mention_rate=brand_top3_mention_rate,
        brand_top10_mention_rate=brand_top10_mention_rate,
        citation_rate=citation_rate,
        recommendation=recommendation,
        source_coverage=source_coverage,
        competitor_advantage_gap=competitor_advantage_gap,
        top_competitors=top_competitors,
        source_stats=source_stats,
        prompt_competitiveness_rows=prompt_rows,
        average_mention_rank=extended["average_mention_rank"],
        rank_competitiveness=extended["rank_competitiveness"],
        share_of_voice=extended["share_of_voice"],
        brand_mention_total_count=extended["brand_mention_total_count"],
        positive_rate=extended["positive_rate"],
        neutral_rate=extended["neutral_rate"],
        negative_rate=extended["negative_rate"],
        brand_metrics=brand_metrics,
    )
