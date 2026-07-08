"""整体表现 KPI 模块测试（9 个指标 + 新增情感/提及率口径）。"""

from __future__ import annotations

from app.geo_monitoring.reports.template_builder import build_structured_report
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


def _ctx_with_metrics() -> dict:
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["platform_name"] = "通义千问"
    ctx["platforms"][0]["summary_json"] = {"metrics": {
        "brand_visibility": {"numerator": 3, "denominator": 5, "rate": "0.6"},
        "positive_rate": {"numerator": 2, "denominator": 5},
        "neutral_rate": {"numerator": 2, "denominator": 5},
        "negative_rate": {"numerator": 1, "denominator": 5},
        "brand_metrics": [{
            "brand_name": "目标品牌",
            "mention_rate": {"numerator": 3, "denominator": 5},
            "mention_count": 3,
            "average_mention_rank": 1,
            "share_of_voice": "0.6",
            "brand_score": 80,
        }],
    }}
    return ctx


def test_overall_kpis_has_nine_items():
    doc = build_structured_report(_ctx_with_metrics())
    kpi = doc.get_section("overall_kpis")
    assert kpi is not None
    assert len(kpi.data["items"]) == 9


def test_overall_kpis_include_three_new_metrics():
    doc = build_structured_report(_ctx_with_metrics())
    labels = [item.label for item in doc.get_section("overall_kpis").data["items"]]
    assert "情感正中占比" in labels
    assert "负向占比" in labels
    assert "品牌提及率" in labels


def test_new_kpi_values_are_deterministic():
    doc = build_structured_report(_ctx_with_metrics())
    by_label = {item.label: item.value for item in doc.get_section("overall_kpis").data["items"]}
    # 情感正中占比 = (positive 2 + neutral 2) / 5 = 80%
    assert by_label["情感正中占比"] == "80%"
    # 负向占比 = negative 1 / 5 = 20%
    assert by_label["负向占比"] == "20%"
    # 品牌提及率 = 目标品牌池化 3 / 5 = 60%
    assert by_label["品牌提及率"] == "60%"


def test_new_kpis_show_dash_when_no_sentiment_data():
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    # 无 summary_json.metrics 情感数据
    doc = build_structured_report(ctx)
    by_label = {item.label: item.value for item in doc.get_section("overall_kpis").data["items"]}
    assert by_label["情感正中占比"] == "—"
    assert by_label["负向占比"] == "—"
