"""trends / competitor-analysis 公开 metric_code 短码与快照映射。"""

from __future__ import annotations

from enum import StrEnum
from typing import Mapping


class PublicMetricCode(StrEnum):
    MENTION_RATE = "mention_rate"
    TOP1_RATE = "top1_rate"
    TOP3_RATE = "top3_rate"
    TOP10_RATE = "top10_rate"
    COMPREHENSIVE_RANK = "comprehensive_rank"
    SHARE_OF_VOICE = "share_of_voice"


class CompetitorMetricCode(StrEnum):
    MENTION_RATE = "mention_rate"
    TOP1_RATE = "top1_rate"
    TOP3_RATE = "top3_rate"
    TOP10_RATE = "top10_rate"
    COMPREHENSIVE_RANK = "comprehensive_rank"


_SNAPSHOT_BY_PUBLIC: dict[str, str] = {
    PublicMetricCode.MENTION_RATE.value: "brand_mention_rate",
    PublicMetricCode.TOP1_RATE.value: "brand_top1_mention_rate",
    PublicMetricCode.TOP3_RATE.value: "brand_top3_mention_rate",
    PublicMetricCode.TOP10_RATE.value: "brand_top10_mention_rate",
    PublicMetricCode.COMPREHENSIVE_RANK.value: "brand_comprehensive_rank",
    PublicMetricCode.SHARE_OF_VOICE.value: "share_of_voice",
}

SNAPSHOT_METRIC_CODE: Mapping[str, str] = _SNAPSHOT_BY_PUBLIC


def to_snapshot_metric_code(metric_code: str | PublicMetricCode) -> str:
    """公开短码 → MetricSnapshot.metric_code。非法或旧长码 raise ValueError。"""
    key = metric_code.value if isinstance(metric_code, PublicMetricCode) else str(metric_code)
    try:
        return _SNAPSHOT_BY_PUBLIC[key]
    except KeyError as exc:
        raise ValueError(f"unsupported public metric_code: {key}") from exc


def is_competitor_metric_code(metric_code: str) -> bool:
    """是否为 competitor-analysis 允许的公开短码。"""
    try:
        CompetitorMetricCode(metric_code)
    except ValueError:
        return False
    return True
