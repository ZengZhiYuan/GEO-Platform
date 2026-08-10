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

    # Observation cutover：热力图依赖派生 prompt 场景卡；其余模块必出
    required = {
        "intro",
        "overall_kpis",
        "overall_diagnosis",
        "platform_scoreboard",
        "source_overview",
        "recommendations",
    }
    missing = required - set(codes)
    assert not missing, f"缺少应有模块: {missing}; 实际: {codes}"
    assert "prompt_platform_heatmap" in codes or "brand_ranking" in codes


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


# ---- Task 10：报告简介样本池说明 + 空模块语义 -------------------------------


def _ctx_with_brand_metric_counts(
    *,
    brand_metric_count: int = 3,
    excluded_brand_count: int = 1,
    valid_count: int = 4,
) -> dict:
    """构造带 brand_metric_answer_count / excluded_brand_answer_count 计数的上下文。

    计数来源于各平台 summary_json["metrics"]，由 renderer 池化求和注入到 intro。
    同时同步更新 run.valid_answer_count（conversation_count 来源），保证口径一致。
    """
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    metrics = ctx["platforms"][0]["summary_json"]["metrics"]
    metrics["brand_metric_answer_count"] = brand_metric_count
    metrics["excluded_brand_answer_count"] = excluded_brand_count
    metrics["valid_answer_count"] = valid_count
    # run.valid_answer_count 是 conversation_count 的来源（Run 级全量有效回答数），
    # 与 metrics.valid_answer_count 保持一致以反映同一份回答池
    ctx["run"]["valid_answer_count"] = valid_count
    return ctx


def test_intro_includes_total_valid_organic_and_excluded_counts():
    """简介应同时展示：全部有效回答数 + 自然品牌样本数 + 排除品牌导向回答数。

    自然样本数和排除数均来自 summary_json["metrics"]，禁止用 Run 总任务数推导。
    """
    ctx = _ctx_with_brand_metric_counts(
        brand_metric_count=3, excluded_brand_count=1, valid_count=4
    )

    document = build_structured_report(ctx)
    intro = document.get_section("intro")

    assert intro is not None
    data = intro.data
    # 全部有效回答数（conversation_count，源自 run.valid_answer_count）
    assert data["conversation_count"] == 4
    # 新增：自然品牌指标样本数（来自 summary_json["metrics"] 池化）
    assert data["brand_metric_answer_count"] == 3
    # 新增：排除品牌导向回答数（来自 summary_json["metrics"] 池化）
    assert data["excluded_brand_answer_count"] == 1


def test_intro_pools_brand_metric_counts_across_platforms():
    """项目级自然样本数和排除数通过平台求和，禁止使用 Run 总任务数推导。"""
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    # 复制第二个平台，使计数需要跨平台池化
    second_platform = {
        **ctx["platforms"][0],
        "platform_code": "deepseek",
        "summary_json": {"metrics": {
            "brand_metric_answer_count": 5,
            "excluded_brand_answer_count": 2,
            "valid_answer_count": 7,
        }},
    }
    ctx["platforms"][0]["summary_json"]["metrics"]["brand_metric_answer_count"] = 3
    ctx["platforms"][0]["summary_json"]["metrics"]["excluded_brand_answer_count"] = 1
    ctx["platforms"][0]["summary_json"]["metrics"]["valid_answer_count"] = 4
    ctx["platforms"].append(second_platform)

    document = build_structured_report(ctx)
    intro = document.get_section("intro")

    # 池化结果：3 + 5 = 8 自然样本；1 + 2 = 3 排除；4 + 7 = 11 全量
    assert intro.data["brand_metric_answer_count"] == 8
    assert intro.data["excluded_brand_answer_count"] == 3


def test_all_null_organic_metrics_omits_brand_modules():
    """全部自然品牌指标为 null 时：品牌榜 + 热力图 + 表现场景全部缺失。

    已存在的 _build_brand_ranking / _build_prompt_platform_heatmap /
    _build_prompt_scene_extremes 都应在数据缺失时返回 None。
    """
    ctx = _minimal_context(with_sources=True, with_prompts=False)
    # 无 brand_metrics，无 prompt_scene_cards
    document = build_structured_report(ctx)
    codes = set(document.section_codes())

    assert "brand_ranking" not in codes
    assert "prompt_platform_heatmap" not in codes
    assert "prompt_scene_extremes" not in codes


def test_modules_still_render_when_all_brand_metrics_null():
    """全部品牌指标为 null 时：引用 / 来源 / 情感 / 优化建议模块仍可生成。"""
    ctx = _minimal_context(with_sources=True, with_prompts=False)
    # 注入情感率，验证情感模块仍渲染
    ctx["platforms"][0]["summary_json"]["metrics"] = {
        "positive_rate": {"numerator": 2, "denominator": 5},
        "neutral_rate": {"numerator": 2, "denominator": 5},
        "negative_rate": {"numerator": 1, "denominator": 5},
    }
    document = build_structured_report(ctx)
    codes = set(document.section_codes())

    # 引用/来源/情感/优化建议仍存在
    assert "source_overview" in codes
    assert "sentiment_analysis" in codes
    assert "recommendations" in codes
    # 但品牌类模块仍缺失
    assert "brand_ranking" not in codes
    assert "prompt_platform_heatmap" not in codes
