"""受控 Metric Registry：样本池、执行器编码与静态参数。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal


SampleScope = Literal["all_valid", "organic_brand", "brand_directed_valid"]
AggregateKind = Literal["rate", "count", "average", "rank", "distribution"]


@dataclass(frozen=True)
class MetricDefinition:
    metric_code: str
    metric_version: int
    sample_scope: SampleScope
    aggregate_kind: AggregateKind
    executor_code: str
    requires_brand: bool
    required_analyzers: tuple[str, ...]
    parameters: Mapping[str, int | str]


def _definition(
    *,
    metric_code: str,
    sample_scope: SampleScope,
    aggregate_kind: AggregateKind,
    executor_code: str,
    requires_brand: bool,
    required_analyzers: tuple[str, ...] = (),
    parameters: Mapping[str, int | str] | None = None,
    metric_version: int = 1,
) -> MetricDefinition:
    return MetricDefinition(
        metric_code=metric_code,
        metric_version=metric_version,
        sample_scope=sample_scope,
        aggregate_kind=aggregate_kind,
        executor_code=executor_code,
        requires_brand=requires_brand,
        required_analyzers=required_analyzers,
        parameters=MappingProxyType(dict(parameters or {})),
    )


_DEFINITIONS: dict[str, MetricDefinition] = {
    "mention_rate": _definition(
        metric_code="mention_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_mention_rate",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "top1_rate": _definition(
        metric_code="top1_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_top_n_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"n": 1},
    ),
    "top3_rate": _definition(
        metric_code="top3_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_top_n_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"n": 3},
    ),
    "top10_rate": _definition(
        metric_code="top10_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_top_n_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"n": 10},
    ),
    "average_rank": _definition(
        metric_code="average_rank",
        sample_scope="organic_brand",
        aggregate_kind="average",
        executor_code="brand_average_rank",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "rank_coverage_rate": _definition(
        metric_code="rank_coverage_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_rank_coverage_rate",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "rank_score": _definition(
        metric_code="rank_score",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_rank_score",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"decay_factor": "0.5"},
    ),
    "share_of_voice": _definition(
        metric_code="share_of_voice",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_share_of_voice",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "brand_mention_total_count": _definition(
        metric_code="brand_mention_total_count",
        sample_scope="organic_brand",
        aggregate_kind="count",
        executor_code="brand_mention_total_count",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "brand_text_occurrence_count": _definition(
        metric_code="brand_text_occurrence_count",
        sample_scope="organic_brand",
        aggregate_kind="count",
        executor_code="brand_text_occurrence_count",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "citation_rate": _definition(
        metric_code="citation_rate",
        sample_scope="all_valid",
        aggregate_kind="rate",
        executor_code="citation_rate",
        requires_brand=False,
        required_analyzers=("citation",),
    ),
    "comprehensive_rank": _definition(
        metric_code="comprehensive_rank",
        sample_scope="organic_brand",
        aggregate_kind="rank",
        executor_code="comprehensive_rank",
        requires_brand=True,
        required_analyzers=("brand",),
    ),
    "sentiment_positive_only_rate": _definition(
        metric_code="sentiment_positive_only_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_outcome_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"outcome": "positive"},
    ),
    "sentiment_neutral_rate": _definition(
        metric_code="sentiment_neutral_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_outcome_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"outcome": "neutral"},
    ),
    "sentiment_negative_only_rate": _definition(
        metric_code="sentiment_negative_only_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_outcome_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"outcome": "negative"},
    ),
    "sentiment_mixed_rate": _definition(
        metric_code="sentiment_mixed_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_outcome_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"outcome": "mixed"},
    ),
    "brand_not_mentioned_rate": _definition(
        metric_code="brand_not_mentioned_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_outcome_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"outcome": "not_mentioned"},
    ),
    "sentiment_unavailable_rate": _definition(
        metric_code="sentiment_unavailable_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_outcome_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"outcome": "unavailable"},
    ),
    "sentiment_positive_presence_rate": _definition(
        metric_code="sentiment_positive_presence_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_presence_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"polarity": "positive"},
    ),
    "sentiment_negative_presence_rate": _definition(
        metric_code="sentiment_negative_presence_rate",
        sample_scope="brand_directed_valid",
        aggregate_kind="rate",
        executor_code="sentiment_presence_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"polarity": "negative"},
    ),
}

METRIC_DEFINITIONS: Mapping[str, MetricDefinition] = MappingProxyType(_DEFINITIONS)
