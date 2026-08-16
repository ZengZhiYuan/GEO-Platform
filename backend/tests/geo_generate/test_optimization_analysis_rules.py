"""优化分析 P0 纯判定与优先级：提及率 / 情绪 / 问题级 / platform_results 单项。"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.geo_generate.services.optimization.analysis import (
    build_mention_platform_result,
    build_sentiment_platform_result,
    issue_priority,
    mention_rate_severity,
    sentiment_severity,
)


@pytest.mark.parametrize(
    ("rate", "expected"),
    [
        (Decimal("0.199"), "high"),
        (Decimal("0.20"), "medium"),
        (Decimal("0.399"), "medium"),
        (Decimal("0.40"), "low"),
        (Decimal("0.599"), "low"),
        (Decimal("0.60"), None),
        (None, None),
    ],
)
def test_mention_rate_severity_boundaries(rate, expected):
    assert mention_rate_severity(rate) == expected


def test_sentiment_severity_negative_is_high():
    assert sentiment_severity(pos=3, neu=0, neg=1, mixed=0) == "high"


def test_sentiment_severity_mixed_only_is_medium():
    assert sentiment_severity(pos=2, neu=0, neg=0, mixed=1) == "medium"


def test_sentiment_severity_neutral_only_is_low():
    assert sentiment_severity(pos=2, neu=1, neg=0, mixed=0) == "low"


def test_sentiment_severity_all_positive_is_none():
    assert sentiment_severity(pos=5, neu=0, neg=0, mixed=0) is None


def test_sentiment_severity_negative_beats_mixed_and_neutral():
    assert sentiment_severity(pos=1, neu=1, neg=1, mixed=1) == "high"


@pytest.mark.parametrize(
    ("severities", "expected"),
    [
        (["low", "high"], "high"),
        (["low", "medium"], "medium"),
        (["low"], "low"),
    ],
)
def test_issue_priority_takes_highest(severities, expected):
    assert issue_priority(severities) == expected


def test_build_mention_platform_result_evaluated():
    result = build_mention_platform_result(
        platform_code="deepseek",
        platform_name="DeepSeek",
        mention_count=5,
        denominator=10,
    )
    assert result == {
        "platform_code": "deepseek",
        "platform_name": "DeepSeek",
        "evaluation_type": "mention_rate",
        "evaluation_status": "evaluated",
        "valid_sample_count": 10,
        "excluded_sample_count": 0,
        "needs_optimization": True,
        "exclusion_reason": None,
        "metrics": {
            "mention_count": 5,
            "denominator": 10,
            "mention_rate": "0.5000",
        },
    }


def test_build_mention_platform_result_excluded_when_denominator_zero():
    result = build_mention_platform_result(
        platform_code="deepseek",
        platform_name="DeepSeek",
        mention_count=0,
        denominator=0,
        excluded_sample_count=3,
    )
    assert result["evaluation_type"] == "mention_rate"
    assert result["evaluation_status"] == "excluded"
    assert result["needs_optimization"] is False
    assert result["valid_sample_count"] == 0
    assert result["excluded_sample_count"] == 3
    assert result["exclusion_reason"]
    assert result["metrics"] == {
        "mention_count": 0,
        "denominator": 0,
        "mention_rate": None,
    }


def test_build_mention_platform_result_no_optimization_at_threshold():
    result = build_mention_platform_result(
        platform_code="qwen",
        platform_name="通义千问",
        mention_count=6,
        denominator=10,
    )
    assert result["evaluation_status"] == "evaluated"
    assert result["needs_optimization"] is False
    assert result["metrics"]["mention_rate"] == "0.6000"
    assert result["exclusion_reason"] is None


def test_build_sentiment_platform_result_evaluated():
    result = build_sentiment_platform_result(
        platform_code="qwen",
        platform_name="通义千问",
        positive_count=4,
        neutral_count=2,
        negative_count=1,
        mixed_count=1,
        excluded_sample_count=2,
    )
    assert result == {
        "platform_code": "qwen",
        "platform_name": "通义千问",
        "evaluation_type": "sentiment",
        "evaluation_status": "evaluated",
        "valid_sample_count": 8,
        "excluded_sample_count": 2,
        "needs_optimization": True,
        "exclusion_reason": None,
        "metrics": {
            "positive_count": 4,
            "neutral_count": 2,
            "negative_count": 1,
            "mixed_count": 1,
        },
    }


def test_build_sentiment_platform_result_all_positive_no_optimization():
    result = build_sentiment_platform_result(
        platform_code="qwen",
        platform_name="通义千问",
        positive_count=5,
        neutral_count=0,
        negative_count=0,
        mixed_count=0,
    )
    assert result["evaluation_status"] == "evaluated"
    assert result["needs_optimization"] is False
    assert result["valid_sample_count"] == 5
    assert result["exclusion_reason"] is None


def test_build_sentiment_platform_result_neutral_only_needs_optimization():
    result = build_sentiment_platform_result(
        platform_code="qwen",
        platform_name="通义千问",
        positive_count=0,
        neutral_count=3,
        negative_count=0,
        mixed_count=0,
    )
    assert result["evaluation_status"] == "evaluated"
    assert result["needs_optimization"] is True
    assert result["valid_sample_count"] == 3


def test_build_sentiment_platform_result_excluded_when_valid_zero():
    result = build_sentiment_platform_result(
        platform_code="qwen",
        platform_name="通义千问",
        positive_count=0,
        neutral_count=0,
        negative_count=0,
        mixed_count=0,
        excluded_sample_count=4,
    )
    assert result["evaluation_type"] == "sentiment"
    assert result["evaluation_status"] == "excluded"
    assert result["needs_optimization"] is False
    assert result["valid_sample_count"] == 0
    assert result["excluded_sample_count"] == 4
    assert result["exclusion_reason"]
    assert result["metrics"] == {
        "positive_count": 0,
        "neutral_count": 0,
        "negative_count": 0,
        "mixed_count": 0,
    }
