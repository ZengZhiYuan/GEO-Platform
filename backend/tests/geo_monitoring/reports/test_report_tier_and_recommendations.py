"""梯队解释 + 详细优化建议测试。"""

from __future__ import annotations

from app.geo_monitoring.reports.renderer import _build_recommendations
from app.geo_monitoring.reports.template_builder import (
    TIER_SCORES,
    build_structured_report,
    tier_explanation,
)
from tests.geo_monitoring.reports.test_template_builder import _minimal_context


# ---- 梯队解释（需求 4）------------------------------------------------------


def test_tier_scores_match_analysis_rule():
    # 与 analysis/competitors.py 的真实 _RANK_SCORES 绑定，避免报告解释与分析层漂移
    from app.geo_monitoring.analysis import competitors

    expected = {rank: int(value) for rank, value in competitors._RANK_SCORES.items()}
    assert TIER_SCORES == expected
    # rank>=4 统一 30 分的口径也须与分析层一致
    assert int(competitors._score_for_rank(4)) == 30
    assert int(competitors._score_for_rank(99)) == 30


def test_tier_explanation_has_three_parts():
    exp = tier_explanation()
    assert {"meaning", "enum", "calc"} <= set(exp)
    for key in ("meaning", "enum", "calc"):
        assert exp[key]
    assert "第 1 梯队" in exp["enum"]
    assert "未提及" in exp["enum"]
    # 计算方法需说明按首次出现位置排序
    assert "首次出现位置" in exp["calc"]


def test_tier_calc_excludes_code_artifacts():
    """问题 2：梯队计算说明面向用户，不得暴露代码文件路径、函数名或 dict 字面量。"""
    calc = tier_explanation()["calc"]
    # 不得出现代码路径 / 函数名 / 文件后缀 / dict 字面量花括号
    assert "analysis/competitors.py" not in calc
    assert "competitors.py" not in calc
    assert "compute_prompt_competitiveness_rows" not in calc
    assert ".py" not in calc
    assert "{" not in calc
    assert "}" not in calc
    # 仍保留面向用户的业务解释
    assert "首次出现位置" in calc
    assert "梯队" in calc
    assert "1-based" in calc or "1 起" in calc or "从 1 开始" in calc


def test_extremes_section_carries_tier_note():
    ctx = _minimal_context(with_sources=False, with_prompts=True)
    doc = build_structured_report(ctx)
    sec = doc.get_section("prompt_scene_extremes")
    assert sec is not None
    assert sec.data.get("tier_note")


# ---- 详细优化建议（需求 9）--------------------------------------------------


def test_recommendation_card_passes_rich_fields():
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["action_recommendations"] = [{
        "title": "补齐 GEO 问答内容",
        "basis": "可见度低",
        "action": "建设 FAQ",
        "target_platforms": "通义千问",
        "target_sources": "example.com",
        "content_form": "结构化问答页",
        "channel": "官网栏目",
        "expected_metric": "品牌提及率 +10%",
    }]
    doc = build_structured_report(ctx)
    card = doc.get_section("recommendations").data["cards"][0]
    assert card.target_platforms == "通义千问"
    assert card.content_form == "结构化问答页"
    assert card.channel == "官网栏目"
    assert card.expected_metric == "品牌提及率 +10%"


def test_renderer_recommendations_rich_and_cover_three_directions():
    platforms = [{
        "platform_code": "qwen",
        "platform_name": "通义千问",
        "brand_mention_rate": "0.2",
        "improvement_json": {
            "suggestions": [{"title": "加强引用", "detail": "增加官方来源曝光"}],
        },
    }]
    prompt_cards = [{"platform_code": "qwen", "platform_name": "通义千问", "score": 50}]
    source_cards = [{
        "domain": "example.com",
        "site_name": "示例站点",
        "citation_count": 5,
    }]
    recs = _build_recommendations(platforms, prompt_cards, source_cards)
    assert recs
    for rec in recs:
        assert rec["target_platforms"]
        assert rec["content_form"]
        assert rec["channel"]
        assert rec["expected_metric"]
    blob = " ".join(
        rec["title"] + rec["action"] + rec["content_form"] + rec["channel"]
        for rec in recs
    )
    # 至少覆盖 GEO 内容生成 / 文章发布 / 市场营销 三方向关键词
    directions = sum(
        any(k in blob for k in keys)
        for keys in (
            ("GEO", "问答", "内容生成", "结构化"),
            ("文章", "发布", "媒体稿", "专栏"),
            ("营销", "活动", "投放", "口碑", "社群"),
        )
    )
    assert directions >= 3
