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


# ---- GEO 综合得分口径统一（问题 1）-----------------------------------------


def test_geo_score_matches_target_brand_score_in_ranking():
    """问题 1：「GEO 综合得分」必须与品牌/竞品综合排名中目标品牌的 brand_score 一致，
    而不是 diagnosis.overall_score（平台得分均值）。

    _ctx_with_metrics 中目标品牌 brand_metrics.brand_score=80，而 diagnosis.overall_score=30，
    两者刻意不同以区分口径。
    """
    ctx = _ctx_with_metrics()
    doc = build_structured_report(ctx)
    kpis = {item.label: item.value for item in doc.get_section("overall_kpis").data["items"]}

    brand_ranking = doc.get_section("brand_ranking")
    assert brand_ranking is not None
    target_row = next(row for row in brand_ranking.data["rows"] if row["is_target"])

    assert kpis["GEO 综合得分"] == f"{target_row['brand_score']}/100"
    assert kpis["GEO 综合得分"] == "80/100"
    # 不再回退到 diagnosis.overall_score（=30）
    assert kpis["GEO 综合得分"] != "30/100"


def test_geo_score_falls_back_to_overall_when_no_brand_metrics():
    """问题 1 回退：无 brand_metrics 时 GEO 综合得分回退 diagnosis.overall_score，不崩溃。"""
    ctx = _minimal_context(with_sources=True, with_prompts=True)  # 无 brand_metrics
    assert ctx["diagnosis"]["overall_score"] == 30

    doc = build_structured_report(ctx)
    kpis = {item.label: item.value for item in doc.get_section("overall_kpis").data["items"]}

    assert doc.get_section("brand_ranking") is None
    assert kpis["GEO 综合得分"] == "30/100"


# ---- 诊断模块 GEO 综合得分统一（问题 1：诊断标题/摘要/Markdown 不再出现旧口径）-


def _brand_metrics_platforms(brand_score: int = 80) -> list[dict]:
    """构造带 brand_metrics 的平台列表，目标品牌 brand_name 与 target_brand_name 对齐。"""
    return [
        {
            "platform_code": "qwen",
            "platform_name": "通义千问",
            "summary_json": {
                "metrics": {
                    "brand_metrics": [
                        {
                            "brand_name": "目标品牌",
                            "mention_rate": {"numerator": 3, "denominator": 5},
                            "mention_count": 3,
                            "average_mention_rank": 1,
                            "share_of_voice": "0.6",
                            "brand_score": brand_score,
                        }
                    ]
                }
            },
        }
    ]


def _scoreboard(score: int = 30) -> list[dict]:
    """构造平台得分板（综合得分=score，用于平台均值口径）。"""
    return [
        {
            "platform_code": "qwen",
            "platform_name": "通义千问",
            "score": score,
            "brand_mention_width": score,
        }
    ]


def test_build_diagnosis_uses_target_brand_score():
    """问题 1：diagnosis.overall_score 统一取目标品牌 brand_score，不再用平台得分均值。"""
    from app.geo_monitoring.reports.renderer import _build_diagnosis

    diagnosis = _build_diagnosis(
        target_brand_name="目标品牌",
        platforms=_brand_metrics_platforms(brand_score=80),
        scoreboard=_scoreboard(score=30),  # 平台均值=30，刻意与 brand_score 不同
        prompt_cards=[],
        source_cards=[],
        recommendations=[],
    )
    assert diagnosis["overall_score"] == 80
    assert diagnosis["level"] == "整体表现领先"  # 80 分对应领先档
    assert "80" in diagnosis["summary"]
    assert "30" not in diagnosis["summary"]


def test_build_diagnosis_falls_back_to_platform_avg():
    """问题 1 回退：无 brand_metrics 时 diagnosis.overall_score 取平台得分均值。"""
    from app.geo_monitoring.reports.renderer import _build_diagnosis

    platforms = [
        {
            "platform_code": "qwen",
            "platform_name": "通义千问",
            "summary_json": {"metrics": {}},  # 无 brand_metrics
        }
    ]
    diagnosis = _build_diagnosis(
        target_brand_name="目标品牌",
        platforms=platforms,
        scoreboard=_scoreboard(score=42),
        prompt_cards=[],
        source_cards=[],
        recommendations=[],
    )
    assert diagnosis["overall_score"] == 42


def test_geo_score_consistent_across_kpi_diagnosis_and_markdown():
    """问题 1：同一 context 下 KPI、整体诊断标题/摘要、Markdown 诊断分数口径一致，
    不再出现旧口径（平台得分均值）分数。"""
    from app.geo_monitoring.reports.renderer import _build_diagnosis, render_markdown
    from app.geo_monitoring.reports.template_builder import (
        build_appendix_rows,
        build_platform_source_top_tables,
        compute_overall_kpis,
        tier_explanation,
    )

    platforms = _brand_metrics_platforms(brand_score=80)
    diagnosis = _build_diagnosis(
        target_brand_name="目标品牌",
        platforms=platforms,
        scoreboard=_scoreboard(score=30),
        prompt_cards=[],
        source_cards=[],
        recommendations=[{"title": "补齐内容"}],
    )

    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"] = platforms
    ctx["diagnosis"] = diagnosis
    ctx["overall_kpi_items"] = compute_overall_kpis(ctx)
    ctx["tier_note"] = tier_explanation()
    ctx["appendix_rows"] = build_appendix_rows(ctx.get("answers") or [])
    ctx["platform_source_top5_tables"] = build_platform_source_top_tables(ctx["sources"])

    doc = build_structured_report(ctx)
    kpis = {item.label: item.value for item in doc.get_section("overall_kpis").data["items"]}
    diagnosis_section = doc.get_section("overall_diagnosis")

    # KPI == 诊断标题分数 == 诊断摘要分数 == 目标品牌 brand_score(80)，旧口径 30 不再出现
    assert kpis["GEO 综合得分"] == "80/100"
    assert diagnosis_section.data["score"] == 80
    assert "80" in diagnosis_section.data["summary"]
    assert "30" not in diagnosis_section.data["summary"]

    # Markdown 诊断分数同样统一
    markdown = render_markdown(ctx)
    assert "综合得分: 80/100" in markdown
    assert "本轮 GEO 综合得分 80" in markdown
    assert "本轮 GEO 综合得分 30" not in markdown


# ---- Task 10：整体提及率池化口径回归 ----------------------------------------


def test_brand_mention_rate_pools_organic_numerator_and_denominator():
    """品牌提及率 KPI 通过各平台自然 numerator/denominator 池化。

    多平台场景：分子分母分别累加，再相除得到整体提及率（不是各平台均值）。

    刻意使用不对称分母（3 / 7 而非 5 / 5），使池化口径与均值口径分离：
      池化 = (2 + 1) / (3 + 7) = 3 / 10 = 0.3
      均值 = ((2/3) + (1/7)) / 2 ≈ 0.4048
    因此断言 0.3 即可同时验证「池化」并捕获「误用均值」的回归。
    """
    from app.geo_monitoring.reports.template_builder import _pooled_brand_mention_rate

    platforms = [
        {
            "summary_json": {"metrics": {
                "brand_visibility": {"numerator": 2, "denominator": 3, "rate": "0.6667"},
            }},
        },
        {
            "summary_json": {"metrics": {
                "brand_visibility": {"numerator": 1, "denominator": 7, "rate": "0.1429"},
            }},
        },
    ]
    rate = _pooled_brand_mention_rate(platforms)
    # 池化口径：(2 + 1) / (3 + 7) = 3 / 10 = 0.3
    # 若误用均值则 ≈ 0.4048，断言 0.3 可捕获该回归。
    from decimal import Decimal
    assert rate == Decimal("3") / Decimal("10")


def test_brand_mention_rate_pools_organic_returns_none_when_all_null():
    """所有平台自然池为空（无 brand_visibility 数据）→ 提及率返回 None。"""
    from app.geo_monitoring.reports.template_builder import _pooled_brand_mention_rate

    platforms = [{"summary_json": {"metrics": {}}}]
    rate = _pooled_brand_mention_rate(platforms)
    assert rate is None
