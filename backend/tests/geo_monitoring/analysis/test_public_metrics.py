from app.geo_monitoring.analysis.public_metrics import (
    CompetitorMetricCode,
    PublicMetricCode,
    to_snapshot_metric_code,
)


def test_public_metric_codes_are_exactly_six():
    assert {c.value for c in PublicMetricCode} == {
        "mention_rate",
        "top1_rate",
        "top3_rate",
        "top10_rate",
        "comprehensive_rank",
        "share_of_voice",
    }


def test_competitor_metric_codes_exclude_share_of_voice():
    assert {c.value for c in CompetitorMetricCode} == {
        "mention_rate",
        "top1_rate",
        "top3_rate",
        "top10_rate",
        "comprehensive_rank",
    }
    assert "share_of_voice" not in {c.value for c in CompetitorMetricCode}


def test_to_snapshot_metric_code_table():
    assert to_snapshot_metric_code("mention_rate") == "brand_mention_rate"
    assert to_snapshot_metric_code("top1_rate") == "brand_top1_mention_rate"
    assert to_snapshot_metric_code("top3_rate") == "brand_top3_mention_rate"
    assert to_snapshot_metric_code("top10_rate") == "brand_top10_mention_rate"
    assert to_snapshot_metric_code("comprehensive_rank") == "brand_comprehensive_rank"
    assert to_snapshot_metric_code("share_of_voice") == "share_of_voice"


def test_to_snapshot_metric_code_rejects_legacy_long_codes():
    import pytest
    for legacy in (
        "brand_visibility",
        "brand_mention_rate",
        "brand_top1_mention_rate",
        "brand_comprehensive_rank",
        "average_mention_rank",
    ):
        with pytest.raises(ValueError):
            to_snapshot_metric_code(legacy)
