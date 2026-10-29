"""Task 10: controlled Metric Registry definitions."""

from __future__ import annotations

from app.geo_monitoring.analysis.metric_registry import (
    METRIC_DEFINITIONS,
    MetricDefinition,
)


def test_metric_registry_registers_required_codes():
    required = {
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
        "citation_rate",
        "comprehensive_rank",
        "sentiment_positive_only_rate",
        "sentiment_neutral_rate",
        "sentiment_negative_only_rate",
        "sentiment_mixed_rate",
        "brand_not_mentioned_rate",
        "sentiment_unavailable_rate",
        "sentiment_positive_presence_rate",
        "sentiment_negative_presence_rate",
    }
    assert required.issubset(set(METRIC_DEFINITIONS))


def test_metric_definitions_are_immutable_and_controlled():
    mention = METRIC_DEFINITIONS["mention_rate"]
    assert isinstance(mention, MetricDefinition)
    assert mention.sample_scope == "organic_brand"
    assert mention.aggregate_kind == "rate"
    assert mention.requires_brand is True
    assert "brand" in mention.required_analyzers
    assert mention.executor_code == "brand_mention_rate"
    # Registry must not store arbitrary SQL / Python expression strings.
    for definition in METRIC_DEFINITIONS.values():
        for value in definition.parameters.values():
            assert isinstance(value, (int, str))
            assert "SELECT" not in str(value).upper()
            assert "lambda" not in str(value).lower()
            assert "__" not in str(value)


def test_sample_scopes_and_sentiment_pool():
    assert METRIC_DEFINITIONS["citation_rate"].sample_scope == "all_valid"
    assert METRIC_DEFINITIONS["citation_rate"].requires_brand is False
    assert (
        METRIC_DEFINITIONS["sentiment_positive_only_rate"].sample_scope
        == "brand_directed_valid"
    )
    assert METRIC_DEFINITIONS["top3_rate"].parameters["n"] == 3
    assert METRIC_DEFINITIONS["comprehensive_rank"].aggregate_kind == "rank"


def test_presence_metrics_use_mentioned_brand_pool_at_version_two():
    six_outcomes = {
        "sentiment_positive_only_rate",
        "sentiment_neutral_rate",
        "sentiment_negative_only_rate",
        "sentiment_mixed_rate",
        "brand_not_mentioned_rate",
        "sentiment_unavailable_rate",
    }
    for code in six_outcomes:
        definition = METRIC_DEFINITIONS[code]
        assert definition.sample_scope == "brand_directed_valid"
        assert definition.metric_version == 1

    for code in (
        "sentiment_positive_presence_rate",
        "sentiment_negative_presence_rate",
    ):
        definition = METRIC_DEFINITIONS[code]
        assert definition.sample_scope == "target_brand_mentioned_valid"
        assert definition.metric_version == 2
        assert definition.executor_code == "sentiment_presence_rate"
