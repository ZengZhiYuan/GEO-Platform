"""受控 Metric Registry：样本池、执行器编码与静态参数。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
from types import MappingProxyType
from typing import Literal


SampleScope = Literal[
    "all_valid",
    "organic_brand",
    "brand_directed_valid",
    "target_brand_mentioned_valid",
]
AggregateKind = Literal["rate", "count", "average", "rank", "distribution"]

# 本次"竞品生命周期与指标作用域解耦"升级到 v2 的 11 个竞品指标：
# 品牌专属分母、SOV 提及率归一化与排序口径变更属于破坏性读取算法升级。
COMPETITOR_METRIC_CODES = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "average_rank",
    "rank_coverage_rate",
    "rank_score",
    "share_of_voice",
    "brand_mention_total_count",
    "brand_text_occurrence_count",
    "comprehensive_rank",
)
_COMPETITOR_METRIC_VERSION = 2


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
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "top1_rate": _definition(
        metric_code="top1_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_top_n_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"n": 1},
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "top3_rate": _definition(
        metric_code="top3_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_top_n_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"n": 3},
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "top10_rate": _definition(
        metric_code="top10_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_top_n_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"n": 10},
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "average_rank": _definition(
        metric_code="average_rank",
        sample_scope="organic_brand",
        aggregate_kind="average",
        executor_code="brand_average_rank",
        requires_brand=True,
        required_analyzers=("brand",),
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "rank_coverage_rate": _definition(
        metric_code="rank_coverage_rate",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_rank_coverage_rate",
        requires_brand=True,
        required_analyzers=("brand",),
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "rank_score": _definition(
        metric_code="rank_score",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_rank_score",
        requires_brand=True,
        required_analyzers=("brand",),
        parameters={"decay_factor": "0.5"},
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "share_of_voice": _definition(
        metric_code="share_of_voice",
        sample_scope="organic_brand",
        aggregate_kind="rate",
        executor_code="brand_share_of_voice",
        requires_brand=True,
        required_analyzers=("brand",),
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "brand_mention_total_count": _definition(
        metric_code="brand_mention_total_count",
        sample_scope="organic_brand",
        aggregate_kind="count",
        executor_code="brand_mention_total_count",
        requires_brand=True,
        required_analyzers=("brand",),
        metric_version=_COMPETITOR_METRIC_VERSION,
    ),
    "brand_text_occurrence_count": _definition(
        metric_code="brand_text_occurrence_count",
        sample_scope="organic_brand",
        aggregate_kind="count",
        executor_code="brand_text_occurrence_count",
        requires_brand=True,
        required_analyzers=("brand",),
        metric_version=_COMPETITOR_METRIC_VERSION,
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
        metric_version=_COMPETITOR_METRIC_VERSION,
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
        sample_scope="target_brand_mentioned_valid",
        aggregate_kind="rate",
        executor_code="sentiment_presence_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"polarity": "positive"},
        metric_version=2,
    ),
    "sentiment_negative_presence_rate": _definition(
        metric_code="sentiment_negative_presence_rate",
        sample_scope="target_brand_mentioned_valid",
        aggregate_kind="rate",
        executor_code="sentiment_presence_rate",
        requires_brand=True,
        required_analyzers=("brand", "sentiment"),
        parameters={"polarity": "negative"},
        metric_version=2,
    ),
}

METRIC_DEFINITIONS: Mapping[str, MetricDefinition] = MappingProxyType(_DEFINITIONS)


def compute_metric_definition_fingerprint(
    *, calculation_version: int | None = None
) -> str:
    """由 CALCULATION_VERSION 与竞品指标定义派生稳定的指标定义指纹。

    指纹材料固定为 11 个竞品指标的
    ``(metric_code, metric_version, sample_scope, executor_code, parameters)``；
    分析缓存、scope 元数据与新报告快照都必须携带该指纹。
    """
    if calculation_version is None:
        from app.geo_monitoring.analysis.scopes import CALCULATION_VERSION

        calculation_version = CALCULATION_VERSION
    materials = sorted(
        (
            definition.metric_code,
            definition.metric_version,
            definition.sample_scope,
            definition.executor_code,
            json.dumps(
                dict(definition.parameters), sort_keys=True, ensure_ascii=False
            ),
        )
        for definition in (
            METRIC_DEFINITIONS[code] for code in sorted(COMPETITOR_METRIC_CODES)
        )
    )
    payload = {
        "calculation_version": int(calculation_version),
        "metrics": materials,
    }
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
