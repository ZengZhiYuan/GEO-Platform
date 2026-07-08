"""report_model 数据结构字段扩展测试。"""

from __future__ import annotations

from app.geo_monitoring.reports.report_model import RecommendationCard, SourceCard


def test_recommendation_card_optional_fields_default_empty():
    card = RecommendationCard(title="t", basis="b", action="a")
    assert card.target_platforms == ""
    assert card.target_sources == ""
    assert card.content_form == ""
    assert card.channel == ""
    assert card.expected_metric == ""


def test_recommendation_card_accepts_rich_fields():
    card = RecommendationCard(
        title="t",
        basis="b",
        action="a",
        target_platforms="通义千问、豆包",
        target_sources="example.com",
        content_form="FAQ 问答页",
        channel="官网栏目",
        expected_metric="品牌提及率 +10%",
    )
    assert card.target_platforms == "通义千问、豆包"
    assert card.expected_metric == "品牌提及率 +10%"


def test_source_card_has_site_name_default_empty():
    card = SourceCard(
        domain="example.com",
        source_name="示例",
        source_type="web",
        citation_count=1,
        share_percent="10%",
    )
    assert card.site_name == ""


def test_source_card_accepts_site_name():
    card = SourceCard(
        domain="example.com",
        source_name="示例",
        source_type="web",
        citation_count=1,
        share_percent="10%",
        site_name="示例站点",
    )
    assert card.site_name == "示例站点"
