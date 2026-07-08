"""结构化报告模板 builder 测试。

覆盖模块保留 / 删除规则：当前有数据的模块必须保留，无数据的可选模块必须删除，
不得输出空壳或用 LLM 编造指标。
"""

from __future__ import annotations

from app.geo_monitoring.reports.renderer import build_report_context
from app.geo_monitoring.reports.report_model import ReportDocument, ReportSection
from app.geo_monitoring.reports.template_builder import build_structured_report


def _minimal_context(*, with_sources: bool = False, with_prompts: bool = False) -> dict:
    """构造一个仅含必需字段的上下文，用于验证可选模块的删除规则。"""

    platforms = [
        {
            "platform_code": "qwen",
            "status": "completed",
            "valid_answer_count": 1,
            "data_completeness_rate": "1",
            "brand_mention_rate": "0",
            "brand_first_rate": "0",
            "brand_first_among_mentions_rate": "0",
            "brand_top1_mention_rate": "0.0000",
            "brand_top3_mention_rate": "0.0000",
            "top_competitors": [],
            "top_sources": [],
            "prompt_competitiveness_summary": [],
            # 没有 brand_metrics、没有情感率 -> 对应模块必须被删除
            "improvement_json": {},
            "summary_json": {"metrics": {}},
        }
    ]
    return {
        "project": {
            "id": 1,
            "name": "最小项目",
            "industry": "测试",
            "report_title": "最小项目",
            "report_subtitle": "",
            "official_domain": "example.com",
        },
        "run": {
            "id": 1,
            "run_no": "RUN-MIN-1",
            "status": "completed",
            "analysis_status": "completed",
            "prompt_set_version": "v1",
            "valid_answer_count": 1,
            "data_completeness_rate": "1",
            "completed_at": "2026-07-06T00:00:00",
        },
        "target_brand_name": "目标品牌",
        "platforms": platforms,
        "sources": [
            {
                "platform_code": "qwen",
                "domain": "example.com",
                "source_name": "示例",
                "source_type": "web",
                "citation_count": 3,
                "brand_related_count": 1,
                "share_rate": "0.5",
                "rank_no": 1,
            }
        ] if with_sources else [],
        "answers": [],
        "agent_insights": [],
        "diagnosis": {
            "overall_score": 30,
            "overall_score_width": 30,
            "level": "亟需优化",
            "summary": "目标品牌 本轮 GEO 综合得分 30，亟需优化。",
            "strengths": ["暂无明显优势。"],
            "risks": ["品牌可见度偏低。"],
            "recommendation_count": 1,
        },
        "platform_scoreboard": [
            {
                "platform_code": "qwen",
                "score": 30,
                "score_width": 30,
                "valid_answer_count": 1,
                "brand_mention_percent": "0%",
                "brand_mention_width": 0,
                "brand_top1_percent": "0%",
                "brand_top3_percent": "0%",
                "avg_rank_label": "暂无排名",
                "mention_status_label": "很少提到",
                "summary": "",
            }
        ],
        "prompt_scene_cards": [
            {
                "platform_code": "qwen",
                "prompt_id": 1,
                "prompt_text": "哪个品牌更好？",
                "score": 80,
                "score_width": 80,
                "target_rank": 1,
                "rank_label": "第 1 梯队",
                "tone": "good",
            }
        ] if with_prompts else [],
        "source_type_distribution": [],
        "top_source_cards": [],
        "action_recommendations": [
            {"title": "补齐内容覆盖", "basis": "可见度低", "action": "补充权威信源。"}
        ],
    }


def test_template_builder_returns_report_document(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    document = build_structured_report(context)

    assert isinstance(document, ReportDocument)
    assert document.sections
    assert all(isinstance(section, ReportSection) for section in document.sections)


def test_template_builder_keeps_supported_sections(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    document = build_structured_report(context)
    codes = document.section_codes()

    # 当前 analyzed_run 上下文一定能落地的模块
    required = {
        "intro",
        "overall_kpis",
        "overall_diagnosis",
        "platform_scoreboard",
        "prompt_platform_heatmap",
        "source_overview",
        "recommendations",
    }
    missing = required - set(codes)
    assert not missing, f"缺少应有模块: {missing}; 实际: {codes}"


def test_template_builder_omits_missing_optional_sections():
    context = _minimal_context(with_sources=False, with_prompts=False)

    document = build_structured_report(context)
    codes = set(document.section_codes())

    # 无 brand_metrics、无情感率、无来源数据 -> 对应模块必须被删除
    assert "brand_ranking" not in codes
    assert "sentiment_analysis" not in codes
    assert "source_overview" not in codes
    assert "prompt_platform_heatmap" not in codes
    assert "source_tracking" not in codes
    assert "source_opportunities" not in codes


def test_template_builder_keeps_sources_when_present():
    context = _minimal_context(with_sources=True, with_prompts=False)

    document = build_structured_report(context)
    codes = set(document.section_codes())

    assert "source_overview" in codes


def test_template_builder_intro_meta_fields(session_factory, analyzed_run):
    with session_factory() as db:
        context = build_report_context(db, analyzed_run["run_id"])

    document = build_structured_report(context)
    intro = document.get_section("intro")

    assert intro is not None
    assert intro.data["prompt_count"] >= 1
    assert intro.data["platform_count"] >= 1
    assert "conversation_count" in intro.data
    assert "report_generated_at" in intro.data
    assert intro.data["target_brand_name"]


def test_template_builder_prunes_empty_recommendations():
    context = _minimal_context(with_sources=False, with_prompts=False)
    context["action_recommendations"] = []

    document = build_structured_report(context)
    codes = set(document.section_codes())

    assert "recommendations" not in codes


def test_template_builder_does_not_invent_brand_metrics():
    """无 brand_metrics 时不得编造竞品排名数据。"""
    context = _minimal_context(with_sources=False, with_prompts=False)

    document = build_structured_report(context)

    assert document.get_section("brand_ranking") is None
    # 即便其它模块存在，也不得出现伪造的 brand_metrics 数据
    for section in document.sections:
        assert "brand_metrics" not in section.data or section.data["brand_metrics"] == []
